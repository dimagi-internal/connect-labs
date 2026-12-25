"""Targeting submissions: graded areas per organisation and programme, kept as a history.

The design these pin (solicitations/targeting.py, targeting_models.py):
  * a submission supersedes the current one for its (org, programme) and never
    overwrites it; the current view is the newest one nothing supersedes;
  * grades and programmes come from a vocabulary, and anything outside it is refused;
  * ``carry_forward`` copies what the current view graded and the new one does not say;
  * an organisation's service areas are derived: every area its current real
    submissions grade as working there, across programmes; simulated
    submissions keep their own chain and never count;
  * the plain service-area writes are themselves submissions, so their history is kept;
  * a targeting link asks for a programme, then grades, and saves a submission.
"""

from __future__ import annotations

import importlib
import json
from datetime import timedelta

import pytest
from canopy_sdk.testing.built_once import built_once
from django.apps import apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from connect_labs.solicitations import access, geography, targeting
from connect_labs.solicitations.geography_models import OrgServiceAreas
from connect_labs.solicitations.targeting_models import TargetingArea, TargetingSubmission

pytestmark = pytest.mark.django_db

BAY = {"type": "Polygon", "coordinates": [[[43, 2], [44, 2], [44, 3], [43, 3], [43, 2]]]}
BAIDOA = {"type": "Polygon", "coordinates": [[[43.5, 2.5], [43.7, 2.5], [43.7, 2.7], [43.5, 2.7], [43.5, 2.5]]]}
DINSOOR = {"type": "Polygon", "coordinates": [[[43.1, 2.1], [43.3, 2.1], [43.3, 2.3], [43.1, 2.3], [43.1, 2.1]]]}
HIRAAN = {"type": "Polygon", "coordinates": [[[45, 4], [46, 4], [46, 5], [45, 5], [45, 4]]]}
SHAPES = {"b-bay": BAY, "b-baidoa": BAIDOA, "b-dinsoor": DINSOOR, "b-hiraan": HIRAAN}


def _desc(name, boundary_id, level=2, **extra):
    return {
        "name": name,
        "level": level,
        "source": "labs",
        "country": "SOM",
        "ref": {"boundary_id": boundary_id},
        **extra,
    }


def graded(*pairs):
    return [_desc(name, bid, grade=grade) for name, bid, grade in pairs]


@pytest.fixture(autouse=True)
def boundaries(monkeypatch):
    monkeypatch.setattr(
        "connect_labs.solicitations.service_areas._resolve_geometry",
        lambda desc: SHAPES.get((desc.get("ref") or {}).get("boundary_id")),
    )


@built_once
def org(db):
    from connect_labs.labs.models import LabsOrg

    return LabsOrg.objects.create(name="Bay Health Partners", slug="bay-health-partners")


@pytest.fixture
def member(org, monkeypatch, django_user_model):
    user = django_user_model.objects.create_user(username="member", email="member@example.org")
    monkeypatch.setattr(access.Caller, "is_member", lambda self, o: self.user == user and o.pk == org.pk)
    monkeypatch.setattr(access.Caller, "is_operator", property(lambda self: False))
    return user


@pytest.fixture
def caller(member):
    return access.Caller(user=member)


@pytest.fixture
def stranger(django_user_model):
    return django_user_model.objects.create_user(username="stranger", email="stranger@example.org")


def _submit(caller, org, areas, programme="chc", **kw):
    kw.setdefault("source", "eoi_response")
    return targeting.submit(caller, org, programme=programme, areas=areas, **kw)


# -- the chain ------------------------------------------------------------------------


def test_a_later_submission_supersedes_and_the_earlier_one_is_kept(caller, org, member):
    first = _submit(caller, org, graded(("Baidoa", "b-baidoa", "not_confident")), user=member)
    second = _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident")), source="followup_form")
    first.refresh_from_db()
    assert second.supersedes == first and not first.is_current and second.is_current
    assert targeting.current(org, "chc") == second
    assert [s.pk for s in targeting.history(org, "chc")] == [second.pk, first.pk]
    # The first one still says what it said.
    assert [a.grade for a in first.areas.all()] == ["not_confident"]


def test_each_programme_has_its_own_chain(caller, org):
    chc = _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident")), programme="chc")
    mbw = _submit(caller, org, graded(("Baidoa", "b-baidoa", "unsafe")), programme="mbw")
    assert mbw.supersedes is None
    assert targeting.current(org, "chc") == chc and targeting.current(org, "mbw") == mbw


def test_a_submission_dated_before_the_current_one_is_refused(caller, org):
    _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident")))
    with pytest.raises(ValidationError, match="earlier"):
        _submit(
            caller,
            org,
            graded(("Baidoa", "b-baidoa", "unsafe")),
            submitted_at=timezone.now() - timedelta(days=3),
        )


def test_an_area_inside_another_keeps_its_own_grade(caller, org):
    sub = _submit(
        caller,
        org,
        [_desc("Bay", "b-bay", level=1, grade="not_confident"), _desc("Baidoa", "b-baidoa", grade="working")],
    )
    assert {a.name: a.grade for a in sub.areas.all()} == {"Bay": "not_confident", "Baidoa": "working"}


# -- the vocabulary -------------------------------------------------------------------


def test_a_grade_or_programme_outside_the_vocabulary_is_refused(caller, org):
    with pytest.raises(ValidationError, match="grade 'maybe'"):
        _submit(caller, org, graded(("Baidoa", "b-baidoa", "maybe")))
    with pytest.raises(ValidationError, match="not a programme"):
        _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident")), programme="malaria")
    with pytest.raises(ValidationError, match="graded twice"):
        _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident"), ("Baidoa", "b-baidoa", "unsafe")))


def test_an_owner_may_set_its_own_vocabulary_but_working_always_exists(org):
    from connect_labs.scope_config.models import ScopeConfig

    ScopeConfig.objects.create(
        namespace=targeting.VOCABULARY,
        scope_type="organization",
        scope_key=org.slug,
        data={"grades": [{"key": "yes", "label": "Yes"}, {"key": "no", "label": "No"}]},
    )
    vocab = targeting.vocabulary(org)
    assert [g["key"] for g in vocab["grades"]] == ["working", "yes", "no"]
    assert [g["rank"] for g in vocab["grades"]] == [0, 1, 2]
    assert vocab["programmes"] == targeting.DEFAULT_VOCABULARY["programmes"]


# -- carrying forward and comparing ---------------------------------------------------------


def test_carry_forward_copies_what_the_new_answer_does_not_say(caller, org):
    _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident"), ("Dinsoor", "b-dinsoor", "unsafe")))
    later = _submit(caller, org, graded(("Dinsoor", "b-dinsoor", "not_confident")), carry_forward=True)
    rows = {a.name: (a.grade, a.carried) for a in later.areas.all()}
    assert rows == {"Dinsoor": ("not_confident", False), "Baidoa": ("confident", True)}


def test_compare_names_what_was_added_removed_and_regraded(caller, org):
    old = _submit(caller, org, graded(("Baidoa", "b-baidoa", "not_confident"), ("Dinsoor", "b-dinsoor", "unsafe")))
    new = _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident"), ("Bay", "b-bay", "could_expand")))
    diff = targeting.compare(old, new)
    assert [(c["name"], c["from"], c["to"], c["direction"]) for c in diff["changed"]] == [
        ("Baidoa", "not_confident", "confident", "better")
    ]
    assert [a["name"] for a in diff["added"]] == ["Bay"]
    assert [a["name"] for a in diff["removed"]] == ["Dinsoor"]


# -- service areas, derived -----------------------------------------------------------------


def test_service_areas_are_the_working_areas_of_every_current_submission(caller, org):
    _submit(caller, org, graded(("Baidoa", "b-baidoa", "working"), ("Dinsoor", "b-dinsoor", "unsafe")))
    _submit(caller, org, graded(("Hiraan", "b-hiraan", "working")), programme="mbw")
    assert sorted(a["name"] for a in geography.org_areas(org)) == ["Baidoa", "Hiraan"]
    # A later CHC answer that no longer works in Baidoa takes it out.
    _submit(caller, org, graded(("Baidoa", "b-baidoa", "not_confident")))
    assert [a["name"] for a in geography.org_areas(org)] == ["Hiraan"]


def test_a_simulated_submission_never_supersedes_or_counts(caller, org):
    real = _submit(caller, org, graded(("Baidoa", "b-baidoa", "working")))
    sim = _submit(caller, org, graded(("Dinsoor", "b-dinsoor", "working")), synthetic=True)
    assert sim.supersedes is None and targeting.current(org, "chc") == real
    assert targeting.current(org, "chc", synthetic=True) == sim
    assert [a["name"] for a in geography.org_areas(org)] == ["Baidoa"]


def test_the_plain_service_area_writes_are_kept_as_submissions(caller, org, member):
    geography.set_org_areas(caller, org, [_desc("Baidoa", "b-baidoa")], user=member)
    geography.set_org_areas(caller, org, [_desc("Dinsoor", "b-dinsoor")], user=member)
    assert [a["name"] for a in geography.org_areas(org)] == ["Dinsoor"]
    chain = list(targeting.history(org, ""))
    assert len(chain) == 2 and chain[0].supersedes == chain[1]
    assert [a.grade for a in chain[1].areas.all()] == ["working"]
    # A programme's working areas sit alongside the plain list.
    _submit(caller, org, graded(("Hiraan", "b-hiraan", "working")))
    assert sorted(a["name"] for a in geography.org_areas(org)) == ["Dinsoor", "Hiraan"]


# -- who may ----------------------------------------------------------------------------


def test_strangers_may_not_write_or_read_but_dimagi_staff_may(org, stranger, django_user_model, monkeypatch):
    monkeypatch.setattr(access.Caller, "is_member", lambda self, o: False)
    monkeypatch.setattr(access.Caller, "is_operator", property(lambda self: False))
    with pytest.raises(PermissionDenied):
        _submit(access.Caller(user=stranger), org, graded(("Baidoa", "b-baidoa", "working")))
    assert not targeting.may_read(access.Caller(user=stranger), org)
    staff = django_user_model.objects.create_user(username="ace", email="ace@dimagi-ai.com")
    sub = _submit(
        access.Caller(user=staff),
        org,
        graded(("Baidoa", "b-baidoa", "confident")),
        source="conversation",
        submitted_by_name="Programme lead, by phone",
        user=staff,
    )
    assert sub.entered_by == staff and sub.submitted_by_name == "Programme lead, by phone"


def test_a_response_must_be_the_organisations_own(caller, org):
    from connect_labs.solicitations.tests.factories import make_call, make_org, make_response

    call = make_call(owner=make_org("owner"))
    theirs = make_response(call, llo_entity=make_org("someone-else"))
    with pytest.raises(ValidationError, match="not this organisation"):
        _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident")), response=theirs)
    mine = make_response(call, llo_entity=org)
    sub = _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident")), response=mine, source="call_response")
    assert sub.solicitation == call


# -- the link page --------------------------------------------------------------------------


def test_a_targeting_link_asks_for_a_programme_then_saves_graded_areas(client, caller, org, member):
    link, raw = geography.issue_link(caller, org=org, user=member, targeting_mode=True)
    url = reverse("solicitations:geography_link", kwargs={"token": raw})
    choose = client.get(url)
    assert choose.status_code == 200 and 'data-testid="tg-programmes"' in choose.content.decode()
    assert "no-store" in choose["Cache-Control"]

    page = client.get(url, {"programme": "chc"})
    assert page.status_code == 200 and 'id="tg-config"' in page.content.decode()
    posted = client.post(
        url,
        {
            "programme": "chc",
            "graded": json.dumps(graded(("Baidoa", "b-baidoa", "confident"), ("Dinsoor", "b-dinsoor", "unsafe"))),
            "submitted_by_name": "Amina",
        },
    )
    assert posted.status_code == 200 and 'data-testid="tg-saved"' in posted.content.decode()
    sub = targeting.current(org, "chc")
    assert sub.source == "geography_link" and sub.link == link and sub.submitted_by_name == "Amina"
    assert link.saves.count() == 1

    # The next visit shows what was said, to compare against.
    again = client.post(url, {"programme": "chc", "graded": json.dumps(graded(("Baidoa", "b-baidoa", "working")))})
    body = again.content.decode()
    assert 'data-testid="tg-history"' in body
    history = body.split('data-testid="tg-history"', 1)[1].split("</ul>", 1)[0]
    assert "Willing, not confident" not in history  # no false change
    assert "Confident we can deliver" in history and "Currently working here" in history


def test_an_ungraded_post_is_refused_and_saves_nothing(client, caller, org, member):
    _, raw = geography.issue_link(caller, org=org, user=member, targeting_mode=True, programme="chc")
    url = reverse("solicitations:geography_link", kwargs={"token": raw})
    refused = client.post(url, {"programme": "chc", "graded": json.dumps([_desc("Baidoa", "b-baidoa")])})
    assert refused.status_code == 400 and not TargetingSubmission.objects.exists()


def test_a_fixed_programme_link_refuses_another_programme(caller, org, member):
    link, _ = geography.issue_link(caller, org=org, user=member, targeting_mode=True, programme="chc")
    with pytest.raises(ValidationError, match="another programme"):
        geography.save_targeting_through_link(link, graded(("Baidoa", "b-baidoa", "confident")), programme="mbw")


def test_targeting_is_for_organisation_links_only(caller, org, member):
    from connect_labs.solicitations.local_models import Solicitation

    call = Solicitation.objects.create(title="Bay call", owner_org=org, source="labs")
    with pytest.raises(ValidationError):
        geography.issue_link(caller, solicitation=call, user=member, targeting_mode=True)
    with pytest.raises(ValidationError, match="not a programme"):
        geography.issue_link(caller, org=org, user=member, targeting_mode=True, programme="malaria")


def test_a_plain_link_still_saves_a_plain_list(client, caller, org, member):
    _, raw = geography.issue_link(caller, org=org, user=member)
    url = reverse("solicitations:geography_link", kwargs={"token": raw})
    client.post(
        url,
        {
            "areas": json.dumps([_desc("Baidoa", "b-baidoa")]),
            "reach": json.dumps([{"key": "b-baidoa", "reach": "moderate"}]),
        },
    )
    assert [a["name"] for a in geography.org_areas(org)] == ["Baidoa"]
    assert targeting.current(org, "").source == "geography_link"


# -- the migration ---------------------------------------------------------------------------


def test_existing_service_areas_become_a_first_submission(org):
    from connect_labs.solicitations import service_areas

    areas = service_areas.normalise([_desc("Baidoa", "b-baidoa")], field="x", country_only=True)
    OrgServiceAreas.objects.create(org=org, areas=areas)
    migration = importlib.import_module(
        "connect_labs.solicitations.migrations.0037_backfill_targeting_from_service_areas"
    )
    migration.forwards(apps, None)
    migration.forwards(apps, None)  # twice: nothing doubles
    sub = TargetingSubmission.objects.get(org=org)
    assert sub.programme == "" and sub.source == "service_areas"
    assert list(TargetingArea.objects.values_list("name", "grade")) == [("Baidoa", "working")]
    # And the derived list is the one that was there.
    targeting.refresh_service_areas(org)
    assert [a["name"] for a in geography.org_areas(org)] == ["Baidoa"]


# -- the targeting map --------------------------------------------------------------------


def test_the_map_paints_each_area_its_grade_and_shows_what_changed(client, caller, org, member):
    _submit(caller, org, graded(("Baidoa", "b-baidoa", "not_confident"), ("Dinsoor", "b-dinsoor", "unsafe")))
    _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident"), ("Hiraan", "b-hiraan", "could_expand")))
    client.force_login(member)
    page = client.get(reverse("solicitations:targeting_map"), {"orgs": org.slug, "programme": "chc"})
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    body = page.content.decode()
    picker = page.context["picker"]
    colours = {a["name"]: a["colour"] for a in picker["initial"]}
    vocab = {g["key"]: g["colour"] for g in targeting.vocabulary()["grades"]}
    assert colours == {f"{org.name}: Baidoa": vocab["confident"], f"{org.name}: Hiraan": vocab["could_expand"]}
    assert "input_id" not in picker  # read-only: the shared picker with no urls
    assert 'data-testid="tm-changes"' in body
    assert "Baidoa: Willing, not confident" in body and "Hiraan" in body and "Dinsoor" in body  # + added, − removed


def test_the_map_filters_by_grade_and_keeps_simulated_apart(client, caller, org, member):
    _submit(caller, org, graded(("Baidoa", "b-baidoa", "confident"), ("Dinsoor", "b-dinsoor", "unsafe")))
    _submit(caller, org, graded(("Hiraan", "b-hiraan", "working")), synthetic=True)
    client.force_login(member)
    url = reverse("solicitations:targeting_map")
    only_unsafe = client.get(url, {"orgs": org.slug, "grade": "unsafe"}).context["picker"]["initial"]
    assert [a["name"] for a in only_unsafe] == [f"{org.name}: Dinsoor"]
    simulated = client.get(url, {"orgs": org.slug, "synthetic": "1"})
    assert [a["name"] for a in simulated.context["picker"]["initial"]] == [f"{org.name}: Hiraan"]
    assert 'data-testid="tm-simulated"' in simulated.content.decode()


def test_a_stranger_cannot_see_an_organisations_grades(client, caller, org, member, django_user_model):
    _submit(caller, org, graded(("Dinsoor", "b-dinsoor", "unsafe")))
    stranger = django_user_model.objects.create_user(username="stranger", email="s@elsewhere.example")
    client.force_login(stranger)
    assert client.get(reverse("solicitations:targeting_map"), {"orgs": org.slug}).status_code == 403


def test_map_url_names_the_organisations_and_programme(org):
    url = targeting.map_url([org], "chc", synthetic=True)
    assert url.endswith(f"{reverse('solicitations:targeting_map')}?orgs={org.slug}&programme=chc&synthetic=1")
