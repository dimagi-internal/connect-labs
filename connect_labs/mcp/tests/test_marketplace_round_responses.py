"""marketplace_round_responses -- a round's answers, to its owner only. All data invented.

Two properties matter: an outsider never reads what organisations told Dimagi,
and the contact person's details stay out of a transcript unless asked for.
"""

from __future__ import annotations

import datetime

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.marketplace.countries import parse_cell
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools import marketplace as tools
from connect_labs.solicitations.local_models import SOURCE_DIRECTORY, Solicitation, SolicitationResponse
from connect_labs.solicitations.tests.factories import make_org, make_user
from connect_labs.supply_chain.runner import dimagi_org

pytestmark = pytest.mark.django_db

QUESTIONS = [
    {"id": "timestamp", "text": "Timestamp", "column": 0},
    {"id": "organization_name", "text": "Organization name", "column": 1},
    {"id": "primary_contact", "text": "Primary contact", "column": 2},
    {"id": "email_id", "text": "Email ID (you can provide more than one)", "column": 3},
    {"id": "phone", "text": "Phone", "column": 4},
    {"id": "how_would_you_find_households", "text": "How would you find households?", "column": 5},
    {"id": "name_role_and_date", "text": "Name, Role, and Date", "column": 6},
]


@built_once
def round_():
    applicant = make_org("fenwick-trust", name="Fenwick Trust")
    call = Solicitation.objects.create(
        slug="ulab-demo",
        source=SOURCE_DIRECTORY,
        owner_org=dimagi_org(),
        title="Battery scoping demo",
        solicitation_type="eoi",
        status="closed",
        questions=QUESTIONS,
    )
    SolicitationResponse.objects.create(
        solicitation=call,
        source_row=3,
        org_name="Unmatched Group",
        responses={"organization_name": "Unmatched Group", "how_would_you_find_households": "Door to door."},
    )
    SolicitationResponse.objects.create(
        solicitation=call,
        source_row=2,
        llo_entity=applicant,
        org_name="Fenwick Trust",
        match_state="email",
        submitted_by_name="Ada Example",
        submitted_by_email="ada@fenwick.invalid",
        responses={
            "timestamp": "10/2/2026 5:33:33",
            "organization_name": "Fenwick Trust",
            "primary_contact": "Ada Example",
            "email_id": "ada@fenwick.invalid",
            "phone": "+000 000 0000",
            "how_would_you_find_households": "Through solar vendors' customer lists.",
            "name_role_and_date": "Ada Example, Director, 7 Oct",
        },
    )
    return call


def _call(user, **kw):
    return tools.marketplace_round_responses(user, slug="ulab-demo", **kw)


@pytest.mark.parametrize("email", ["d@dimagi.com", "a@dimagi-associate.com"])
def test_dimagi_reads_every_answer_in_row_order(round_, email):
    out = _call(make_user("reader", email=email))
    assert out["total"] == 2 and not out["truncated"]
    first, second = out["responses"]
    assert (first["source_row"], first["org_slug"]) == (2, "fenwick-trust")
    assert second["org_slug"] is None, "an unmatched submission is not given a near name"
    assert {
        "question_id": "how_would_you_find_households",
        "question": "How would you find households?",
        "answer": "Through solar vendors' customer lists.",
    } in first["answers"]
    assert out["round"]["owner"] == "Dimagi"


def test_contact_details_are_withheld_unless_asked_for(round_):
    reader = make_user("reader", email="d@dimagi.com")
    withheld = _call(reader)
    text = repr(withheld)
    for pii in ("Ada Example", "ada@fenwick.invalid", "+000 000 0000"):
        assert pii not in text, pii
    assert withheld["round"]["questions_withheld"] == 4

    shown = _call(reader, include_contacts=True)
    assert shown["responses"][0]["contact"] == {"name": "Ada Example", "emails": "ada@fenwick.invalid"}
    assert shown["round"]["questions_withheld"] == 0


@pytest.mark.parametrize("kw", [{}, {"summary": True}, {"question_ids": []}])
def test_an_outsider_is_refused(round_, kw):
    with pytest.raises(MCPToolError) as err:
        _call(make_user("outsider"), **kw)
    assert err.value.code == "PERMISSION_DENIED"


def test_a_summary_counts_without_any_answer(round_):
    dated = {"submission_date": datetime.datetime(2026, 10, 2, 5, 33, tzinfo=datetime.UTC)}
    round_.responses.filter(source_row=2).update(country_as_submitted="Kenya, DRC", source_form="en", **dated)
    round_.responses.filter(source_row=3).update(country_as_submitted="Kenya", source_form="fr")
    SolicitationResponse.objects.create(solicitation=round_, source_row=9, status="draft", org_name="Unsent")

    out = _call(make_user("reader", email="d@dimagi.com"), summary=True)

    [congo] = parse_cell("DRC")[0]
    assert out["total"] == 2, "an unsent draft is not a submission"
    assert out["by_day"] == {"2026-10-02": 1, "undated": 1}
    assert out["by_form"] == {"en": 1, "fr": 1}
    assert out["by_country"] == {"Kenya": 2, congo: 1}
    assert out["by_country_and_day"] == {
        congo: {"2026-10-02": 1},
        "Kenya": {"2026-10-02": 1, "undated": 1},
    }
    assert "responses" not in out
    for told in ("Fenwick", "Ada Example", "solar"):
        assert told not in repr(out)


def test_only_the_questions_asked_for(round_):
    reader = make_user("reader", email="d@dimagi.com")
    [first, _] = _call(reader, question_ids=["how_would_you_find_households"])["responses"]
    assert [a["question_id"] for a in first["answers"]] == ["how_would_you_find_households"]
    [bare, _] = _call(reader, question_ids=[])["responses"]
    assert bare["answers"] == [] and bare["org_name"] == "Fenwick Trust"
    for refused in ("phone", "no_such_question"):
        with pytest.raises(MCPToolError) as err:
            _call(reader, question_ids=[refused])
        assert err.value.code == "INVALID_ARGUMENT" and refused in str(err.value)
    asked = _call(reader, question_ids=["phone"], include_contacts=True)
    assert asked["responses"][0]["answers"][0]["answer"] == "+000 000 0000"


def test_platform_support_reads_it(round_):
    assert _call(make_user("support", staff=True))["total"] == 2


def test_an_owned_call_is_read_by_its_managers_and_missing_to_everyone_else(round_):
    # One review experience: an owned call reads through the round tools, but only by its
    # managers; to anyone else it is NOT_FOUND, as if it did not exist.
    other = make_org("someone-else", name="Someone Else")
    Solicitation.objects.create(slug="owned-call", source="labs", owner_org=other, title="Owned")
    with pytest.raises(MCPToolError) as err:
        tools.marketplace_round_responses(make_user("d", email="d@dimagi.com"), slug="owned-call")
    assert err.value.code == "NOT_FOUND"
    Solicitation.objects.create(slug="dimagi-call", source="labs", owner_org=dimagi_org(), title="Ours")
    out = tools.marketplace_round_responses(make_user("d2", email="d2@dimagi.com"), slug="dimagi-call")
    assert out["round"]["slug"] == "dimagi-call" and out["total"] == 0


def test_a_round_larger_than_one_page_is_read_by_paging(round_, monkeypatch):
    # The Community Health RFI 2026 has 333 submissions; one call returns 200.
    monkeypatch.setattr(tools, "MAX_RESPONSES", 1)
    reader = make_user("reader", email="d@dimagi.com")
    first = _call(reader)
    assert (first["count"], first["total"], first["offset"]) == (1, 2, 0)
    assert first["truncated"] and first["next_offset"] == 1
    second = _call(reader, offset=first["next_offset"])
    assert second["count"] == 1 and second["next_offset"] is None and not second["truncated"]
    assert {first["responses"][0]["response_id"], second["responses"][0]["response_id"]} == {
        r["response_id"] for r in _call(reader, limit=1, offset=0)["responses"]
    } | {second["responses"][0]["response_id"]}
    past_end = _call(reader, offset=2)
    assert past_end["responses"] == [] and past_end["next_offset"] is None
