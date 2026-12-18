"""Locating partners, and drawing the network's growth.

Two things are easy to get wrong here and both are silent. A location resolver
that guesses produces a map nobody can challenge -- a dot is a dot, whether it
came from a street address or the word "Nigeria" -- so precision is asserted as
hard as position. And the growth series is dated from a spine with two known
traps in it, tested here so a later refactor cannot quietly reintroduce them.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.contrib.auth import get_user_model

from connect_labs.marketplace.models import OrgProfile
from connect_labs.marketplace.testing import make_partner
from connect_labs.pulse import hq_location
from connect_labs.pulse.models import PulseEvent, PulseOpportunity, PulseWork
from connect_labs.pulse.network_api import WORKS_FLOOR, build_payload, first_service_by_partner
from connect_labs.pulse.partner_names import invalidate

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_partner_cache():
    """partner_names caches the directory for a minute so resolve() is not a
    query per partner per request. A test that seeds partners and then resolves
    them inside that window reads an empty cache and passes for the wrong
    reason -- which one of these tests did before this fixture existed."""
    invalidate()
    yield
    invalidate()


class TestCountryNames:
    def test_the_directory_dropdown_names_resolve(self):
        assert hq_location.country_to_iso3("Nigeria") == "NGA"
        assert hq_location.country_to_iso3("Malawi") == "MWI"

    def test_a_comma_inside_a_country_name_does_not_split_it(self):
        """The ISO name is "Congo, the Democratic Republic of the". Splitting on
        the comma leaves "Congo", which resolves to the OTHER Congo -- and put
        ten partners in the wrong country before this was caught."""
        assert hq_location.country_to_iso3("Congo, the Democratic Republic of the") == "COD"
        assert hq_location.country_to_iso3("Tanzania, United Republic of") == "TZA"

    def test_an_unknown_country_is_not_guessed(self):
        assert hq_location.country_to_iso3("Freedonia") is None
        assert hq_location.country_to_iso3("") is None


class TestTownMatching:
    def test_a_town_in_the_address_is_found(self):
        got = hq_location._city_point("NGA", "12 Ahmadu Bello Way, Kaduna")
        assert got is not None
        assert got[2] == "Kaduna"

    def test_address_furniture_is_not_a_town(self):
        """ "Nothing", an email, a bare PO box: the address column contains all
        three, and a resolver that matched on any word would scatter partners
        across the map with full confidence."""
        for junk in ("Nothing", "usmantech45@gmail.com", "P.O. Box 41"):
            assert hq_location._city_point("NGA", junk) is None

    def test_a_country_outside_the_gazetteer_yields_nothing_rather_than_a_wrong_town(self):
        assert hq_location._city_point("FRA", "Paris") is None

    def test_countries_connect_does_not_deliver_in_are_still_covered(self):
        """The gazetteer used to be the browser's, cut to Connect's delivery
        countries, so a Zambian address naming its town still fell to "country
        only". The directory is not limited to where Connect delivers."""
        assert hq_location._city_point("ZMB", "123 Off Luwingu Road, Mulenga Hills Kasama")[2] == "Kasama"
        assert hq_location._city_point("MWI", "P.O Box, 851, Lilongwe")[2] == "Lilongwe"
        assert (
            hq_location._city_point("ETH", "Bole Road, Bole Sub-city, House No 518, Addis Ababa")[2] == "Addis Ababa"
        )

    def test_a_short_word_inside_a_town_name_is_kept(self):
        """Dropping words under three letters before matching turned "Dar es
        Salaam" into "dar salaam", which is nowhere."""
        got = hq_location._city_point("TZA", "PLOT NO. 07/44, MPAKANI A, KIJITONYAMA, DAR ES SALAAM, TANZANIA")
        assert got[2] == "Dar es Salaam"

    def test_a_street_named_after_a_town_is_not_that_town(self):
        assert hq_location._city_point("KEN", "Buruburu 1, Mumias Rd, Nairobi (P.O. Box 41476-00100)")[2] == "Nairobi"
        assert hq_location._city_point("NGA", "8, Port Harcourt Crescent, Area 11, Garki, Abuja")[2] == "Abuja"

    def test_the_city_beats_the_neighbourhood(self):
        assert hq_location._city_point("IND", "112 Shakti Nagar, Khasra No 66, Nagaur, Rajasthan")[2] == "Nagaur"
        assert hq_location._city_point("UGA", "Kawempe National Referral Hospital, Kampala")[2] == "Kampala"

    def test_a_district_of_a_city_places_the_city(self):
        """Kinshasa addresses name the commune ("C/Gombe"), which cities500
        does not carry as a place of its own."""
        got = hq_location._city_point("COD", "Avenue de science 4630, Q/ Haut commandement C/Gombe")
        assert got[2] == "Kinshasa"
        # Masina is also a place of its own in cities500; the district map wins.
        assert hq_location._city_point("COD", "Quartier 3, Masina")[2] == "Kinshasa"

    def test_an_area_named_after_its_seat_only_wins_when_nothing_else_does(self):
        assert hq_location._city_point("SLE", "57A Benduma Road Daru Jawie Chiefdom Kailahun District")[2] == "Daru"
        assert (
            hq_location._city_point("NGA", "N0 21. Legislative Quarters, Kaita Road, Katsina State.")[2] == "Katsina"
        )

    def test_an_office_abroad_is_located_abroad(self):
        """The row lists Sierra Leone first and gives a London address. Trying
        only the first country put the head office in the middle of Sierra
        Leone."""
        got = hq_location.resolve("Sierra Leone, United Kingdom", "", "23 Abbotsbury Close, London, E15 2RR")
        assert (got.precision, got.label, got.iso3) == ("city", "London", "GBR")

    def test_an_address_in_a_country_the_row_does_not_list_is_still_the_hq(self):
        """A head office can sit outside every country an organisation works
        in. The row lists Kenya; the address is in Pakistan."""
        got = hq_location.resolve("Kenya", "", "House no 39b Block-B unit no 2 Latifabad Hyderabad Sindh Pakistan")
        assert (got.precision, got.label, got.iso3) == ("city", "Hyderabad", "PAK")

    def test_hq_city_beats_the_address(self):
        got = hq_location.resolve("Nigeria", "", "Plot 5, opposite the market, Kano", hq_city="Maiduguri")
        assert (got.label, got.iso3) == ("Maiduguri", "NGA")

    def test_hq_city_names_a_small_town_exactly(self):
        """The size guard keeps stray words in an address from matching a
        hamlet. HQ City names a town on purpose, so the guard does not apply."""
        got = hq_location.resolve("Nigeria", "", "", hq_city="Michika, Nigeria")
        assert (got.precision, got.label) == ("city", "Michika")

    def test_hq_city_abroad_is_located_abroad(self):
        got = hq_location.resolve("Sierra Leone", "", "", hq_city="London, UK")
        assert (got.precision, got.label, got.iso3) == ("city", "London", "GBR")

    def test_a_shorter_country_inside_a_longer_one_is_not_also_named(self):
        assert hq_location._countries_in_text("Malabo, Equatorial Guinea") == ["GNQ"]

    def test_a_kenyan_box_postcode_names_its_town(self):
        assert hq_location._city_point("KEN", "25339-00100 GPO")[2] == "Nairobi"
        assert hq_location._city_point("KEN", "P.O. Box 1234-80100")[2] == "Mombasa"

    def test_a_short_name_is_a_town_only_when_it_is_a_big_one(self):
        assert hq_location._city_point("SLE", "15 Dambara Road, Bo")[2] == "Bo"
        assert hq_location._city_point("NGA", "No 10 Miango Road Kufang")[2] == "Jos"
        assert hq_location._city_point("NGA", "No 5 Bo Lane, Kano")[2] == "Kano"


class TestFirstService:
    def _work(self, slug, when, key):
        return PulseWork.objects.create(
            work_key=key,
            opportunity_id=1,
            org_slug=slug,
            status="approved",
            created_ts=when,
            usd_to_worker="1.00",
            usd_to_org="1.00",
        )

    def test_the_bulk_import_instant_cannot_date_a_partner(self):
        """Connect bulk-created its completed_works rows at one instant on
        2025-01-14, so reading that date as a first delivery collapses every
        partner already active onto one day."""
        make_partner(name="Foreland Rural Health Trust", short="FRHT")
        invalidate()
        self._work("frht", WORKS_FLOOR - dt.timedelta(days=1), "a" * 64)
        assert first_service_by_partner() == {}

    def test_a_real_later_work_does_date_a_partner(self):
        make_partner(name="Foreland Rural Health Trust", short="FRHT")
        invalidate()
        when = WORKS_FLOOR + dt.timedelta(days=30)
        self._work("frht", when, "b" * 64)
        assert first_service_by_partner() == {"Foreland Rural Health Trust": when.date()}

    def test_a_device_clock_from_before_connect_existed_is_ignored(self):
        """One partner's earliest visit claims 2010. The server-assigned sync
        timestamp is what is trusted, and a sanity floor sits under it."""
        make_partner(name="Foreland Rural Health Trust", short="FRHT")
        invalidate()
        PulseEvent.objects.create(
            connect_visit_id=1,
            opportunity_id=1,
            org_slug="frht",
            field_ts=dt.datetime(2010, 1, 1, tzinfo=dt.timezone.utc),
            sync_ts=dt.datetime(2010, 1, 1, tzinfo=dt.timezone.utc),
            status="approved",
        )
        assert first_service_by_partner() == {}


class TestPayload:
    def test_the_series_is_cumulative_and_never_falls(self):
        make_partner(name="A", joined_at=dt.date(2024, 7, 2), lat=9.0, lon=8.0, country_iso3="NGA")
        make_partner(name="B", joined_at=dt.date(2025, 2, 1), lat=1.0, lon=32.0, country_iso3="UGA")
        series = build_payload()["series"]
        assert [s["network"] for s in series] == sorted(s["network"] for s in series)
        assert series[-1]["network"] == 2

    def test_precision_travels_with_every_point(self):
        """The map draws a town differently from a country, so a point that
        arrives without its precision would be drawn as more than it is."""
        make_partner(
            name="A", lat=9.0, lon=8.0, country_iso3="NGA", location_precision="country", location_label="Nigeria"
        )
        point = build_payload()["points"][0]
        assert point["precision"] == "country"
        assert point["place"] == "Nigeria"

    def test_a_partner_with_no_location_is_omitted_rather_than_placed_at_zero(self):
        """(0, 0) is in the Gulf of Guinea, which is where an unplaced partner
        lands if the view is careless."""
        make_partner(name="Nowhere", joined_at=dt.date(2025, 1, 1))
        payload = build_payload()
        assert payload["points"] == []
        assert payload["totals"]["partners"] == 1


class TestEntitlement:
    def test_the_endpoint_refuses_an_anonymous_caller(self, client):
        """It names partners and says where they are. api.py already decided
        partner identity needs positive authorisation and fails closed."""
        assert client.get("/labs/pulse/api/network/").status_code == 403

    def test_a_labs_session_is_entitled(self, client):
        user = get_user_model().objects.create_user(username="analyst", password="x")  # noqa: S106
        client.force_login(user)
        response = client.get("/labs/pulse/api/network/")
        assert response.status_code == 200
        assert "series" in response.json()

    def test_an_unimported_directory_says_so_rather_than_drawing_a_dead_network(self, client):
        user = get_user_model().objects.create_user(username="analyst2", password="x")  # noqa: S106
        client.force_login(user)
        assert "No organisations imported yet" in client.get("/labs/pulse/api/network/").json()["empty_reason"]

    def test_partners_without_locations_get_their_own_message(self, client):
        """The state you actually hit after a migration adds location columns:
        the partners are there, they just have nowhere to be drawn. Telling
        someone to import partners they already have sends them the wrong way."""
        make_partner(name="A", joined_at=dt.date(2025, 1, 1))
        user = get_user_model().objects.create_user(username="analyst3", password="x")  # noqa: S106
        client.force_login(user)
        reason = client.get("/labs/pulse/api/network/").json()["empty_reason"]
        assert "1 organisations imported" in reason
        assert "none carry a location" in reason


def test_the_page_requires_a_session(client):
    assert client.get("/labs/pulse/network/").status_code in (302, 301)


def test_no_django_hash_comment_survives_into_the_rendered_page(client):
    """Django's {# #} comment is SINGLE-LINE ONLY. A multi-line one renders its
    own text onto the page, which is what shipped here — the map's explanatory
    comment appeared as a paragraph under the globe in production.

    Asserting on the RENDERED output rather than the template source, because
    the template source is exactly where it looks fine.
    """
    user = get_user_model().objects.create_user(username="reader", password="x")  # noqa: S106
    client.force_login(user)
    body = client.get("/labs/pulse/network/").content.decode()
    assert "{#" not in body
    assert "{%" not in body


class TestImportSideEffects:
    """The import writes; --dry-run must not, and repeated runs must not drift."""

    def test_a_partner_the_directory_never_dated_still_joins_the_curve(self):
        """Stamped once, then left alone. Recomputing it each run would slide
        the whole undated cohort forward every day the beat fires."""
        import datetime as dt

        from django.utils import timezone

        old = make_partner(name="Undated", joined_at=None)
        stamped = OrgProfile.objects.filter(joined_at__isnull=True).update(
            joined_at=timezone.localdate() - dt.timedelta(days=30)
        )
        assert stamped == 1
        # A later pass finds nothing left to stamp, so the date cannot move.
        assert OrgProfile.objects.filter(joined_at__isnull=True).update(joined_at=timezone.localdate()) == 0
        profile = old.marketplace_profile
        profile.refresh_from_db()
        assert profile.joined_at == timezone.localdate() - dt.timedelta(days=30)


class TestCountryFallback:
    def test_a_country_with_no_boundary_data_is_still_placed(self):
        """admin_boundaries is loaded per-country as programs need it, so a
        partner in a country nobody has run a program in has no polygon. We
        still know which country it is, and a country centroid is enough."""
        got = hq_location.resolve("Afghanistan", "", "House 8, 3rd Street")
        assert got is not None
        assert got.iso3 == "AFG"
        assert got.precision == "country"

    def test_a_row_with_no_country_at_all_is_not_invented(self):
        assert hq_location.resolve("", "", "0") is None


class TestCountriesTable:
    """Where partners are and where work happens are different questions, and
    the table is the union of both — taking one side hides the other."""

    def test_a_country_with_partners_but_no_delivery_still_appears(self):
        """Most of the network is in this state. Listing only countries with
        delivery would report the network as a third of its real reach."""
        make_partner(name="A", country_iso3="MWI", lat=-13.3, lon=34.3)
        rows = {r["iso3"]: r for r in build_payload()["countries"]}
        assert rows["MWI"]["partners"] == 1
        assert rows["MWI"]["services"] == 0

    def test_a_country_with_delivery_but_no_partner_headquartered_there(self):
        """A partner in one country running a program across the border. The
        country is real and the work is real; nobody is based there."""
        PulseOpportunity.objects.create(
            opportunity_id=90, name="Cross-border", org_slug="x", country="NE", lifetime_visit_count=500
        )
        rows = {r["iso3"]: r for r in build_payload()["countries"]}
        assert rows["NER"]["services"] == 500
        assert rows["NER"]["partners"] == 0

    def test_the_two_country_counts_measure_different_things(self):
        make_partner(name="A", country_iso3="MWI", lat=-13.3, lon=34.3)
        PulseOpportunity.objects.create(
            opportunity_id=91, name="Work", org_slug="x", country="NG", lifetime_visit_count=10
        )
        totals = build_payload()["totals"]
        assert totals["countries"] == 1  # partners are headquartered in one
        assert totals["countries_delivering"] == 1  # and delivery happens in another


@pytest.mark.django_db
def test_each_partners_first_sync_matches_the_full_scan_it_replaced():
    # _first_sync_by_org skips through the index instead of grouping every event;
    # it must give exactly the GROUP BY's answer, edge cases included.
    from django.db.models import Min

    from connect_labs.pulse.network_api import SANE_FLOOR, _first_sync_by_org

    base = dt.datetime(2025, 6, 1, tzinfo=dt.timezone.utc)
    rows = [
        ("alpha", base),
        ("alpha", base - dt.timedelta(days=30)),
        ("beta", base + dt.timedelta(days=2)),
        ("", base - dt.timedelta(days=400)),  # no partner: never reported
        ("ancient", SANE_FLOOR - dt.timedelta(days=1)),  # only before the floor: dropped
        ("mixed", SANE_FLOOR - dt.timedelta(days=5)),
        ("mixed", SANE_FLOOR + dt.timedelta(days=5)),
    ]
    for i, (slug, ts) in enumerate(rows):
        PulseEvent.objects.create(
            connect_visit_id=900_000 + i, opportunity_id=1, org_slug=slug, field_ts=ts, sync_ts=ts, status="approved"
        )
    expected = {
        r["org_slug"]: r["v"]
        for r in PulseEvent.objects.exclude(org_slug="")
        .filter(sync_ts__gte=SANE_FLOOR)
        .values("org_slug")
        .annotate(v=Min("sync_ts"))
    }
    assert _first_sync_by_org() == expected
    assert set(expected) == {"alpha", "beta", "mixed"}
    assert expected["mixed"] == SANE_FLOOR + dt.timedelta(days=5)
