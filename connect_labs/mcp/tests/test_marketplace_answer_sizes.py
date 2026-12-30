"""What an agent gets when it asks about one large round fits one answer. All data invented.

Shaped like a real one: an English and a French form of 60 questions each, long lists of choices, 1,000 submissions.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.mcp import server
from connect_labs.mcp.outline import AGENT_ANSWER_CHARS
from connect_labs.mcp.tool_registry import MCPToolError, get_tool
from connect_labs.mcp.tools import marketplace as tools
from connect_labs.solicitations.local_models import SOURCE_DIRECTORY, Solicitation, SolicitationResponse
from connect_labs.solicitations.tests.factories import make_user
from connect_labs.supply_chain.runner import dimagi_org

pytestmark = pytest.mark.django_db

SLUG = "large-round"
ASKS = {
    "en": "Please describe how your organisation plans, delivers and checks work of this kind, part",
    "fr": "Veuillez décrire comment votre organisation prévoit, réalise et vérifie ce type d'activité, partie",
}
OPTIONS = {
    "en": "We have delivered this at scale in at least one district, with option",
    "fr": "Nous l'avons déjà réalisé à grande échelle dans au moins un district, avec le choix",
}


def _questions(form: str) -> list[dict]:
    out = []
    for n in range(60):
        text = f"{ASKS[form]} {n}?"
        q = {"id": f"{form}_{n}_describe_how_your_organisation_plans_delivers", "text": text, "column": n}
        q |= {"forms": [form], "long": n % 4 == 0, "type": "textarea", "required": True, "help": text}
        choices = [f"{OPTIONS[form]} {i}" for i in range(12)]
        if n % 4 == 1:
            q |= {"type": "checkboxes", "options": choices}
        if n % 4 == 2:  # one row of a ranking: every row repeats the grid's columns
            q |= {"type": "multiple_choice", "options": choices[:6]}
            q["grid"] = {"id": str(n), "title": text, "columns": choices[:6], "row": f"Programme {n}"}
        out.append(q)
    return out


@built_once
def round_():
    questions = _questions("en") + _questions("fr")
    call = Solicitation.objects.create(
        slug=SLUG,
        source=SOURCE_DIRECTORY,
        owner_org=dimagi_org(),
        title="Large round 2026",
        solicitation_type="eoi",
        status="active",
        published_on=dt.date(2026, 10, 1),
        application_deadline=dt.date(2099, 1, 1),
        last_ingested_at=dt.datetime(2026, 12, 1, 6, tzinfo=dt.UTC),
        scope_of_work="What the work is. " * 60,
        description="What the round is for. " * 200,
        goals={"open_questions": ["Which areas have no applicant yet?"] * 100},
        questions=questions,
        forms=[
            {"key": key, "label": key, "intake": {"read_at": "2026-12-01T06:00:00+00:00", "sheet_answers": 501}}
            for key in ("en", "fr")
        ],
        followup_forms=[
            {
                "key": "more",
                "label": "More",
                "spreadsheet_id": "x",
                "tab": "y",
                "questions": [{"id": f"more_{n}", "text": f"{ASKS['en']} {n}?"} for n in range(20)],
            }
        ],
        evaluation_criteria=[{"id": f"c{n}", "name": f"Criterion {n}", "scoring_guide": "x" * 900} for n in range(8)],
    )
    SolicitationResponse.objects.bulk_create(
        SolicitationResponse(
            solicitation=call,
            source_form="en" if n % 2 else "fr",
            source_row=n,
            org_name=f"Community Health Organisation Number {n}",
            match_state="unmatched",
            submission_date=dt.datetime(2026, 10, 1 + n % 28, 9, 30, 15, tzinfo=dt.UTC),
            country_as_submitted="Kenya, Uganda, Côte d'Ivoire",
            website_as_submitted=f"https://organisation-{n}.example.invalid",
            responses={q["id"]: "An answer of some length. " * 6 for q in questions[60 * (n % 2) :][:60]},
        )
        for n in range(1000)
    )
    return call


def _size(answer) -> int:
    return len(json.dumps(answer))


@pytest.fixture
def ask(monkeypatch, round_):
    reader = make_user("reader", email="d@dimagi.com")

    def _ask(tool, receives=AGENT_ANSWER_CHARS, user=reader, **arguments):
        monkeypatch.setattr(server, "current_user", lambda: user)
        return server._run_registry_tool(
            get_tool(tool), {"slug": SLUG, **arguments}, answer_limit=receives
        ).structured_content

    return _ask


def test_one_round_fits_one_answer_with_every_question_id_and_text(ask, round_):
    out = ask("marketplace_rounds_list")
    assert "answer_cut" not in out and _size(out) <= AGENT_ANSWER_CHARS
    [row] = out["rounds"]
    assert row["questions"] == [{"id": q["id"], "text": q["text"]} for q in round_.questions]
    assert row["followup_forms"][0]["questions"] == round_.followup_forms[0]["questions"]
    assert (row["applications"], row["organisations"], row["question_count"]) == (1000, 1000, 120)
    assert row["last_ingested_at"] == "2026-12-01T06:00:00+00:00"
    assert row["scope_of_work"] == round_.scope_of_work
    assert any("its sheet held 501 answers" in w for w in row["warnings"])


def test_the_long_parts_come_when_named_and_are_said_to_be_missing_when_not(ask, round_):
    [row] = ask("marketplace_rounds_list")["rounds"]
    assert set(row["not_included"]) == {"description", "goals", "question_details"}
    assert not {"description", "goals"} & set(row)

    [row] = ask("marketplace_rounds_list", include=["goals", "description"])["rounds"]
    assert row["goals"] == round_.goals and row["description"] == round_.description
    assert set(row["not_included"]) == {"question_details"}

    [row] = ask("marketplace_rounds_list", receives=None, include=["question_details"])["rounds"]
    assert row["questions"] == round_.questions

    with pytest.raises(MCPToolError, match="needs a `slug`"):
        tools.marketplace_rounds_list(None, include=["goals"])


def test_question_texts_too_long_for_one_answer_are_shortened_and_it_says_so(ask, round_):
    long = [{**q, "text": f"{q['text']} {'More about it. ' * 40}"} for q in round_.questions]
    Solicitation.objects.filter(pk=round_.pk).update(questions=long)
    out = ask("marketplace_rounds_list")
    assert "answer_cut" not in out and _size(out) <= AGENT_ANSWER_CHARS
    [row] = out["rounds"]
    assert [q["id"] for q in row["questions"]] == [q["id"] for q in long]
    cut_at = row["question_texts_cut_at"]
    assert all(len(q["text"]) <= cut_at and q["text"].endswith("…") for q in row["questions"])
    # A script reads fields without looking for a note, so it gets every text whole.
    [row] = ask("marketplace_rounds_list", receives=None)["rounds"]
    assert row["questions"][0]["text"] == long[0]["text"] and "question_texts_cut_at" not in row


def test_the_warnings_are_for_those_who_may_read_the_round(ask):
    [row] = ask("marketplace_rounds_list", user=make_user("outsider"))["rounds"]
    assert "warnings" not in row


@pytest.mark.parametrize("question_ids", [[], None])
def test_a_page_too_long_for_one_answer_holds_fewer_submissions_and_the_next_follows(ask, round_, question_ids):
    asked = {} if question_ids is None else {"question_ids": question_ids}
    seen, offset = [], 0
    for _ in range(3):
        out = ask("marketplace_round_responses", offset=offset, limit=200, **asked)
        assert "answer_cut" not in out and _size(out) <= AGENT_ANSWER_CHARS
        assert 0 < out["count"] == len(out["responses"]) < 200
        assert out["total"] == 1000 and out["truncated"]
        assert out["next_offset"] == offset + out["count"]
        assert f"{out['count']} of the 200" in out["page_shortened"]
        seen += [r["response_id"] for r in out["responses"]]
        offset = out["next_offset"]
    rows = round_.responses.order_by("source_form", "source_row", "pk").values_list("pk", flat=True)
    assert seen == list(rows[: len(seen)])


def test_the_last_page_ends_the_reading(ask):
    out = ask("marketplace_round_responses", offset=980, question_ids=[])
    assert (out["count"], out["next_offset"], out["truncated"]) == (20, None, False)
    assert "page_shortened" not in out


def test_a_script_and_a_named_part_still_get_the_whole_page(ask):
    """A script pages by the limit it asked for, and `answer_path` counts from the whole page."""
    assert ask("marketplace_round_responses", receives=None)["count"] == 200
    assert ask("marketplace_round_responses", answer_path="*")["count"] == 200
    assert ask("marketplace_round_responses", answer_path="responses.199.source_row")["value"] is not None


def test_one_submission_too_long_by_itself_is_outlined_not_skipped(ask, round_):
    first = round_.responses.order_by("source_form", "source_row", "pk").first()
    first.responses = {round_.questions[0]["id"]: "x" * 60_000}
    first.save()
    out = ask("marketplace_round_responses")
    assert "answer_cut" in out and out["count"] == 1 and out["next_offset"] == 1
