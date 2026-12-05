"""The history walk leaves test opportunities out (connect-labs#3495).

Connect's export 404s many of them to the poller, so walking them only ever failed
and kept them in ``opportunities_remaining`` forever.
"""

from __future__ import annotations

import contextlib

import pytest

from connect_labs.pulse import ingest, tasks
from connect_labs.pulse.models import PulseCursor, PulseOpportunity

pytestmark = pytest.mark.django_db


def test_test_opportunities_are_not_walked_nor_counted_remaining(monkeypatch):
    PulseOpportunity.objects.create(opportunity_id=1, name="real", is_test=False)
    PulseOpportunity.objects.create(opportunity_id=2, name="test", is_test=True)
    for oid in (1, 2):
        PulseCursor.objects.create(opportunity_id=oid, endpoint=ingest.VISITS_ENDPOINT, backfill_complete=False)

    walked = []

    def fake_one(client, cursor, cutoff, **kw):
        walked.append(cursor.opportunity_id)
        cursor.backfill_complete = True
        cursor.save()
        return 0

    monkeypatch.setattr(tasks, "_backfill_one", fake_one)
    monkeypatch.setattr(tasks, "get_client", lambda **kw: contextlib.nullcontext(object()))
    result = tasks.backfill_visits(days=30)
    assert walked == [1]
    assert result["opportunities_remaining"] == 0
