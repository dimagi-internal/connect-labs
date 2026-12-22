"""A page that only labels visits it already holds reads the stored copy, however old (see
``SQLBackend.stored_visits_by_id``), instead of waiting for a whole opportunity to be read again."""

from datetime import timedelta

import pytest
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql.backend import SQLBackend
from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
from connect_labs.labs.analysis.pipeline import AnalysisPipeline

OPP = 9765


def _store(ids, label=None, expires_in=-120):
    RawVisitCache.objects.bulk_create(
        RawVisitCache(
            opportunity_id=OPP,
            pipeline_id=USER_VISITS_RAW_SLOT,
            visit_count=label or len(ids),
            expires_at=timezone.now() + timedelta(minutes=expires_in),
            visit_id=str(i),
            username="flw",
            status="approved",
            form_json={"form": {"n": i}},
        )
        for i in ids
    )


def _pipeline(fetched, refresh=False, size=500):
    """An AnalysisPipeline over the real store whose whole-opportunity fetch only records that it ran."""
    pipeline = AnalysisPipeline.__new__(AnalysisPipeline)
    pipeline.backend = SQLBackend()
    pipeline.request = type("R", (), {"GET": {"refresh": "1"} if refresh else {}})()
    pipeline.expected_visits_for = lambda opp_id: size
    pipeline.fetch_raw_visits = lambda **kw: fetched.append(kw) or [{"id": "fetched"}]
    return pipeline


@pytest.mark.django_db
def test_an_expired_copy_answers_without_a_fetch():
    _store([1, 2, 3])
    fetched = []
    rows = _pipeline(fetched).visits_for_display(OPP, {1, 3})
    assert sorted(r["id"] for r in rows) == ["1", "3"]
    assert {r["form_json"]["form"]["n"] for r in rows} == {1, 3}
    assert fetched == []


@pytest.mark.django_db
def test_a_visit_the_copy_lacks_is_left_out_not_fetched():
    _store([1, 2])
    fetched = []
    assert [r["id"] for r in _pipeline(fetched).visits_for_display(OPP, {2, 99}, skip_form_json=True)] == ["2"]
    assert fetched == []


@pytest.mark.django_db
def test_nothing_stored_still_reads_a_small_opportunity():
    fetched = []
    assert _pipeline(fetched).visits_for_display(OPP, {1}) == [{"id": "fetched"}]
    assert fetched == [{"opportunity_id": OPP, "filter_visit_ids": {1}, "skip_form_json": False}]


@pytest.mark.django_db
@pytest.mark.parametrize("size", [154_000, 0, None])
def test_nothing_stored_never_reads_a_large_or_unknown_opportunity(size):
    fetched = []
    assert _pipeline(fetched, size=size).visits_for_display(OPP, {1}) == []
    assert fetched == []


@pytest.mark.django_db
def test_an_asked_for_refresh_still_fetches():
    _store([1])
    fetched = []
    _pipeline(fetched, refresh=True).visits_for_display(OPP, {1})
    assert len(fetched) == 1
