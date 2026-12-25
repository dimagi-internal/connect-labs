"""Accents come off quickly, and exactly as they did one character at a time. All data invented."""

import sys
import unicodedata

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import queries, screen
from connect_labs.marketplace.accents import strip_accents
from connect_labs.marketplace.tests.test_screen import GOOD, QUESTIONS, SETTINGS
from connect_labs.solicitations.local_models import Solicitation, SolicitationResponse
from connect_labs.supply_chain.runner import dimagi_org


def _one_at_a_time(text, form):
    return "".join(c for c in unicodedata.normalize(form, text) if not unicodedata.combining(c))


@pytest.mark.parametrize("form", ["NFD", "NFKD"])
def test_every_character_folds_as_it_did_one_at_a_time(form):
    every = [chr(c) for c in range(sys.maxunicode + 1) if not 0xD800 <= c <= 0xDFFF]
    # In blocks, so a character is also met beside others; "|" keeps marks from reordering across them.
    for start in range(0, len(every), 4096):
        text = "|".join(every[start : start + 4096])
        assert strip_accents(text, form) == _one_at_a_time(text, form)


def test_french_answers_lose_their_accents():
    assert strip_accents("Déjà enregistrée à Zinder, forêt") == "Deja enregistree a Zinder, foret"


def _call(submissions: dict[str, list[dict]]):
    call = Solicitation.objects.create(
        owner_org=dimagi_org(),
        slug="screen-reads",
        title="Screen reads",
        solicitation_type="eoi",
        status="active",
        questions=QUESTIONS,
        goals={"screen": screen.normalise(SETTINGS, {q["id"] for q in QUESTIONS})},
    )
    row = 2
    for slug, sent in submissions.items():
        org = LabsOrg.objects.create(slug=slug, name=slug.title())
        for answers in sent:
            SolicitationResponse.objects.create(
                solicitation=call,
                llo_entity=org,
                org_name=org.name,
                source_row=row,
                match_state=SolicitationResponse.MATCH_EMAIL,
                responses=answers,
            )
            row += 1
    return call


def _screened(call):
    applicants = queries.round_applicants(call, {})
    with CaptureQueriesContext(connection) as ctx:
        screen.attach(call, applicants)
    reads = [q["sql"] for q in ctx.captured_queries if '"responses"' in q["sql"]]
    return {a["org"].slug: a["screen"]["result"] for a in applicants}, reads


@pytest.mark.django_db
class TestTheScreenReadsAnApplicationOnce:
    def test_one_submission_each_is_not_read_again(self):
        results, reads = _screened(_call({"alder": [GOOD], "birch": [{}]}))
        assert results == {"alder": "pass", "birch": "fail"}
        assert reads == []

    def test_an_earlier_better_submission_still_counts(self):
        """Its latest is blank; the one before it passes, and only that organisation's are read."""
        results, reads = _screened(_call({"alder": [GOOD, {}], "cedar": [{}, GOOD], "birch": [{}]}))
        assert results == {"alder": "pass", "cedar": "pass", "birch": "fail"}
        assert len(reads) == 1
