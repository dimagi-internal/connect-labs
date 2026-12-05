"""Program filtering.

The rule the whole feature rests on: a filter must move EVERY figure on the
screen. Leaving a server-side total unfiltered above a filtered map is the same
defect class as the inferred poller and the head-sliced replay — a number that
is true about something other than what is being asked.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from connect_labs.pulse.models import PulseEvent, PulseGridCell, PulseOpportunity, PulseProgram, PulseScalar, PulseWork


@pytest.fixture
def two_programs(db, settings, django_user_model):
    django_user_model.objects.create(username="poller-account")
    settings.PULSE_POLLER_USERNAME = "poller-account"

    PulseProgram.objects.create(program_id=1, name="ECD Nigeria 2025", delivery_type="ecd")
    PulseProgram.objects.create(program_id=2, name="Readers - NG - Program 1", delivery_type="readers")
    PulseProgram.objects.create(program_id=3, name="[TEST 02] Dimagi-GW CHC", delivery_type="chc", is_test=True)

    for pid, opp, n, svc in ((1, 100, 40, "ecd"), (2, 200, 10, "readers"), (3, 300, 7, "chc")):
        PulseOpportunity.objects.create(
            opportunity_id=opp,
            name=f"opp {opp}",
            program_id=pid,
            service_slug=svc,
            is_active=True,
            lifetime_visit_count=n * 10,
        )
        for i in range(n):
            PulseEvent.objects.create(
                connect_visit_id=pid * 1000 + i,
                opportunity_id=opp,
                program_id=pid,
                field_ts=timezone.now() - timedelta(hours=i % 20),
                sync_ts=timezone.now(),
                lat=11.0,
                lon=7.6,
                country="NG",
                status="approved",
                service_slug=svc,
                worker_hash="w" * 20,
                usd_to_worker="0.50",
            )
            PulseWork.objects.create(
                work_key=f"{pid}-{i}",
                opportunity_id=opp,
                program_id=pid,
                status="approved",
                country="NG",
                service_slug=svc,
                created_ts=timezone.now(),
                usd_to_worker="0.50",
                usd_to_org="0.25",
            )
    PulseScalar.objects.create(key="scope", value={"opportunities": 3, "lifetime_visits": 570, "programs": 3})
    PulseGridCell.objects.create(
        lat_q=1100, lon_q=760, n=500, approved_n=500, flagged_n=0, country="NG", service_slug="ecd"
    )
    PulseGridCell.objects.create(
        lat_q=1101, lon_q=761, n=90, approved_n=90, flagged_n=0, country="NG", service_slug="readers"
    )


def summary(client, **params):
    return client.get(reverse("pulse:api_summary"), params).json()


@pytest.mark.django_db
class TestEveryFigureMoves:
    def test_unfiltered_sees_everything(self, client, two_programs):
        d = summary(client)
        assert d["stored"]["events"] == 57
        assert d["money"]["works"] == 57
        assert d["program"] is None

    def test_filtering_moves_events_money_and_scope_together(self, client, two_programs):
        d = summary(client, program=1)
        assert d["program"]["name"] == "ECD Nigeria 2025"
        assert d["stored"]["events"] == 40, "map/ticker not filtered"
        assert d["money"]["works"] == 40, "money spine not filtered"
        # The headline scale must not keep describing the whole estate.
        assert d["scope"]["opportunities"] == 1
        assert d["scope"]["lifetime_visits"] == 400
        assert len(d["opportunities"]) == 1

    def test_a_second_program_gives_its_own_numbers(self, client, two_programs):
        d = summary(client, program=2)
        assert d["stored"]["events"] == 10
        assert d["money"]["works"] == 10
        assert d["scope"]["lifetime_visits"] == 100

    def test_an_unknown_program_falls_back_to_everything(self, client, two_programs):
        """Better to show the whole estate than an empty screen with no cause."""
        assert summary(client, program=9999)["stored"]["events"] == 57
        assert summary(client, program="not-a-number")["stored"]["events"] == 57


@pytest.mark.django_db
class TestMenu:
    def test_offers_real_programs_by_volume(self, client, two_programs):
        menu = summary(client)["programs"]
        assert [m["name"] for m in menu] == ["ECD Nigeria 2025", "Readers - NG - Program 1"]

    def test_excludes_test_programs(self, client, two_programs):
        """They carry real volume, so they cannot be spotted by size."""
        assert all("TEST" not in m["name"] for m in summary(client)["programs"])

    def test_excludes_programs_with_no_delivery(self, client, two_programs):
        PulseProgram.objects.create(program_id=4, name="Never Ran", delivery_type="chc")
        assert all(m["name"] != "Never Ran" for m in summary(client)["programs"])

    def test_carries_a_label_without_inventing_one(self, client, two_programs):
        by_name = {m["name"]: m for m in summary(client)["programs"]}
        assert by_name["ECD Nigeria 2025"]["service_label"] == "Early childhood development"


@pytest.mark.django_db
class TestOtherEndpoints:
    def test_events_endpoint_is_filtered(self, client, two_programs):
        d = client.get(reverse("pulse:api_events"), {"program": 2}).json()
        assert {r[5] for r in d["events"]} == {200}

    def test_replay_is_filtered_and_still_samples(self, client, two_programs):
        d = client.get(reverse("pulse:api_replay"), {"program": 1, "hours": 48, "limit": 10}).json()
        assert d["sampled"] is True
        assert {r[5] for r in d["events"]} == {100}, "another program leaked into a filtered replay"
        assert d["matched"] == 40

    def test_grid_narrows_by_delivery_type(self, client, two_programs):
        """Cells predate program attribution — their source rows are deleted —
        so they filter by delivery type, and the response says so."""
        d = client.get(reverse("pulse:api_grid"), {"program": 1}).json()
        assert d["filtered_by"] == "ecd"
        assert [c[6] for c in d["cells"]] == ["ecd"]

    def test_grid_unfiltered_reports_no_narrowing(self, client, two_programs):
        assert client.get(reverse("pulse:api_grid")).json()["filtered_by"] is None


@pytest.mark.django_db
class TestEcdLabelling:
    def test_ecd_is_named_not_dumped_in_service_delivery(self, client, two_programs):
        """163,473 ECD visits rendered as the generic bucket on prod because the
        name regex had no `ecd` pattern."""
        names = {s["name"] for s in summary(client)["money"]["by_service"]}
        assert "Early childhood development" in names
        assert "Unclassified" not in names

    def test_an_unmapped_delivery_type_shows_its_code_not_a_guess(self):
        from connect_labs.pulse.normalize import service_label

        assert service_label("xyz") == "XYZ"
        assert service_label("") == "Unclassified"


@pytest.mark.django_db
class TestMenuOrdering:
    """Stored events are a 30-day window; lifetime volume is all history.

    Ordering on lifetime alone put the largest DORMANT program at the top of
    the menu — on prod, "[Batch 04] Dimagi-GiveWell CHC Program" with 547,474
    services and not one point on the map, because none of them are recent.
    """

    def test_currently_delivering_programs_come_first(self, client, two_programs):
        # A huge program that finished: big lifetime, no events.
        PulseProgram.objects.create(program_id=5, name="Finished Big", delivery_type="chc")
        PulseOpportunity.objects.create(
            opportunity_id=500, name="old", program_id=5, service_slug="chc", lifetime_visit_count=999_999
        )

        menu = summary(client)["programs"]
        assert menu[0]["name"] != "Finished Big", "a dormant program leads the menu"
        assert menu[-1]["name"] == "Finished Big"
        assert menu[0]["recent_events"] > 0

    def test_menu_reports_recent_volume_so_dormancy_is_visible(self, client, two_programs):
        by_name = {m["name"]: m for m in summary(client)["programs"]}
        assert by_name["ECD Nigeria 2025"]["recent_events"] == 40


@pytest.mark.django_db
class TestServiceResync:
    def test_changing_derivation_pushes_onto_stored_rows(self, two_programs):
        """service_slug is denormalised onto every event and work at ingest, so
        deriving it differently fixes nothing on its own — 186,632 works stayed
        in the unclassified bucket on prod after the delivery-type change.
        """
        from connect_labs.pulse import ingest

        PulseWork.objects.filter(opportunity_id=100).update(service_slug="other")
        PulseEvent.objects.filter(opportunity_id=100).update(service_slug="other")

        assert ingest.resync_service_slugs() > 0

        assert not PulseWork.objects.filter(opportunity_id=100, service_slug="other").exists()
        assert not PulseEvent.objects.filter(opportunity_id=100, service_slug="other").exists()
        assert PulseWork.objects.filter(opportunity_id=100, service_slug="ecd").count() == 40

    def test_is_a_no_op_once_everything_agrees(self, two_programs):
        from connect_labs.pulse import ingest

        ingest.resync_service_slugs()
        assert ingest.resync_service_slugs() == 0


class TestServiceLabels:
    """These strings are what a funder reads above the numbers.

    Connect publishes `delivery_type` as a slug and no display text, so every
    label is a decision made here. The first set was written from the slugs
    alone and three were wrong — `chc` is the Child Health Campaign, not a
    "community health case"; `readers` is Readers Distribution, not a reading
    assessment. Wrong labels do not look uncertain, so they sat above correct
    figures indefinitely. Confirmed names are pinned here.
    """

    def test_confirmed_names_are_exact(self):
        from connect_labs.pulse.normalize import service_label

        assert service_label("chc") == "Child Health Campaign"
        assert service_label("readers") == "Readers Distribution"
        assert service_label("mbw") == "Mother Baby Wellness"

    def test_the_regex_fallback_agrees_with_the_delivery_type_labels(self):
        """The name regex still labels the 168 opportunities whose program has
        no delivery type. If it disagrees, the same work is named two ways
        depending on which path found it."""
        from connect_labs.pulse.normalize import _SERVICE_PATTERNS, service_label

        for _pattern, slug, label in _SERVICE_PATTERNS:
            assert label == service_label(slug), f"{slug} is labelled two different ways"

    def test_an_absent_delivery_type_is_named_as_absent(self):
        """`other` means Connect published no delivery type for the program —
        168 opportunities and ~46k units of work. "Service delivery" read like a
        category rather than the absence of one."""
        from connect_labs.pulse.normalize import service_label

        assert service_label("") == "Unclassified"
        assert service_label("other") == "Unclassified"

    def test_every_delivery_type_in_use_has_a_confirmed_name(self):
        """All twelve types Connect actually uses are now named. The check is
        kept as a list rather than a loop over SERVICE_LABELS so a NEW slug
        appearing upstream fails here instead of quietly rendering as a code on
        a funder's screen."""
        from connect_labs.pulse.normalize import service_label

        expected = {
            "chc": "Child Health Campaign",
            "ecd": "Early childhood development",
            "mbw": "Mother Baby Wellness",
            "kmc": "Kangaroo Mother Care",
            "readers": "Readers Distribution",
            "malaria": "Malaria",
            "ivp": "Infant Vaccine Promotion",
            "hhs": "Household Safety Check",
            "wellme": "Worker Wellbeing",
            "nutrition": "Ready-to-Use Therapeutic Food (RUTF)",
            "interview": "Interviews",
            "ace": "ACE",
        }
        for slug, label in expected.items():
            assert service_label(slug) == label

    def test_a_slug_nobody_has_named_still_renders_as_a_code(self):
        """The fallback has to survive: Connect can add a delivery type at any
        time, and a guess would be worse than a visible code."""
        from connect_labs.pulse.normalize import service_label

        assert service_label("brand-new-thing") == "BRAND-NEW-THING"


@pytest.mark.django_db
class TestGridProgramAttribution:
    """Density has to narrow with the filter, not just the points.

    Before this, cells keyed on (lat, lon, service_slug) only, so a map filtered
    to a Nigeria program still glowed across Cameroon and DR Congo — every
    cell of that delivery type, anywhere — beside a header reading
    "COUNTRIES 1".
    """

    def test_the_grid_records_the_program(self, two_programs):
        from connect_labs.pulse.models import PulseGridCell
        from connect_labs.warehouse.transforms import build_grid

        old = timezone.now() - timedelta(days=400)
        PulseEvent.objects.filter(opportunity_id=100).update(field_ts=old)
        build_grid()

        cells = PulseGridCell.objects.exclude(program_id=None)
        assert cells.exists(), "the grid dropped the program it was given"
        held = set(PulseEvent.objects.exclude(program_id=None).values_list("program_id", flat=True))
        assert set(cells.values_list("program_id", flat=True)) == held

    def test_two_programs_in_one_place_stay_separate(self, two_programs):
        """Same coordinates, different programs — they must not merge into one
        cell, or filtering could never separate them again."""
        from connect_labs.pulse.models import PulseGridCell
        from connect_labs.warehouse.transforms import build_grid

        old = timezone.now() - timedelta(days=400)
        PulseEvent.objects.update(field_ts=old, lat=11.0, lon=7.6)
        build_grid()

        at_point = PulseGridCell.objects.filter(lat_q=1100, lon_q=760)
        assert at_point.count() >= 2
        assert len(set(at_point.values_list("program_id", flat=True))) >= 2

    def test_filtered_grid_prefers_exact_cells(self, client, two_programs):
        from connect_labs.warehouse.transforms import build_grid

        old = timezone.now() - timedelta(days=400)
        PulseEvent.objects.update(field_ts=old)
        build_grid()

        d = client.get(reverse("pulse:api_grid"), {"program": 1}).json()
        assert d["exact"] is True
        assert {c[7] for c in d["cells"]} == {1}

    def test_legacy_cells_fall_back_and_say_so(self, client, two_programs):
        """Cells folded before attribution existed carry a null program. They
        stand in until a regrid, and the response must not claim exactness."""
        from connect_labs.pulse.models import PulseGridCell

        PulseGridCell.objects.update(program_id=None)
        d = client.get(reverse("pulse:api_grid"), {"program": 1}).json()
        assert d["exact"] is False
        assert d["filtered_by"] == "ecd"
        assert all(c[6] == "ecd" for c in d["cells"])

    def test_unfiltered_grid_is_exact_by_definition(self, client, two_programs):
        d = client.get(reverse("pulse:api_grid")).json()
        assert d["exact"] is True
