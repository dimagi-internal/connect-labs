"""Building the countries' place lists before anyone opens them. Every organisation is invented."""

from __future__ import annotations

import pytest
from django.conf import settings

from config import celery_app
from connect_labs.marketplace.models import OrgProfile
from connect_labs.microplans.core import place_index
from connect_labs.solicitations import geography, tasks
from connect_labs.solicitations.geography_models import OrgServiceAreas
from connect_labs.solicitations.tests.factories import make_call, make_org

pytestmark = pytest.mark.django_db


def test_the_countries_most_organisations_work_in_come_first():
    said, listed, both = make_org("said"), make_org("listed"), make_org("both")
    OrgServiceAreas.objects.create(org=said, areas=[{"country": "UGA"}, {"country": "UGA"}, {"country": "KEN"}])
    OrgProfile.objects.create(org=listed, country_iso3="NGA", countries=["Nigeria", "Uganda", "Atlantis"])
    OrgServiceAreas.objects.create(org=both, areas=[{"country": "UGA"}])
    OrgProfile.objects.create(org=both, countries=["Nigeria"])
    make_call(make_org("owner"), service_area_limits=[{"country": "GHA"}])
    assert geography.countries_worked_in() == ["UGA", "NGA", "KEN", "GHA"]


def test_one_country_failing_does_not_stop_the_others(monkeypatch):
    def prepare(iso3):
        if iso3 == "NGA":
            raise OSError("down")
        return "built"

    monkeypatch.setattr(geography, "countries_worked_in", lambda: ["UGA", "NGA", "KEN"])
    monkeypatch.setattr(place_index, "prepare", prepare)
    assert tasks.prepare_place_lists() == {"ready": 0, "built": 2, "failed": 1, "left": 0}


def test_a_run_out_of_time_leaves_the_rest_for_the_next(monkeypatch):
    monkeypatch.setattr(geography, "countries_worked_in", lambda: ["UGA", "NGA"])
    monkeypatch.setattr(place_index, "prepare", lambda iso3: pytest.fail("started another"))
    assert tasks.prepare_place_lists(max_seconds=-1)["left"] == 2


def test_it_is_scheduled():
    entry = settings.CELERY_BEAT_SCHEDULE["solicitations-prepare-place-lists"]
    assert entry["task"] in celery_app.tasks
