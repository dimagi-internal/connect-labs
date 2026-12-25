"""What opening a round's page reads. All data invented.

An applicant's answers are the largest column on the page, and `round_applicants`
already loads them once. Each further read of them all is paid by everyone who
opens the round, and grows with it.
"""

import datetime as dt

import pytest
from canopy_sdk.testing.built_once import built_once
from django.db import connection
from django.test.utils import CaptureQueriesContext

from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import queries, screen, tool_choice
from connect_labs.marketplace.models import OrgProfile
from connect_labs.marketplace.tests.test_screen import GOOD, QUESTIONS, SETTINGS
from connect_labs.solicitations.local_models import Solicitation, SolicitationResponse
from connect_labs.supply_chain.runner import dimagi_org

pytestmark = pytest.mark.django_db

PHONE = {"id": "phone", "text": "Primary contact phone number"}


def _apply(call, org, row, day, answers):
    return SolicitationResponse.objects.create(
        solicitation=call,
        llo_entity=org,
        org_name=org.name,
        source_row=row,
        match_state=SolicitationResponse.MATCH_EMAIL,
        submission_date=dt.datetime(2026, 11, day, tzinfo=dt.timezone.utc),
        responses=answers,
    )


@built_once
def call():
    call = Solicitation.objects.create(
        owner_org=dimagi_org(),
        slug="cost-2026",
        title="Cost",
        status="active",
        questions=[*QUESTIONS, PHONE],
        priority_countries=["Kenya"],
        goals={"screen": screen.normalise(SETTINGS, {q["id"] for q in QUESTIONS})},
    )
    for i, slug in enumerate(["alder", "birch", "cedar"]):
        org = LabsOrg.objects.create(slug=slug, name=slug.title())
        OrgProfile.objects.create(org=org, countries=["Nigeria", "Kenya"])
        # Only the phone says which of the two countries it is based in.
        _apply(call, org, i + 2, i + 1, {**GOOD, "phone": "+254712345678" if i else "+2348012345678"})
    return call


def _whole_answers_read(captured) -> list[str]:
    """The queries that select the answers column itself, not one key of it."""
    return [q["sql"] for q in captured if '"responses",' in q["sql"] or '"responses" FROM' in q["sql"]]


def test_the_guard_sees_a_read_of_the_answers(call):
    with CaptureQueriesContext(connection) as ctx:
        queries.round_applicants(call, {})
    assert len(_whole_answers_read(ctx.captured_queries)) == 1


def test_the_trend_reads_no_whole_answers_and_still_places_by_phone(call):
    with CaptureQueriesContext(connection) as ctx:
        trend = queries.submission_trend(call)
    assert _whole_answers_read(ctx.captured_queries) == []
    assert [(b["count"], b["priority"]) for b in trend] == [(1, 0), (1, 1), (1, 1)]


def test_the_trend_agrees_with_the_table_on_who_is_in_a_priority_country(call):
    in_table = sum(a["home_country"] == "Kenya" for a in queries.round_applicants(call, {}))
    assert sum(b["priority"] for b in queries.submission_trend(call)) == in_table == 2


def test_an_answer_is_folded_once_however_many_options_are_looked_for(monkeypatch):
    """Folding costs the length of the answer, so folding it per option multiplied it by the options."""
    cell = "It works offline, A donor réquired it, " + "we train every supervisor " * 20
    folded = []
    plain = tool_choice._plain
    monkeypatch.setattr(tool_choice, "_plain", lambda text: folded.append(text) or plain(text))

    class Followup:
        answers = {"why": cell}

    options = [{"label": f"R{i}", "kind": "own", "answers": [f"Reason {i}"]} for i in range(12)]
    options.append({"label": "Donor", "kind": "outside", "answers": ["A donor required"]})
    row = tool_choice.row(
        {"question": "Q", "reasons": {"questions": ["why"], "options": options}},
        [({"name": "Alder"}, [Followup()])],
    )
    assert row["organisations"][0]["reasons"] == ["Donor"]
    assert folded.count(cell.strip()) == 1
