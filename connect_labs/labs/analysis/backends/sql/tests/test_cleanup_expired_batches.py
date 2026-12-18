"""The hourly purge deletes expired cache rows in short batches, and only expired ones."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql.models import RawVisitCache, delete_expired_in_batches

OPP_ID = 424242


def _row(visit_id: int, expires_at):
    return RawVisitCache(
        opportunity_id=OPP_ID,
        pipeline_id=1,
        visit_count=1,
        expires_at=expires_at,
        visit_id=visit_id,
        username="u",
        form_json={},
    )


@pytest.mark.django_db
def test_purge_deletes_every_expired_row_in_batches_and_keeps_live_ones():
    now = timezone.now()
    RawVisitCache.objects.bulk_create(
        [_row(i, now - timedelta(minutes=5)) for i in range(7)]
        + [_row(100 + i, now + timedelta(hours=1)) for i in range(3)]
    )

    with CaptureQueriesContext(connection) as ctx:
        deleted = delete_expired_in_batches(RawVisitCache, batch_size=3)

    assert deleted == 7
    assert RawVisitCache.objects.filter(opportunity_id=OPP_ID).count() == 3
    assert not RawVisitCache.objects.filter(opportunity_id=OPP_ID, expires_at__lt=now).exists()
    deletes = [q["sql"] for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("DELETE")]
    assert len(deletes) == 3, "7 rows in batches of 3 is three statements, not one"


@pytest.mark.django_db
def test_cleanup_expired_uses_the_batched_purge():
    RawVisitCache.objects.bulk_create([_row(1, timezone.now() - timedelta(minutes=1))])
    assert RawVisitCache.cleanup_expired() == 1


@pytest.mark.django_db
def test_the_hourly_purge_also_clears_expired_entity_results():
    from connect_labs.labs.analysis.backends.sql.models import ComputedEntityCache
    from connect_labs.labs.tasks import cleanup_expired_sql_cache

    past = timezone.now() - timedelta(hours=1)
    future = timezone.now() + timedelta(hours=1)
    for entity, expires in (("gone", past), ("kept", future)):
        ComputedEntityCache.objects.create(
            opportunity_id=1, pipeline_id=1, config_hash="c", visit_count=1, expires_at=expires, entity_id=entity
        )
    assert cleanup_expired_sql_cache()["entity"] == 1
    assert list(ComputedEntityCache.objects.values_list("entity_id", flat=True)) == ["kept"]
