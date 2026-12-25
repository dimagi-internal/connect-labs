"""The import, credible scoring and separating lock a round before its applications.

On 2026-12-25 an import held applications and wanted their round while a credible
scoring held the round and wanted an application: Postgres ended the scoring's save
with "deadlock detected". One order for all three rules that out. All data invented.
"""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.db import connection
from django.test.utils import CaptureQueriesContext

from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import credibility
from connect_labs.marketplace.eoi import ingest_round
from connect_labs.marketplace.separate import separate
from connect_labs.solicitations.local_models import Solicitation
from connect_labs.supply_chain.runner import dimagi_org

pytestmark = pytest.mark.django_db

ROUND = '"solicitations_solicitation"'
APPLICATION = '"solicitations_solicitationresponse"'
SHEET = [
    ["Timestamp", "Organization name", "Valid email address", "Country"],
    ["3/4/2026 09:00:00", "Larkspur Aid", "ghana@example.invalid", "Ghana"],
    ["3/5/2026 09:00:00", "Larkspur Aid", "togo@example.invalid", "Togo"],
]


@built_once
def org():
    return LabsOrg.objects.create(slug="larkspur-aid", name="Larkspur Aid")


@built_once
def call(org):
    call = Solicitation.objects.create(
        owner_org=dimagi_org(), slug="lantern-2026", title="Lantern", status="closed", response_spreadsheet_id="x"
    )
    ingest_round(call, SHEET)
    return call


def _locked(queries) -> list[str]:
    """The tables whose rows these statements lock, in order."""
    tables = []
    for sql in (q["sql"] for q in queries):
        for table in (ROUND, APPLICATION):
            reads = f"FROM {table}" in sql and ("FOR UPDATE" in sql or "FOR NO KEY UPDATE" in sql)
            if reads or sql.startswith((f"UPDATE {table}", f"INSERT INTO {table}")):
                tables.append(table)
                break
    return tables


def test_an_import_locks_the_round_first(call):
    with CaptureQueriesContext(connection) as queries:
        ingest_round(call, SHEET)
    locked = _locked(queries)
    assert locked[0] == ROUND and APPLICATION in locked


def test_a_credible_score_locks_the_round_first(call, member):
    response = call.responses.first()
    with CaptureQueriesContext(connection) as queries:
        assert credibility._save(call, response, {"capability": 4, "quality": 4}, "digest", "m", member)
    # Its application is locked only by the foreign key's check, at COMMIT.
    assert _locked(queries) == [ROUND]


def test_separating_locks_the_round_first(call, org, member):
    second = call.responses.get(source_row=3)
    with CaptureQueriesContext(connection) as queries:
        separate(member, org, [second.pk], why="Two registrations", country="Togo", dry_run=False)
    locked = _locked(queries)
    assert locked[0] == ROUND and APPLICATION in locked
