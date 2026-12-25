"""One name that turned out to be two organisations: seeing it, separating it, and keeping it. All invented."""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from connect_labs.labs.models import LabsOrg
from connect_labs.labs.org_merge import merge_orgs
from connect_labs.marketplace import queries
from connect_labs.marketplace.eoi import ingest_round
from connect_labs.marketplace.models import OrgContact, OrgMembership, OrgProfile
from connect_labs.marketplace.quality import same_name_two_countries, two_country_findings
from connect_labs.marketplace.separate import separate
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools.marketplace import marketplace_org_separate
from connect_labs.solicitations.local_models import (
    CredibilityScore,
    ScreenDecision,
    Solicitation,
    SolicitationFollowup,
    SolicitationResponse,
    SolicitationReview,
)
from connect_labs.solicitations.targeting_models import TargetingSubmission
from connect_labs.supply_chain.runner import dimagi_org

pytestmark = pytest.mark.django_db

SHEET = [
    ["Timestamp", "Organization name", "Valid email address", "Country"],
    ["3/4/2026 09:00:00", "Larkspur Aid", "ghana@example.invalid", "Ghana"],
    ["3/5/2026 09:00:00", "Larkspur Aid", "togo@example.invalid", "Togo"],
]


@built_once
def org():
    org = LabsOrg.objects.create(slug="larkspur-aid", name="Larkspur Aid")
    OrgProfile.objects.create(org=org)
    # The directory holds both applicants' addresses under the one name.
    OrgContact.objects.create(org=org, email="togo@example.invalid")
    return org


@built_once
def call(org):
    call = Solicitation.objects.create(
        owner_org=dimagi_org(), slug="lantern-2026", title="Lantern", status="closed", response_spreadsheet_id="x"
    )
    ingest_round(call, SHEET)
    return call


def _answers(call):
    return call.responses.get(source_row=2), call.responses.get(source_row=3)


def test_the_pair_starts_as_one_record_and_is_shown_to_a_person(client, call, org, member):
    first, second = _answers(call)
    assert first.llo_entity == second.llo_entity == org
    [row] = same_name_two_countries()
    assert row["org"] == org and row["why"] == "answers from Ghana and Togo"
    assert {r.pk for r in row["responses"]} == {first.pk, second.pk}
    assert [f.kind for f in two_country_findings()] == ["same_name_two_countries"]
    client.force_login(member)
    assert "maybe two organizations" in client.get(reverse("marketplace:unmatched")).content.decode()


def test_only_people_who_may_read_the_round_see_it(client, call, outsider):
    client.force_login(outsider)
    assert "answers from Ghana" not in client.get(reverse("marketplace:unmatched")).content.decode()


def test_one_organisation_that_grew_into_a_second_country_is_not_shown(call):
    second = _answers(call)[1]
    second.country_as_submitted = "Ghana, Togo"
    second.save()
    assert same_name_two_countries() == []


def test_a_record_whose_country_is_not_its_head_offices_is_shown(org):
    LabsOrg.objects.filter(pk=org.pk).update(country="GH")
    OrgProfile.objects.filter(org=org).update(country_iso3="TGO", location_precision="city")
    [row] = same_name_two_countries()
    assert row["why"] == "recorded in Ghana; head office in Togo"


def test_a_dry_run_reports_the_same_and_changes_nothing(call, org, member):
    second = _answers(call)[1]
    dry = separate(member, org, [second.pk], why="Two registrations", country="Togo")
    second.refresh_from_db()
    assert second.llo_entity == org and not LabsOrg.objects.filter(slug="larkspur-aid-togo").exists()
    done = separate(member, org, [second.pk], why="Two registrations", country="Togo", dry_run=False)
    assert {**dry, "dry_run": False} == done
    assert done["to"] == {"slug": "larkspur-aid-togo", "name": "Larkspur Aid (Togo)", "country": "TG", "new": True}
    assert any("directory contacts" in line for line in done["check"])


def test_separating_moves_the_answer_and_what_hangs_on_it(call, org, member):
    first, second = _answers(call)
    review = SolicitationReview.objects.create(response=second, reviewer=member)
    ScreenDecision.objects.create(response=second, result="pass", why="Seen", decided_by=member)
    # Both follow-ups hung on the latest answer, whoever sent them.
    follow = [
        SolicitationFollowup.objects.create(
            solicitation=call, response=second, form_key="f", source_row=n, org_name="Larkspur Aid", email=email
        )
        for n, email in ((2, "ghana@example.invalid"), (3, "togo@example.invalid"), (4, ""))
    ]
    CredibilityScore.objects.create(solicitation=call, response=second, capability=4, quality=4)

    got = separate(member, org, [second.pk], why="Two registrations", country="TG", dry_run=False)

    for row in (first, second, review, *follow):
        row.refresh_from_db()
    other = second.llo_entity
    assert (first.llo_entity, other.slug) == (org, "larkspur-aid-togo")
    assert review.response.llo_entity == other and second.screen_decision.result == "pass"
    assert [f.response for f in follow] == [first, second, None]
    assert got["followups"] == {"moved": 1, "not_linked": 1}
    assert got["scores_to_run_again"] == 1 and not CredibilityScore.objects.exists()
    assert member.username in second.match_basis and "Two registrations" in second.match_basis
    assert member.username in other.notes

    # Every per-organisation read counts both.
    assert {a["org"] for a in queries.round_applicants(call, {})} == {org, other}
    assert queries.rounds_with_counts().get(pk=call.pk).organisations == 2
    assert same_name_two_countries() == []


def test_the_next_imports_keep_both_where_they_were_put(call, org, member):
    second = _answers(call)[1]
    separate(member, org, [second.pk], why="Two registrations", country="TG", dry_run=False)
    for _ in range(2):
        ingest_round(call, SHEET)
    first, second = _answers(call)
    assert (first.llo_entity.slug, second.llo_entity.slug) == ("larkspur-aid", "larkspur-aid-togo")

    # The sheet's own verdict still outranks it, and another applicant's row is not kept.
    ingest_round(call, SHEET, human_verdicts={"lantern-2026:3": ("Larkspur Aid", "link", "One after all")})
    assert _answers(call)[1].llo_entity == org


def test_a_moved_row_does_not_keep_somebody_elses_organisation(call, org, member):
    second = _answers(call)[1]
    separate(member, org, [second.pk], why="Two registrations", country="TG", dry_run=False)
    ingest_round(call, [*SHEET[:2], ["3/6/2026 09:00:00", "Quietwater Collective", "q@example.invalid", "Benin"]])
    assert _answers(call)[1].llo_entity is None


def test_a_new_namesake_does_not_unmatch_the_answers_already_placed(call, org):
    LabsOrg.objects.create(slug="larkspur-aid-benin", name="Larkspur Aid (Benin)", country="BJ")
    ingest_round(call, [*SHEET, ["3/6/2026 09:00:00", "Larkspur Aid", "new@example.invalid", "Benin"]])
    assert _answers(call)[0].llo_entity == org
    # A new answer giving the shared name is a person's to place, and this places it.
    assert call.responses.get(source_row=4).match_state == SolicitationResponse.MATCH_UNMATCHED


def test_an_answer_left_unmatched_can_be_placed_with_an_organisation_on_file(call, org, member):
    benin = LabsOrg.objects.create(slug="larkspur-aid-benin", name="Larkspur Aid (Benin)", country="BJ")
    ingest_round(call, [*SHEET, ["3/6/2026 09:00:00", "Larkspur Aid", "new@example.invalid", "Benin"]])
    late = call.responses.get(source_row=4)
    separate(member, org, [late.pk], why="Its registration", to=benin, dry_run=False)
    late.refresh_from_db()
    assert late.llo_entity == benin


def test_merging_undoes_it_and_it_can_be_separated_again(call, org, member):
    second = _answers(call)[1]
    for _ in range(2):
        separate(member, org, [second.pk], why="Two registrations", country="TG", dry_run=False)
        merge_orgs(keep_id=org.pk, merge_id=LabsOrg.objects.get(slug="larkspur-aid-togo").pk)
        second.refresh_from_db()
        assert second.llo_entity == org
        org.refresh_from_db()


def test_it_is_all_or_nothing(call, org, member):
    second = _answers(call)[1]
    other = LabsOrg.objects.create(slug="quietwater", name="Quietwater Collective")
    stranger = SolicitationResponse.objects.create(solicitation=call, llo_entity=other, org_name=other.name)
    with pytest.raises(ValueError, match="not one of"):
        separate(member, org, [second.pk, stranger.pk], why="Mixed", country="TG", dry_run=False)
    second.refresh_from_db()
    assert second.llo_entity == org and not LabsOrg.objects.filter(slug="larkspur-aid-togo").exists()


@pytest.mark.parametrize(
    "fields, words",
    [({"match_state": "human"}, "EOI Response Mapping"), ({"status": "awarded"}, "awarded")],
)
def test_an_answer_somebody_else_decides_is_refused(call, org, member, fields, words):
    second = _answers(call)[1]
    SolicitationResponse.objects.filter(pk=second.pk).update(**fields)
    with pytest.raises(ValueError, match=words):
        separate(member, org, [second.pk], why="Two", country="TG")


def test_who_may(call, org, member, outsider):
    second = _answers(call)[1]
    with pytest.raises(PermissionDenied):
        separate(outsider, org, [second.pk], why="Two", country="TG")
    with pytest.raises(PermissionDenied):
        separate(member, org, [second.pk], why="Two", country="TG", move_members=True)


def test_members_and_targeting_go_with_the_answers_they_belong_to(call, org, django_user_model):
    support = django_user_model.objects.create_user(username="support", password="x", is_staff=True)
    ghanaian = django_user_model.objects.create_user(username="gh", password="x")
    togolese = django_user_model.objects.create_user(username="tg", password="x")
    first, second = _answers(call)
    submissions = []
    for user, response in ((ghanaian, first), (togolese, second), (ghanaian, first)):
        SolicitationResponse.objects.filter(pk=response.pk).update(submitted_by=user)
        OrgMembership.objects.get_or_create(org=org, user=user)
        submissions.append(
            TargetingSubmission.objects.create(
                org=org, source="eoi_response", response=response, supersedes=submissions[-1] if submissions else None
            )
        )

    got = separate(support, org, [second.pk], why="Two", country="TG", move_members=True, dry_run=False)

    other = LabsOrg.objects.get(slug="larkspur-aid-togo")
    assert got["members_moved"] == ["tg"]
    assert [m.user for m in other.memberships.all()] == [togolese]
    assert [m.user for m in org.memberships.all()] == [ghanaian]
    for row in submissions:
        row.refresh_from_db()
    assert [s.org for s in submissions] == [org, other, org]
    assert [s.supersedes for s in submissions] == [None, None, submissions[0]]


def test_the_tool_is_a_dry_run_unless_told_otherwise(call, org, member):
    second = _answers(call)[1]
    got = marketplace_org_separate(member, "larkspur-aid", [second.pk], "Two", country="Togo")
    assert got["dry_run"] is True and not LabsOrg.objects.filter(slug="larkspur-aid-togo").exists()
    with pytest.raises(MCPToolError):
        marketplace_org_separate(member, "larkspur-aid", [second.pk], "Two", to_slug="nobody")
