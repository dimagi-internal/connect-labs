"""Where we work: proven delivery placed in admin areas (pulse/where.py).

The two things that would be silently wrong here are tested hardest: counting a
visit twice (it is in a grid cell AND still in the event table until pruned),
and mixing two boundary providers inside one admin level.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.urls import reverse
from django.utils import timezone

from connect_labs.labs.admin_boundaries.models import AdminBoundary
from connect_labs.pulse import where
from connect_labs.pulse.models import PulseEvent, PulseGridCell, PulseOpportunity, PulseScalar


class TestChooseSources:
    def test_one_source_per_level_with_grid3_first_at_level_three(self):
        counts = {
            ("NGA", 1, "geoboundaries"): 37,
            ("NGA", 1, "geopode"): 37,
            ("NGA", 2, "geopode"): 774,
            ("NGA", 3, "geopode"): 9308,
            ("NGA", 3, "grid3"): 9308,
        }
        assert where.choose_sources(counts, "NGA", 3) == {1: "geoboundaries", 2: "geopode", 3: "grid3"}

    def test_a_missing_level_is_left_out_so_the_deepest_is_known(self):
        counts = {("ETH", 1, "geoboundaries"): 11, ("ETH", 2, "geopode"): 109, ("ETH", 2, "geoboundaries"): 74}
        assert where.choose_sources(counts, "ETH", 3) == {1: "geoboundaries", 2: "geoboundaries"}

    def test_an_unknown_provider_is_used_only_when_nothing_preferred_exists(self):
        assert where.choose_sources({("XYZ", 1, "labs"): 4}, "XYZ", 3) == {1: "labs"}

    def test_somalia_stops_at_its_district_level(self):
        assert where.target_level("SO") == 2
        assert where.target_level("NG") == 3
        assert where.level_names("NG") == ["State", "LGA", "Ward"]
        assert where.level_names("ZZ") == ["Level 1", "Level 2", "Level 3"]


class TestParents:
    def test_the_parent_is_the_heaviest_vote_not_the_first_point(self):
        placements = [
            ({1: ("s1", "Borno"), 2: ("l1", "Jere"), 3: ("w1", "Gongulong")}, 10),
            ({1: ("s2", "Yobe"), 2: ("l9", "Damaturu"), 3: ("w1", "Gongulong")}, 1),
        ]
        assert where.parents_by_area(placements, 3) == {"w1": {1: "Borno", 2: "Jere"}}


def _square(x, y, size=1.0):
    return MultiPolygon(Polygon(((x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y))))


_ids = iter(range(1, 10_000))


def _boundary(level, name, x, y, size, source):
    return AdminBoundary.objects.create(
        iso_code="NGA",
        admin_level=level,
        name=name,
        boundary_id=f"t{next(_ids)}",
        geometry=_square(x, y, size),
        source=source,
    )


@pytest.mark.django_db
class TestBuild:
    @pytest.fixture
    def nigeria(self):
        _boundary(1, "Borno", 10, 10, 2, "geoboundaries")
        _boundary(2, "Jere", 10, 10, 1, "geopode")
        ward = _boundary(3, "Gongulong", 10, 10, 0.5, "grid3")
        # The same ward from a second provider: must never be counted as well.
        _boundary(3, "Gongulong (geopode)", 10, 10, 0.5, "geopode")
        PulseOpportunity.objects.create(
            opportunity_id=1, name="CHC Borno", org_slug="partner-a", program_id=7, service_slug="chc", is_active=True
        )
        PulseOpportunity.objects.create(
            opportunity_id=2, name="Internal test", org_slug="dimagi", program_id=8, is_test=True
        )
        return ward

    def _event(self, vid, opp, folded, program=7, lat=10.2, lon=10.2, days_ago=None):
        now = timezone.now()
        # A folded visit predates the night it was folded; a new one came after.
        days_ago = days_ago if days_ago is not None else (5 if folded else 2)
        return PulseEvent.objects.create(
            connect_visit_id=vid,
            opportunity_id=opp,
            program_id=program,
            org_slug="partner-a",
            field_ts=now - dt.timedelta(days=days_ago),
            sync_ts=now,
            lat=lat,
            lon=lon,
            country="NG",
            service_slug="chc",
            status="approved",
            folded_at=now if folded else None,
        )

    def test_held_visits_are_attributed_and_cells_add_only_their_remainder(self, nigeria):
        # 40 services already folded into a cell, 3 of them still retained as events.
        PulseGridCell.objects.create(
            lat_q=1020,
            lon_q=1020,
            country="NG",
            service_slug="chc",
            program_id=7,
            n=40,
            first_ts=timezone.now() - dt.timedelta(days=400),
            last_ts=timezone.now() - dt.timedelta(days=4),
        )
        for vid in (1, 2, 3):
            self._event(vid, 1, folded=True)
        # 2 newer events not yet folded.
        for vid in (4, 5):
            self._event(vid, 1, folded=False)
        # A test opportunity's visit in the same ward is left out.
        self._event(6, 2, folded=False, program=8)

        summary = where.build()
        payload = PulseScalar.objects.get(key=where.SCALAR_KEY).value

        assert summary["areas"] == 1
        (area,) = payload["areas"]
        assert area["n"] == ["Borno", "Jere", "Gongulong"]
        assert area["lv"] == 3
        assert payload["countries"]["NG"]["sources"] == {"1": "geoboundaries", "2": "geopode", "3": "grid3"}

        rows = payload["rows"]
        assert sum(r[4] for r in rows) == 5  # only visits are shown
        attributed = [r for r in rows if r[3] is not None]
        assert [(r[3], r[4], r[5]) for r in attributed] == [(1, 5, 5)]  # every held visit names the opp
        assert not [r for r in rows if r[3] is None], "no unattributed rows: every service is a visit"
        assert payload["unbacked_history_services"] == 37  # the cell's 40, less its 3 held visits
        assert payload["attributed_share"] == 1.0
        assert set(payload["opps"]) == {"1"}
        assert payload["orgs"] == {"partner-a": "partner-a"}
        # No managing org recorded for the program, so the link goes through the LLO's own.
        assert payload["opps"]["1"]["connect_url"].endswith("/a/partner-a/opportunity/1/")

        geo = PulseScalar.objects.get(key=where.GEO_SCALAR_KEY).value
        assert [f["id"] for f in geo["features"]] == [area["id"]]

    def test_a_visit_with_no_country_is_not_placed_through_a_neighbour_with_one(self, nigeria):
        # Same coordinates, one row with a country and one without: only the
        # first can be placed; the other is reported, not borrowed.
        for vid in range(4):
            self._event(100 + vid, 1, folded=False)
        for vid in range(6):
            e = self._event(200 + vid, 1, folded=False)
            PulseEvent.objects.filter(pk=e.pk).update(country="")
        summary = where.build()
        payload = PulseScalar.objects.get(key=where.SCALAR_KEY).value
        assert sum(r[4] for r in payload["rows"]) == 4
        assert summary["unplaced_services"] == 6

    def test_points_outside_every_boundary_are_reported_not_dropped_silently(self, nigeria):
        for vid in range(9):
            self._event(300 + vid, 1, folded=False, lat=30.0, lon=30.0)
        summary = where.build()
        assert summary["areas"] == 0
        assert summary["unplaced_services"] == 9


@pytest.mark.django_db
class TestEndpoints:
    def test_anonymous_callers_are_refused(self, client):
        PulseScalar.objects.create(key=where.SCALAR_KEY, value={"rows": []})
        assert client.get(reverse("pulse:api_where")).status_code == 403
        assert client.get(reverse("pulse:api_where_geo")).status_code == 403

    def test_signed_in_reads_the_stored_payload(self, client, django_user_model):
        client.force_login(django_user_model.objects.create(username="u", email="u@dimagi.com"))
        assert client.get(reverse("pulse:api_where")).status_code == 404
        PulseScalar.objects.create(key=where.SCALAR_KEY, value={"rows": [[0, "chc", 7, None, 1, 0, None]]})
        response = client.get(reverse("pulse:api_where"))
        assert response.status_code == 200
        assert response.json()["rows"][0][1] == "chc"

    def test_the_page_requires_sign_in(self, client, django_user_model):
        assert client.get(reverse("pulse:where")).status_code == 302
        client.force_login(django_user_model.objects.create(username="v", email="v@dimagi.com"))
        assert client.get(reverse("pulse:where")).status_code == 200


@pytest.mark.django_db(transaction=True)
def test_reads_both_spines_in_one_snapshot_outside_any_transaction():
    # The beat task runs with no outer transaction, so this is the path that
    # sets REPEATABLE READ; inside a test transaction it is skipped.
    PulseGridCell.objects.create(lat_q=1, lon_q=1, country="NG", service_slug="chc", program_id=7, n=3)
    history, recent = where.collect_rows()
    assert [h[5] for h in history] == [3]
    assert recent == []


@pytest.mark.django_db
def test_re_fetched_old_visits_are_not_counted_twice_before_the_rebuild():
    # A full regrid re-fetches pruned visits as unfolded rows dated inside an existing
    # cell's span; they must come out of the cell's remainder, not be added on top.
    now = timezone.now()
    PulseGridCell.objects.create(
        lat_q=1020,
        lon_q=1020,
        country="NG",
        service_slug="chc",
        program_id=7,
        n=10,
        first_ts=now - dt.timedelta(days=300),
        last_ts=now - dt.timedelta(days=200),
    )
    for vid in range(4):
        PulseEvent.objects.create(
            connect_visit_id=900 + vid,
            opportunity_id=1,
            program_id=7,
            org_slug="a",
            field_ts=now - dt.timedelta(days=250),
            sync_ts=now,
            lat=10.2,
            lon=10.2,
            country="NG",
            service_slug="chc",
            status="approved",
        )
    history, recent = where.collect_rows()
    assert [h[5] for h in history] == [6]
    assert sum(r[6] for r in recent) == 4
