"""The core's rules, as readers see them."""

from __future__ import annotations

import pytest

from connect_labs.warehouse import core


@pytest.mark.parametrize("raw,expected", [(0, None), (None, None), ("", None), (30, 30)])
def test_retention_zero_means_every_visit_is_kept(settings, raw, expected):
    settings.PULSE_EVENT_RETENTION_DAYS = raw
    assert core.visit_history_days() == expected


@pytest.mark.django_db
def test_a_report_window_is_answered_from_visits_when_every_visit_is_kept():
    import datetime as dt

    from django.utils import timezone

    from connect_labs.pulse import geo
    from connect_labs.pulse.models import PulseEvent, PulseGridCell

    old = timezone.now() - dt.timedelta(days=400)
    PulseEvent.objects.create(
        connect_visit_id=1,
        opportunity_id=1,
        field_ts=old,
        sync_ts=old,
        lat=11.03,
        lon=7.63,
        country="NG",
        status="approved",
    )
    PulseGridCell.objects.create(lat_q=1103, lon_q=763, country="NG", service_slug="chc", program_id=1, n=9)
    sc = {
        "window_from": old - dt.timedelta(days=1),
        "events": PulseEvent.objects.all(),
        "works": PulseEvent.objects.none(),
    }
    # Retention 0 read as a zero-day window sent every windowed report to the all-time grid.
    assert geo.resolve(sc, PulseGridCell.objects.all(), retention_days=None).source == "events"
    assert geo.resolve(sc, PulseGridCell.objects.all(), retention_days=30).source == "grid"
