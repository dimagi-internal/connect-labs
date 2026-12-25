"""family_cases: a Connect family (a delivery's entity id and name) → its CommCare case, so Aiki's
"Start visit" opens that family's visit form; and `api.FamilyCaseView`, which reads the worker's
restore with their own HQ token, only for a claimed opportunity's deliver app."""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse

from connect_labs.connect_web import family_cases, service, work_areas

from . import fakes

OPP = fakes.OPP_UUID


def _case(case_id, name, ctype="child", **props):
    return {"case_id": case_id, "case_name": name, "case_type": ctype, "properties": props}


# The Kangaroo Care deliver app (connect-demo, 2026-12-05): the registration's entity_id is
# concat(child_name, mothers_phone_number); the mother's case and the baby's both carry the phone.
KC = [
    _case("mum-1", "Zainab Musa", "caregiver", mothers_phone_number="8031040130"),
    _case("baby-1", "Aminu", child_name="Aminu", mothers_phone_number="8031040130", visit_number="3"),
    _case("mum-2", "Hauwa Ibrahim", "caregiver", mothers_phone_number="8059990001"),
    _case("baby-2", "Fatima", child_name="Fatima", mothers_phone_number="8059990001"),
]


def test_a_key_spelled_as_name_and_phone_finds_the_babys_case():
    assert family_cases.match_case(KC, "Aminu8031040130", "Aminu") == "baby-1"
    assert family_cases.match_case(KC, "fatima8059990001", "Fatima") == "baby-2"


def test_a_property_that_is_the_key_wins():
    cases = [*KC, _case("x-1", "Someone", entity_id="Aminu8031040130")]
    assert family_cases.match_case(cases, "Aminu8031040130", "Aminu") == "x-1"


def test_the_name_alone_finds_only_a_single_case():
    cases = [_case("a", "Ladi Garba", "caregiver"), _case("b", "Yusuf")]
    assert family_cases.match_case(cases, "", "Yusuf") == "b"
    assert family_cases.match_case(cases, "unknown-shape", "yusuf") == "b"
    assert family_cases.match_case([*cases, _case("c", "Yusuf")], "", "Yusuf") is None


def test_two_cases_spelling_the_key_are_narrowed_by_name_else_none():
    twins = [
        _case("m", "Zainab Musa", "caregiver", child_name="Aminu", mothers_phone_number="8031040130"),
        _case("b", "Aminu", child_name="Aminu", mothers_phone_number="8031040130"),
    ]
    assert family_cases.match_case(twins, "Aminu8031040130", "Aminu") == "b"
    clones = [_case("b1", "Aminu", mothers_phone_number="1"), _case("b2", "Aminu", mothers_phone_number="1")]
    assert family_cases.match_case(clones, "Aminu1", "Aminu") is None  # never a guess


def test_stale_visit_cases_spelling_the_key_give_way_to_the_familys_name():
    # Live, ACE Test 7 (2026-12-05): Connect's key is from an earlier registration; only that
    # registration's open visit cases spell it, while the baby case has a newer phone.
    cases = [
        _case("v1", "Visit 1", "visit", child_name="Khadija", mothers_phone_number="8034040132"),
        _case("v2", "Visit 2", "visit", child_name="Khadija", mothers_phone_number="8034040132"),
        _case("mum", "RABI LAWAL", "caregiver", child_name="Khadija", mothers_phone_number="8034041735"),
        _case("baby", "Khadija", child_name="Khadija", mothers_phone_number="8034041735"),
    ]
    assert family_cases.match_case(cases, "Khadija8034040132", "Khadija") == "baby"
    assert family_cases.match_case(cases, "Khadija8034041735", "Khadija") == "baby"


def test_no_match_is_none():
    assert family_cases.match_case(KC, "Nobody123", "Nobody") is None
    assert family_cases.match_case([], "Aminu8031040130", "Aminu") is None


def test_the_restore_parser_reads_every_case_type_when_asked():
    cases = work_areas.parse_cases(fakes.WORK_AREA_RESTORE.encode(), case_type=None)
    assert {c["case_type"] for c in cases} == {"work-area", "household"}
    assert all(c["case_id"] != "0f8c3a10-aaaa-4bbb-8ccc-000000000004" for c in cases)  # closed


# -- the API ---------------------------------------------------------------------------------


@built_once
def acting(client, staff, pool_worker):
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    return client


def _post(client, kind="deliver", **body):
    return client.post(reverse("connect_web:api_family_case", args=[OPP, kind]), body, content_type="application/json")


@pytest.mark.django_db
def test_the_api_finds_the_case_in_the_workers_restore_and_caches_it(acting, servers):
    servers.opportunities = [fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"})]
    response = _post(acting, family="Connect Web Test Household", name="")
    assert response.status_code == 200, response.content
    assert response.json() == {"case_id": "5d1e2f30-bbbb-4ccc-8ddd-000000000009"}
    (restore,) = (r for r in servers.requests if r.url.path.endswith("/phone/restore/"))
    assert restore.headers["Authorization"].startswith("Bearer hq-")
    assert _post(acting, family="Connect Web Test Household", name="").json()["case_id"]
    assert servers.restores_served == 1  # found once, remembered
    assert _post(acting, family="Nobody", name="Nobody").json() == {"case_id": None}
    assert "hq-1" not in response.content.decode()


@pytest.mark.django_db
def test_the_api_needs_a_claim_and_the_deliver_app(acting, servers):
    assert _post(acting, family="x").status_code == 409
    servers.opportunities = [fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"})]
    assert _post(acting, kind="learn", family="x").status_code == 400
    assert _post(acting, family=7).status_code == 400
    assert servers.restores_served == 0


@pytest.mark.django_db
def test_the_player_is_given_the_family_case_route(acting, servers):
    servers.opportunities = [fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"})]
    response = acting.get(reverse("connect_web:form_entry", args=[OPP, "deliver"]) + "?surface=aiki")
    assert response.context["player_config"]["api"]["family_case"] == reverse(
        "connect_web:api_family_case", args=[OPP, "deliver"]
    )
