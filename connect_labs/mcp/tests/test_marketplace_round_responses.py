"""marketplace_round_responses -- a round's answers, to its owner only. All data invented.

Two properties matter: an outsider never reads what organisations told Dimagi,
and the contact person's details stay out of a transcript unless asked for.
"""

from __future__ import annotations

import datetime
import json

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.marketplace.countries import parse_cell
from connect_labs.mcp.outline import AGENT_ANSWER_CHARS
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools import marketplace as tools
from connect_labs.solicitations.local_models import (
    SOURCE_DIRECTORY,
    Solicitation,
    SolicitationFollowup,
    SolicitationResponse,
)
from connect_labs.solicitations.tests.factories import make_org, make_user
from connect_labs.supply_chain.runner import dimagi_org
from connect_labs.users.models import User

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


@pytest.mark.parametrize(
    "kw",
    [
        {},
        {"summary": True},
        {"question_ids": []},
        {"summary": True, "question_ids": ["how_would_you_find_households"]},
    ],
)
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


@pytest.fixture
def followed_up(round_):
    """The first applicant answered a follow-up form that asks where, how, whom to call and one question again."""
    asked = [
        ("timestamp", "Timestamp"),
        ("where_first", "Where first?"),
        ("team_size", "How large is your team?"),
        ("phone", "Phone"),
        ("how_would_you_find_households", "How would you find households?"),
    ]
    round_.questions = [*QUESTIONS, {"id": "areas", "text": "How did you choose your areas?", "column": 7}]
    round_.goals = {"area_choice_questions": ["areas"]}
    round_.followup_forms = [
        {
            "key": "more",
            "label": "More",
            "area_questions": ["where_first"],
            "questions": [{"id": i, "text": t} for i, t in asked],
        }
    ]
    round_.save()
    SolicitationFollowup.objects.create(
        solicitation=round_,
        response=round_.responses.get(source_row=2),
        form_key="more",
        source_row=2,
        answers={
            "timestamp": "10/3/2026 1:00:00",
            "where_first": "Two districts",
            "team_size": "Forty people",
            "phone": "+000 111 1111",
            "how_would_you_find_households": "From the clinic list.",
        },
    )
    return round_


@pytest.mark.parametrize(
    "asked, contacts, told",
    [
        # None asked for, none told: not the follow-ups', and not their contacts either.
        ([], False, set()),
        ([], True, set()),
        # A question asked on the application alone brings no other question's follow-up.
        (["organization_name"], False, set()),
        # The follow-up that asks the same question again, and no other.
        (["how_would_you_find_households"], False, {"From the clinic list."}),
        # The round says which follow-up questions belong to its question about areas.
        (["areas"], False, {"Two districts"}),
        # A follow-up's own question, by its id.
        (["team_size"], False, {"Forty people"}),
        (["phone"], True, {"+000 111 1111"}),
        (None, False, {"Two districts", "Forty people", "From the clinic list."}),
    ],
)
def test_follow_ups_come_only_with_the_questions_asked_for(followed_up, asked, contacts, told):
    out = _call(make_user("reader", email="d@dimagi.com"), question_ids=asked, include_contacts=contacts)
    first = out["responses"][0]
    assert {a["answer"] for f in first.get("followups", []) for a in f["answers"]} == told
    assert bool(first.get("followups")) == bool(told), "no empty follow-up is listed"


def test_a_follow_ups_contact_question_is_refused_by_name(followed_up):
    followed_up.followup_forms[0]["questions"].append({"id": "whatsapp", "text": "WhatsApp number"})
    followed_up.save()
    reader = make_user("reader", email="d@dimagi.com")
    with pytest.raises(MCPToolError) as err:
        _call(reader, question_ids=["whatsapp"])
    assert err.value.code == "INVALID_ARGUMENT" and "whatsapp" in str(err.value)
    assert _call(reader, question_ids=["whatsapp"], include_contacts=True)["count"] == 2


COUNTED = [
    {"id": "heard", "text": "How did you hear?", "type": "checkboxes", "options": ["Radio, TV", "A friend", "Other"]},
    {
        "id": "rank_a",
        "text": "Rank these [A]",
        "type": "multiple_choice",
        "options": ["1st", "2nd ", "3rd"],
        "grid": {"id": "g", "row": "A"},
    },
    {"id": "source", "text": "Where did you see this?"},
    {"id": "phone", "text": "Phone"},
]


@pytest.fixture
def counted(round_):
    """Builds the round's submissions from their answers."""
    round_.responses.all().delete()
    round_.questions = COUNTED
    round_.save()

    def submit(*answers):
        for i, given in enumerate(answers):
            SolicitationResponse.objects.create(solicitation=round_, source_row=i + 2, responses=given)

    return submit


def _counts(*ids, **kw):
    reader = User.objects.filter(username="counter").first() or make_user("counter", email="c@dimagi.com")
    out = _call(reader, summary=True, question_ids=list(ids), **kw)
    return {a["question_id"]: a for a in out["answers"]}


def _values(question):
    return {v["value"]: v["count"] for v in question["values"]}


def test_a_summary_counts_the_chosen_questions_answers(counted):
    counted(
        {"heard": ["Radio, TV", "A friend"], "rank_a": "1st"},
        # As a sheet holds it: an option with a comma of its own, and one the applicant typed.
        {"heard": "Radio, TV, Ada Example told me", "rank_a": "2nd"},
        {"heard": ["A friend", "A friend"], "rank_a": "1st"},
        {"heard": "", "rank_a": None},
        {},
    )
    got = _counts("heard", "rank_a")
    assert (got["heard"]["answered"], got["rank_a"]["answered"]) == (3, 3)
    assert _values(got["heard"]) == {"Radio, TV": 2, "A friend": 2}, "once per submission, each choice on its own"
    assert got["heard"]["not_listed"] == {"values": 1, "count": 1}
    assert _values(got["rank_a"]) == {"1st": 2, "2nd": 1}
    assert "Ada Example" not in repr(got)
    assert got["heard"]["question"] == "How did you hear?"


def test_typed_answers_are_listed_only_when_several_gave_the_same(counted):
    counted(*[{"source": t} for t in ("Newsletter", "newsletter ", "NEWSLETTER", "Ada told me", "Ada told me")])
    got = _counts("source")["source"]
    assert _values(got) == {"Newsletter": 3}
    assert got["not_listed"] == {"values": 1, "count": 2}


def test_the_counts_stay_small_whatever_was_answered(counted, round_):
    options = [f"Option {i} " + "x" * 500 for i in range(200)]
    round_.questions = [
        {"id": f"q{n}", "text": "Why? " * 200, "type": "checkboxes", "options": options} for n in range(31)
    ]
    round_.save()
    counted({f"q{n}": options for n in range(31)})
    one = _counts("q0")["q0"]
    assert len(one["values"]) == 25 and one["not_listed"] == {"values": 175, "count": 175}
    thirty = _call(make_user("r", email="r@dimagi.com"), summary=True, question_ids=[f"q{n}" for n in range(30)])
    assert len(thirty["answers"]) == 30 and len(json.dumps(thirty)) < AGENT_ANSWER_CHARS
    with pytest.raises(MCPToolError) as err:
        _counts(*[f"q{n}" for n in range(31)])
    assert err.value.code == "INVALID_ARGUMENT" and "30" in str(err.value)


def test_a_summary_counts_no_answer_the_caller_could_not_read(followed_up, counted):
    followed_up.questions = COUNTED
    followed_up.save()
    counted(*[{"phone": "+000 000 0000"}] * 3)
    # A contact question, one that does not exist, and one only a follow-up asks: refused, not left out.
    for refused in ("phone", "no_such_question", "team_size"):
        with pytest.raises(MCPToolError) as err:
            _counts(refused)
        assert err.value.code == "INVALID_ARGUMENT" and refused in str(err.value)
    assert _values(_counts("phone", include_contacts=True)["phone"]) == {"+000 000 0000": 3}


def test_an_unsent_draft_is_not_counted(counted, round_):
    counted({"rank_a": "1st"})
    SolicitationResponse.objects.create(
        solicitation=round_, source_row=99, status="draft", responses={"rank_a": "1st"}
    )
    assert _values(_counts("rank_a")["rank_a"]) == {"1st": 1}


def test_a_summary_counts_each_organisation_on_the_day_it_first_applied(round_):
    def on(day):
        return day and datetime.datetime(2026, 10, day, 9, tzinfo=datetime.UTC)

    fenwick = round_.responses.get(source_row=2).llo_entity
    round_.responses.all().delete()
    late = make_org("late-org", name="Late")
    # Out of order, twice from one organisation, once undated, and two nobody has matched.
    for row, (org, day) in enumerate(
        [(fenwick, 5), (fenwick, 2), (fenwick, None), (late, 5), (None, 5), (None, 5), (make_org("undated"), None)]
    ):
        SolicitationResponse.objects.create(
            solicitation=round_, source_row=row, llo_entity=org, submission_date=on(day)
        )
    out = _call(make_user("reader", email="d@dimagi.com"), summary=True)
    assert out["new_organisations_by_day"] == {"2026-10-02": 1, "2026-10-05": 3, "undated": 1}
    assert out["organisations"] == 5 and out["total"] == 7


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
