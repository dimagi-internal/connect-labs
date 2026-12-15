"""Tests for the admin-boundary resolver, ISO helpers, and boundary endpoints.

Overture is mocked (no S3); the labs source runs against the real PostGIS test
DB so the spatial narrowing path is actually exercised.
"""

from __future__ import annotations

import json

import pytest

from connect_labs.microplans.core import admin_boundaries as ab
from connect_labs.microplans.core import iso
from connect_labs.microplans.core.admin_boundaries import (
    LABS_PROVIDER_PREFERENCE,
    AdminArea,
    BoundaryResolver,
    BoundarySource,
    LabsAdminBoundarySource,
    OvertureBoundarySource,
    _dedupe_by_provider_preference,
    _provider_rank,
    provider_twins,
    resolve_population,
    resolve_population_by_name,
)


class TestResolvePopulation:
    """Population fallback used by the compare table + boundary picker so a ward
    that lacks the scalar population_1 still shows a number when its populations
    bag carries a total (and an honest blank when nothing does)."""

    def test_scalar_population_wins_when_present(self):
        # population_1 present → used as-is, bag ignored even if it has totals.
        assert resolve_population(22926.0, {"worldpop_total": 28542.9}) == 22926.0

    def test_falls_back_to_total_from_bag_when_scalar_absent(self):
        assert resolve_population(None, {"worldpop_total": 28542.9, "meta_total": 29287.3}) == 28542.9

    def test_total_key_preference_order(self):
        # worldpop_total → meta_total → grid3_v3_total.
        assert resolve_population(None, {"meta_total": 29287.3, "grid3_v3_total": 26068.1}) == 29287.3
        assert resolve_population(None, {"grid3_v3_total": 26068.1}) == 26068.1

    def test_under_five_keys_never_promoted_to_total(self):
        # Only GENUINE u5 sources in the bag → no total → honest None (never mislabel
        # u5). (geopode_u5 is NOT here — it's the mislabelled GeoPoDe total, handled
        # by its own test below.)
        assert resolve_population(None, {"worldpop_u5": 5459.4, "meta_u5": 5729.6}) is None

    def test_geopode_total_used_as_total_fallback(self):
        # The relabelled GeoPoDe scalar (population_1 — a whole-area TOTAL) is a valid
        # total fallback when no scalar population is present.
        assert resolve_population(None, {"geopode_total": 10603.0}) == 10603.0

    def test_legacy_geopode_u5_key_still_surfaces_as_total(self):
        # Transition: bags written before the loader re-run carry the GeoPoDe total
        # under the legacy "geopode_u5" key. It must still surface (it's a total), not
        # render an honest blank.
        assert resolve_population(None, {"geopode_u5": 10603.0}) == 10603.0
        # Real totals still take precedence in the documented order.
        assert resolve_population(None, {"worldpop_total": 28542.9, "geopode_u5": 10603.0}) == 28542.9

    def test_none_everywhere_is_none(self):
        assert resolve_population(None, None) is None
        assert resolve_population(None, {}) is None

    def test_zero_scalar_is_respected_not_treated_as_missing(self):
        assert resolve_population(0, {"worldpop_total": 100.0}) == 0


class TestIso:
    def test_roundtrip(self):
        assert iso.to_alpha2("NGA") == "NG"
        assert iso.to_alpha3("NG") == "NGA"
        assert iso.to_alpha2("KE") == "KE"  # already alpha-2
        assert iso.to_alpha3("KEN") == "KEN"
        assert iso.country_name("NGA") == "Nigeria"

    def test_unknown_is_none(self):
        assert iso.to_alpha2("ZZ") is None
        assert iso.to_alpha3("ZZZ") is None
        assert iso.country_name("nope") is None

    def test_all_countries_sorted_by_name(self):
        countries = iso.all_countries()
        names = [c["name"] for c in countries]
        assert names == sorted(names)
        assert {"alpha2", "alpha3", "name"} <= set(countries[0])
        assert any(c["alpha3"] == "NGA" for c in countries)


class _FakeSource(BoundarySource):
    def __init__(self, name, covered_levels):
        self.name = name
        self._covered = set(covered_levels)
        self.calls = []

    def covers(self, country3, level):
        return level in self._covered

    def list_areas(self, country3, level, *, name_contains=None, parent=None, parent_geom=None, limit=500):
        self.calls.append({"parent": parent, "parent_geom": parent_geom, "q": name_contains})
        return [AdminArea(name=f"{self.name}-{level}", level=level, source=self.name, country=country3)]

    def get_geometry(self, area):
        return {"type": "Point", "coordinates": [0, 0]}


class TestResolverSelection:
    def test_prefers_first_covering_source(self):
        labs = _FakeSource("labs", [1, 2])  # no level 3
        ovr = _FakeSource("overture", [1, 2, 3])
        r = BoundaryResolver(sources=[labs, ovr])
        # labs covers 1 & 2 -> labs; level 3 falls back to overture
        assert r.source_for("NGA", 2).name == "labs"
        assert r.source_for("NGA", 3).name == "overture"

    def test_cold_start_bbox_defaults_to_labs_not_overture(self):
        # No iso yet (cold viewport): default to labs (intersects by geometry, no iso
        # needed) so boundaries load + the country auto-detects. Overture needs an iso
        # up front and would return nothing, stranding the detect (chicken-and-egg).
        labs = _FakeSource("labs", [1, 2, 3])
        ovr = _FakeSource("overture", [1, 2, 3])
        r = BoundaryResolver(sources=[labs, ovr])
        assert r.bbox_source_name(None, None) == "labs"
        # When labs isn't configured, fall back to overture (no regression).
        assert BoundaryResolver(sources=[ovr]).bbox_source_name(None, None) == "overture"

    def test_bbox_at_one_level_uses_a_source_that_has_that_level(self):
        # Niger, observed live 2026-11-07: Enriched Boundaries holds only Level 1,
        # Overture holds 1-3. The levels endpoint offers Level 2 (any source has
        # it), so a Level 2 viewport must not ask labs and draw nothing, even when
        # the page asks for labs because that is what Level 1 used.
        labs = _FakeSource("labs", [1])
        ovr = _FakeSource("overture", [1, 2, 3])
        r = BoundaryResolver(sources=[labs, ovr])
        assert r.bbox_source_name(None, "NER", levels=[2]) == "overture"
        assert r.bbox_source_name("labs", "NER", levels=[2]) == "overture"
        # A picked source that has the level still wins.
        assert r.bbox_source_name("labs", "NER", levels=[1]) == "labs"
        assert r.bbox_source_name("overture", "NER", levels=[1]) == "overture"
        # No level (every level, smallest wins): unchanged.
        assert r.bbox_source_name("labs", "NER") == "labs"

    def test_country_override_order(self):
        labs = _FakeSource("labs", [1, 2, 3])
        ovr = _FakeSource("overture", [1, 2, 3])
        # Force overture for NGA even though labs covers it.
        r = BoundaryResolver(sources=[labs, ovr], country_order={"NGA": ("overture", "labs")})
        assert r.source_for("NGA", 2).name == "overture"
        assert r.source_for("KEN", 2).name == "labs"  # default order elsewhere

    def test_describe_reports_default_and_available_per_level(self):
        labs = _FakeSource("labs", [1, 2])
        ovr = _FakeSource("overture", [1, 2, 3])
        r = BoundaryResolver(sources=[labs, ovr])
        d = r.describe("NG")  # accepts alpha-2 too
        assert d["country"] == "NGA"
        assert d["levels"][2]["default_source"] == "labs"
        assert d["levels"][2]["available_sources"] == ["labs", "overture"]
        assert d["levels"][3]["default_source"] == "overture"
        assert d["levels"][3]["available_sources"] == ["overture"]  # labs has no level 3

    def test_sources_for_lists_only_covering(self):
        labs = _FakeSource("labs", [1])
        ovr = _FakeSource("overture", [1, 2, 3])
        r = BoundaryResolver(sources=[labs, ovr])
        assert r.sources_for("NGA", 1) == ["labs", "overture"]
        assert r.sources_for("NGA", 2) == ["overture"]

    def test_user_can_pick_a_source(self):
        labs = _FakeSource("labs", [1, 2])
        ovr = _FakeSource("overture", [1, 2])
        r = BoundaryResolver(sources=[labs, ovr])
        # default is labs (preference order), but the user can force overture
        assert r.source_for("NGA", 2).name == "labs"
        assert r.source_for("NGA", 2, prefer="overture").name == "overture"
        # an un-covering pick falls back to the default
        labs_only = BoundaryResolver(sources=[_FakeSource("labs", [1]), _FakeSource("overture", [1, 2])])
        assert labs_only.source_for("NGA", 2, prefer="labs").name == "overture"

    def test_same_source_narrows_without_spatial_roundtrip(self):
        ovr = _FakeSource("overture", [1, 2])
        r = BoundaryResolver(sources=[ovr])
        parent = AdminArea(name="Borno", level=1, source="overture", country="NGA", region="NG-BO")
        r.list_areas("NGA", 2, parent=parent)
        # parent is passed through; no geometry fetch for same-source narrowing
        assert ovr.calls[-1]["parent"] is parent
        assert ovr.calls[-1]["parent_geom"] is None

    def test_cross_source_narrowing_passes_parent_geom(self):
        labs = _FakeSource("labs", [2])
        ovr = _FakeSource("overture", [1])
        r = BoundaryResolver(sources=[labs, ovr])
        parent = AdminArea(name="Borno", level=1, source="overture", country="NGA")
        r.list_areas("NGA", 2, parent=parent)  # child=labs, parent=overture -> spatial
        assert labs.calls[-1]["parent_geom"] is not None


class TestOvertureSource:
    def test_level_to_subtype_and_iso(self, monkeypatch):
        captured = {}

        def fake_list(a2, subtype=None, region=None, name_contains=None, limit=500):
            captured.update(a2=a2, subtype=subtype, region=region)
            return [{"name": "Jere", "subtype": "county", "region": "NG-BO", "area_km2": 12.3}]

        monkeypatch.setattr(ab.boundaries, "list_admin_areas", fake_list)
        src = OvertureBoundarySource()
        areas = src.list_areas("NGA", ab.LEVEL_COUNTY)
        assert captured == {"a2": "NG", "subtype": "county", "region": None}
        assert len(areas) == 1
        a = areas[0]
        assert a.name == "Jere" and a.level == ab.LEVEL_COUNTY and a.source == "overture"
        assert a.ref["alpha2"] == "NG" and a.ref["subtype"] == "county"

    def test_get_geometry_passes_keys(self, monkeypatch):
        seen = {}

        def fake_geom(a2, name, subtype, region=None):
            seen.update(a2=a2, name=name, subtype=subtype, region=region)
            return {"type": "Polygon", "coordinates": []}

        monkeypatch.setattr(ab.boundaries, "get_admin_area_geojson", fake_geom)
        src = OvertureBoundarySource()
        area = AdminArea(
            name="Jere",
            level=2,
            source="overture",
            country="NGA",
            ref={"alpha2": "NG", "subtype": "county", "region": "NG-BO"},
        )
        assert src.get_geometry(area)["type"] == "Polygon"
        assert seen == {"a2": "NG", "name": "Jere", "subtype": "county", "region": "NG-BO"}


# ---- labs source: real PostGIS ----

_SQUARE = "POLYGON((13.0 11.0, 13.2 11.0, 13.2 11.2, 13.0 11.2, 13.0 11.0))"
_INSIDE = "POLYGON((13.05 11.05, 13.06 11.05, 13.06 11.06, 13.05 11.06, 13.05 11.05))"
_OUTSIDE = "POLYGON((20.0 20.0, 20.1 20.0, 20.1 20.1, 20.0 20.1, 20.0 20.0))"


def _make_boundary(name, level, wkt, bid, *, parent_boundary_id="", population=None, source="grid3", extra=None):
    from django.contrib.gis.geos import GEOSGeometry, MultiPolygon

    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    geom = GEOSGeometry(wkt, srid=4326)
    return AdminBoundary.objects.create(
        iso_code="NGA",
        admin_level=level,
        name=name,
        boundary_id=bid,
        geometry=MultiPolygon(geom, srid=4326),
        source=source,
        parent_boundary_id=parent_boundary_id,
        population=population,
        extra=extra or {},
    )


@pytest.mark.django_db
class TestLabsSource:
    def test_covers_and_list_and_geometry(self):
        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        src = LabsAdminBoundarySource()
        assert src.covers("NGA", 1) is True
        assert src.covers("NG", 1) is True  # alpha-2 normalised
        assert src.covers("NGA", 3) is False
        areas = src.list_areas("NGA", 1)
        assert [a.name for a in areas] == ["Borno"]
        assert areas[0].ref["boundary_id"] == "ng-bo"
        geom = src.get_geometry(areas[0])
        assert geom["type"] in ("Polygon", "MultiPolygon")

    def test_name_contains_filter(self):
        _make_boundary("Maiduguri", 2, _INSIDE, "ng-bo-mai")
        _make_boundary("Jere", 2, _OUTSIDE, "ng-bo-jere")
        src = LabsAdminBoundarySource()
        areas = src.list_areas("NGA", 2, name_contains="jere")
        assert [a.name for a in areas] == ["Jere"]

    def test_spatial_narrowing_by_parent_geom(self):
        from django.contrib.gis.geos import GEOSGeometry

        _make_boundary("Inside-LGA", 2, _INSIDE, "in")
        _make_boundary("Outside-LGA", 2, _OUTSIDE, "out")
        src = LabsAdminBoundarySource()
        parent = GEOSGeometry(_SQUARE, srid=4326)
        areas = src.list_areas("NGA", 2, parent_geom=parent)
        assert [a.name for a in areas] == ["Inside-LGA"]

    def test_parent_boundary_id_narrowing_and_population(self):
        # Two LGAs; only one is a child of the chosen state by parent_boundary_id.
        _make_boundary("Borno", 1, _SQUARE, "ng-bo", population=5_000_000)
        _make_boundary("Jere", 2, _INSIDE, "ng-bo-jere", parent_boundary_id="ng-bo", population=120_000)
        _make_boundary("Other", 2, _OUTSIDE, "ng-ot-other", parent_boundary_id="ng-ot")
        src = LabsAdminBoundarySource()
        parent = AdminArea(name="Borno", level=1, source="labs", country="NGA", ref={"boundary_id": "ng-bo"})
        areas = src.list_areas("NGA", 2, parent=parent)
        assert [a.name for a in areas] == ["Jere"]  # exact, indexed — no spatial work
        assert areas[0].population == 120_000


@pytest.mark.django_db
class TestResolvePopulationByName:
    """Population lookup for a ward known only by name (e.g. parsed from an
    uploaded GeoJSON boundary file) — must never guess across a same-named
    ward in a different LGA."""

    def test_matches_on_state_lga_ward_triple(self):
        _make_boundary(
            "Sabon Gari",
            3,
            _SQUARE,
            "ng-a",
            extra={"parent_names": {"state": "Kano", "lga": "Rano"}, "populations": {"worldpop_total": 5000.0}},
        )
        assert resolve_population_by_name("Kano", "Rano", "Sabon Gari") == {"worldpop_total": 5000.0}

    def test_same_ward_name_different_lga_resolves_independently(self):
        _make_boundary(
            "Sabon Gari",
            3,
            _SQUARE,
            "ng-a",
            extra={"parent_names": {"state": "Kano", "lga": "Rano"}, "populations": {"worldpop_total": 5000.0}},
        )
        _make_boundary(
            "Sabon Gari",
            3,
            _INSIDE,
            "ng-b",
            extra={"parent_names": {"state": "Kano", "lga": "Fagge"}, "populations": {"worldpop_total": 9000.0}},
        )
        assert resolve_population_by_name("Kano", "Rano", "Sabon Gari") == {"worldpop_total": 5000.0}
        assert resolve_population_by_name("Kano", "Fagge", "Sabon Gari") == {"worldpop_total": 9000.0}

    def test_ambiguous_lga_mismatch_returns_none_not_a_guess(self):
        # Same state+ward, two different LGAs, and the caller's LGA doesn't
        # match either one — must refuse rather than pick either candidate.
        _make_boundary(
            "Sabon Gari",
            3,
            _SQUARE,
            "ng-a",
            extra={"parent_names": {"state": "Kano", "lga": "Rano"}, "populations": {"worldpop_total": 5000.0}},
        )
        _make_boundary(
            "Sabon Gari",
            3,
            _INSIDE,
            "ng-b",
            extra={"parent_names": {"state": "Kano", "lga": "Fagge"}, "populations": {"worldpop_total": 9000.0}},
        )
        assert resolve_population_by_name("Kano", "Nonexistent LGA", "Sabon Gari") is None

    def test_lga_spelling_drift_falls_back_to_state_ward_when_unique(self):
        _make_boundary(
            "Jama'a",
            3,
            _SQUARE,
            "ng-a",
            extra={"parent_names": {"state": "Kaduna", "lga": "Jama'a"}, "populations": {"worldpop_total": 4000.0}},
        )
        # Caller's LGA name differs in punctuation from the stored one, but the
        # (state, ward) pair is unique — should still resolve.
        assert resolve_population_by_name("Kaduna", "Jamaa LGA", "Jama a") == {"worldpop_total": 4000.0}

    def test_no_match_returns_none(self):
        assert resolve_population_by_name("Kano", "Rano", "Nonexistent Ward") is None

    def test_ward_only_unique_nationally_resolves_with_no_state_or_lga(self):
        # Uploaded file with no admin-parent properties at all (state/lga blank)
        # — a nationally-unique ward name should still resolve.
        _make_boundary(
            "Unguwar Arewa",
            3,
            _SQUARE,
            "ng-a",
            extra={"parent_names": {"state": "Kano", "lga": "Rano"}, "populations": {"worldpop_total": 3000.0}},
        )
        assert resolve_population_by_name("", "", "Unguwar Arewa") == {"worldpop_total": 3000.0}

    def test_ward_only_fallback_refuses_when_name_repeats_nationally(self):
        # Same ward name in two different states, no state/lga given — must not
        # guess even though each individual candidate is otherwise well-formed.
        _make_boundary(
            "Sabon Gari",
            3,
            _SQUARE,
            "ng-a",
            extra={"parent_names": {"state": "Kano", "lga": "Rano"}, "populations": {"worldpop_total": 5000.0}},
        )
        _make_boundary(
            "Sabon Gari",
            3,
            _INSIDE,
            "ng-b",
            extra={"parent_names": {"state": "Kaduna", "lga": "Zaria"}, "populations": {"worldpop_total": 7000.0}},
        )
        assert resolve_population_by_name("", "", "Sabon Gari") is None

    def test_same_ward_loaded_from_both_providers_still_resolves(self):
        # The common case: NGA wards are loaded from BOTH geopode and grid3 as
        # separate overlapping AdminBoundary rows for the same real ward. Every
        # tier's "exactly one candidate" check must collapse these first, or a
        # ward present in both providers (the norm, not an edge case) would
        # never resolve at all — this was a real bug (deployed 2026-07-20,
        # reported as 0/10 uploaded wards matching despite correct names).
        _make_boundary(
            "Dandi",
            3,
            _SQUARE,
            "ng-geopode",
            source="geopode",
            extra={"parent_names": {"state": "Jigawa", "lga": "Kazaure"}, "populations": {"worldpop_total": 19370.0}},
        )
        _make_boundary(
            "Dandi",
            3,
            _INSIDE,
            "ng-grid3",
            source="grid3",
            extra={"parent_names": {"state": "Jigawa", "lga": "Kazaure"}, "populations": {"worldpop_total": 19370.0}},
        )
        assert resolve_population_by_name("Jigawa", "Kazaure", "Dandi") == {"worldpop_total": 19370.0}
        # Also resolves via the ward-only fallback (no state/lga given).
        assert resolve_population_by_name("", "", "Dandi") == {"worldpop_total": 19370.0}

    def test_geopode_scalar_merged_into_bag(self):
        _make_boundary(
            "Sabon Gari",
            3,
            _SQUARE,
            "ng-a",
            source="geopode",
            population=12345.0,
            extra={"parent_names": {"state": "Kano", "lga": "Rano"}},
        )
        assert resolve_population_by_name("Kano", "Rano", "Sabon Gari") == {"geopode_total": 12345.0}


@pytest.mark.django_db
class TestAdjacentBoundariesPopulationFallback:
    """The compare-surrounding control finder (adjacent_boundaries) must surface a
    population for a neighbour that has no scalar population_1 but does carry a
    total in its populations bag — and an honest None when nothing does."""

    def test_neighbour_population_falls_back_to_bag_total(self):
        from connect_labs.microplans.core.admin_boundaries import adjacent_boundaries

        # Reference + three same-level neighbours that touch it:
        #  - has scalar population_1
        #  - no scalar, but a worldpop_total in the bag (the bug case)
        #  - no scalar and only u5 in the bag (cannot invent a total)
        _make_boundary("Zankan", 3, _SQUARE, "ng-ref", population=22926.0)
        _make_boundary("WithScalar", 3, _INSIDE, "ng-a", population=15000.0)
        _make_boundary("BagTotalOnly", 3, _INSIDE, "ng-b", extra={"populations": {"worldpop_total": 28542.9}})
        _make_boundary("U5Only", 3, _INSIDE, "ng-c", extra={"populations": {"worldpop_u5": 5459.4}})

        adj = adjacent_boundaries("ng-ref")
        assert adj["supported"] is True
        by_name = {c["name"]: c["population"] for c in adj["candidates"]}
        assert by_name["WithScalar"] == 15000  # scalar wins
        assert by_name["BagTotalOnly"] == 28542  # was "—" before the fix, now the bag total
        assert by_name["U5Only"] is None  # honest blank — never promote u5 to total


class TestProviderPreferenceDedupe:
    """Pure dedupe helper used to collapse same-ward geopode/grid3 duplicates in the
    merged (Enriched) view, keeping the most-preferred provider (geopode first)."""

    def test_provider_rank_orders_geopode_first_unlisted_last(self):
        assert _provider_rank("geopode") < _provider_rank("grid3")
        assert _provider_rank("grid3") < _provider_rank("geoboundaries")
        # Unlisted / None sort last (kept only as fallback).
        assert _provider_rank("somethingelse") == len(LABS_PROVIDER_PREFERENCE)
        assert _provider_rank(None) == len(LABS_PROVIDER_PREFERENCE)

    def _rows(self):
        # (name, source) tuples standing in for boundary rows.
        return [
            ("Sopp", "grid3"),
            ("Sopp", "geopode"),  # twin of the above — geopode must win
            ("Zankan", "geopode"),
            ("Zankan", "grid3"),
            ("Grid3Only", "grid3"),  # single provider — must be kept as-is
        ]

    def test_geopode_wins_over_grid3_for_same_name(self):
        out = _dedupe_by_provider_preference(self._rows(), name_of=lambda r: r[0], source_of=lambda r: r[1])
        by_name = {name: src for name, src in out}
        assert by_name["Sopp"] == "geopode"
        assert by_name["Zankan"] == "geopode"

    def test_single_provider_ward_is_kept(self):
        out = _dedupe_by_provider_preference(self._rows(), name_of=lambda r: r[0], source_of=lambda r: r[1])
        assert ("Grid3Only", "grid3") in out

    def test_one_row_per_name_and_deterministic_order(self):
        out = _dedupe_by_provider_preference(self._rows(), name_of=lambda r: r[0], source_of=lambda r: r[1])
        names = [name for name, _ in out]
        assert names == ["Sopp", "Zankan", "Grid3Only"]  # first-seen order preserved

    def test_name_match_is_case_and_whitespace_insensitive(self):
        rows = [("  sopp ", "grid3"), ("Sopp", "geopode")]
        out = _dedupe_by_provider_preference(rows, name_of=lambda r: r[0], source_of=lambda r: r[1])
        assert len(out) == 1 and out[0][1] == "geopode"


@pytest.mark.django_db
class TestAdjacentBoundariesProviderPreference:
    """adjacent_boundaries runs over the merged Enriched table, where NGA wards exist
    as geopode + grid3 duplicates. It must return the geopode (populated) row for a
    ward, exactly once — and still return a ward that exists only in grid3."""

    def test_geopode_twin_wins_over_grid3_blank(self):
        from connect_labs.microplans.core.admin_boundaries import adjacent_boundaries

        # Reference ward (geopode). Two same-name neighbour rows that BOTH touch it:
        # a geopode row with population, a grid3 twin with population None — the bug.
        _make_boundary("Zankan", 3, _SQUARE, "ng-ref", source="geopode", population=22926.0)
        _make_boundary("Sopp", 3, _INSIDE, "ng-sopp-geopode", source="geopode", population=10603.0)
        _make_boundary("Sopp", 3, _INSIDE, "ng-sopp-grid3", source="grid3", population=None)

        adj = adjacent_boundaries("ng-ref")
        assert adj["supported"] is True
        sopp = [c for c in adj["candidates"] if c["name"] == "Sopp"]
        assert len(sopp) == 1  # collapsed to one row, not two
        assert sopp[0]["population"] == 10603  # the geopode (populated) twin, not the grid3 blank
        assert sopp[0]["boundary_id"] == "ng-sopp-geopode"

    def test_grid3_only_ward_is_still_returned(self):
        from connect_labs.microplans.core.admin_boundaries import adjacent_boundaries

        _make_boundary("Zankan", 3, _SQUARE, "ng-ref", source="geopode", population=22926.0)
        # Present in BOTH providers → geopode kept.
        _make_boundary("Sopp", 3, _INSIDE, "ng-sopp-geopode", source="geopode", population=10603.0)
        _make_boundary("Sopp", 3, _INSIDE, "ng-sopp-grid3", source="grid3", population=None)
        # Present ONLY in grid3 → fallback must keep it (no geopode twin to prefer).
        _make_boundary("Lonely", 3, _INSIDE, "ng-lonely-grid3", source="grid3", population=4200.0)

        adj = adjacent_boundaries("ng-ref")
        by_name = {c["name"]: c for c in adj["candidates"]}
        assert "Lonely" in by_name
        assert by_name["Lonely"]["population"] == 4200
        assert by_name["Lonely"]["boundary_id"] == "ng-lonely-grid3"

    def test_limit_applies_after_dedupe(self):
        from connect_labs.microplans.core.admin_boundaries import adjacent_boundaries

        _make_boundary("Zankan", 3, _SQUARE, "ng-ref", source="geopode", population=22926.0)
        # Three distinct wards, each a geopode+grid3 duplicate pair (6 rows). After
        # dedupe there are 3 candidates; limit=2 must yield 2 DISTINCT wards, not a
        # ward and its own twin.
        for nm in ("Aaa", "Bbb", "Ccc"):
            _make_boundary(nm, 3, _INSIDE, f"ng-{nm}-geopode", source="geopode", population=1000.0)
            _make_boundary(nm, 3, _INSIDE, f"ng-{nm}-grid3", source="grid3", population=None)

        adj = adjacent_boundaries("ng-ref", limit=2)
        names = [c["name"] for c in adj["candidates"]]
        assert len(names) == 2
        assert len(set(names)) == 2  # two distinct wards, no twin leakage
        assert all(c["population"] == 1000 for c in adj["candidates"])  # geopode rows


@pytest.mark.django_db
class TestLabsListAreasProviderPreference:
    """The merged Enriched picker (LabsAdminBoundarySource with no db_source) must
    surface the geopode row for a ward, not a blank grid3 twin — while a source-scoped
    instance (db_source set) keeps its single-provider rows untouched."""

    def test_merged_picker_prefers_geopode_twin(self):
        _make_boundary("Sopp", 3, _SQUARE, "ng-sopp-geopode", source="geopode", population=10603.0)
        _make_boundary("Sopp", 3, _SQUARE, "ng-sopp-grid3", source="grid3", population=None)
        areas = LabsAdminBoundarySource().list_areas("NGA", 3)
        sopp = [a for a in areas if a.name == "Sopp"]
        assert len(sopp) == 1
        assert sopp[0].population == 10603
        assert sopp[0].ref["boundary_id"] == "ng-sopp-geopode"

    def test_grid3_only_ward_kept_in_merged_picker(self):
        _make_boundary("Sopp", 3, _SQUARE, "ng-sopp-geopode", source="geopode", population=10603.0)
        _make_boundary("Sopp", 3, _SQUARE, "ng-sopp-grid3", source="grid3", population=None)
        _make_boundary("Lonely", 3, _INSIDE, "ng-lonely-grid3", source="grid3", population=4200.0)
        areas = LabsAdminBoundarySource().list_areas("NGA", 3)
        by_name = {a.name: a for a in areas}
        assert set(by_name) == {"Sopp", "Lonely"}
        assert by_name["Lonely"].ref["boundary_id"] == "ng-lonely-grid3"

    def test_source_scoped_picker_is_unchanged(self):
        # A scoped grid3 picker should still return its grid3 row (no cross-source
        # dedupe — there are no twins within a single provider).
        _make_boundary("Sopp", 3, _SQUARE, "ng-sopp-geopode", source="geopode", population=10603.0)
        _make_boundary("Sopp", 3, _SQUARE, "ng-sopp-grid3", source="grid3", population=None)
        areas = LabsAdminBoundarySource(db_source="grid3", name="grid3").list_areas("NGA", 3)
        assert [a.ref["boundary_id"] for a in areas] == ["ng-sopp-grid3"]

    def test_limit_applies_after_dedupe_in_picker(self):
        for nm in ("Aaa", "Bbb", "Ccc"):
            _make_boundary(nm, 3, _SQUARE, f"ng-{nm}-geopode", source="geopode", population=1000.0)
            _make_boundary(nm, 3, _SQUARE, f"ng-{nm}-grid3", source="grid3", population=None)
        areas = LabsAdminBoundarySource().list_areas("NGA", 3, limit=2)
        names = [a.name for a in areas]
        assert len(names) == 2 and len(set(names)) == 2


@pytest.mark.django_db
class TestResolverIntegration:
    def test_labs_preferred_when_present_else_overture(self, monkeypatch):
        _make_boundary("Borno", 1, _SQUARE, "ng-bo")  # labs has level 1 only

        def fake_list(a2, subtype=None, region=None, name_contains=None, limit=500):
            return [{"name": "OvertureWard", "subtype": "locality", "region": "NG-BO", "area_km2": 1.0}]

        monkeypatch.setattr(ab.boundaries, "list_admin_areas", fake_list)
        r = BoundaryResolver()
        assert r.source_for("NGA", 1).name == "labs"
        assert r.source_for("NGA", 3).name == "overture"  # labs has no level 3
        assert r.list_areas("NGA", 1)[0].source == "labs"
        assert r.list_areas("NGA", 3)[0].name == "OvertureWard"


@pytest.mark.django_db
class TestBoundaryEndpoints:
    def _login(self, client, django_user_model):
        import time

        user = django_user_model.objects.create(username="b", email="b@example.com")
        client.force_login(user)
        s = client.session
        s["labs_oauth"] = {"access_token": "t", "expires_at": time.time() + 3600}
        s.save()

    def test_countries_flags_bespoke(self, client, django_user_model):
        from django.urls import reverse

        # Two levels of the same country: bespoke must report NGA exactly once
        # (regression — Meta.ordering used to defeat .distinct(), echoing every row).
        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        _make_boundary("Jere", 2, _INSIDE, "ng-bo-jere", parent_boundary_id="ng-bo")
        self._login(client, django_user_model)
        resp = client.get(reverse("microplans:countries"))
        data = resp.json()
        assert data["status"] == "ok"
        assert data["bespoke"] == ["NGA"]  # de-duplicated
        assert any(c["alpha3"] == "NGA" for c in data["countries"])

    def test_areas_endpoint_uses_labs(self, client, django_user_model):
        from django.urls import reverse

        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        self._login(client, django_user_model)
        resp = client.post(
            reverse("microplans:admin_areas", args=[1]),
            data=json.dumps({"country": "NGA", "level": 1}),
            content_type="application/json",
        )
        data = resp.json()
        assert data["status"] == "ok" and data["source"] == "labs"
        assert [a["name"] for a in data["areas"]] == ["Borno"]

    def test_geometry_endpoint(self, client, django_user_model):
        from django.urls import reverse

        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        self._login(client, django_user_model)
        area = {"name": "Borno", "level": 1, "source": "labs", "country": "NGA", "ref": {"boundary_id": "ng-bo"}}
        resp = client.post(
            reverse("microplans:admin_area_geometry", args=[1]),
            data=json.dumps({"area": area}),
            content_type="application/json",
        )
        data = resp.json()
        assert data["status"] == "ok"
        assert data["geometry"]["type"] in ("Polygon", "MultiPolygon")

    def test_population_by_name_endpoint(self, client, django_user_model):
        from django.urls import reverse

        _make_boundary(
            "Sabon Gari",
            3,
            _SQUARE,
            "ng-a",
            extra={"parent_names": {"state": "Kano", "lga": "Rano"}, "populations": {"worldpop_total": 5000.0}},
        )
        self._login(client, django_user_model)
        resp = client.post(
            reverse("microplans:population_by_name", args=[1]),
            data=json.dumps(
                {
                    "wards": [
                        {"state": "Kano", "lga": "Rano", "ward": "Sabon Gari"},
                        {"state": "Kano", "lga": "Rano", "ward": "Nonexistent Ward"},
                    ]
                }
            ),
            content_type="application/json",
        )
        data = resp.json()
        assert data["status"] == "ok"
        # Order-aligned with the request; the unmatched ward is null, not omitted.
        assert data["populations"] == [{"worldpop_total": 5000.0}, None]


# ---- viewport (bbox) listing: the Boundaries map layer ----


def _bbox(minx, miny, maxx, maxy):
    from django.contrib.gis.geos import Polygon

    p = Polygon.from_bbox((minx, miny, maxx, maxy))
    p.srid = 4326
    return p


_AROUND_SQUARE = (12.9, 10.9, 13.3, 11.3)  # contains _SQUARE and _INSIDE, excludes _OUTSIDE


@pytest.mark.django_db
class TestLabsViewport:
    def test_lists_only_boundaries_intersecting_bbox(self):
        from connect_labs.microplans.core.admin_boundaries import BoundaryFeature

        _make_boundary("Borno", 1, _SQUARE, "ng-bo", population=5_000_000)
        _make_boundary("Far", 1, _OUTSIDE, "far")
        feats = LabsAdminBoundarySource().list_in_bbox(_bbox(*_AROUND_SQUARE))
        assert [f.name for f in feats] == ["Borno"]
        f = feats[0]
        assert isinstance(f, BoundaryFeature)
        assert f.source == "labs" and f.boundary_id == "ng-bo" and f.level == 1
        assert f.geometry["type"] in ("Polygon", "MultiPolygon")
        assert f.area_km2 and f.area_km2 > 0
        assert f.population == 5_000_000

    def test_merged_view_draws_each_ward_once(self):
        """A ward loaded from two providers is drawn once, from the preferred one;
        a same-named ward in another LGA is a different ward and stays."""
        kano = {"parent_names": {"state": "Kano", "lga": "Bichi"}}
        other = {"parent_names": {"state": "Kano", "lga": "Gwale"}}
        _make_boundary("Badume", 3, _INSIDE, "grid3-1", source="grid3", extra=kano)
        _make_boundary("Badume", 3, _INSIDE, "geopode-1", source="geopode", extra=kano)
        _make_boundary("Badume", 3, _INSIDE, "grid3-2", source="grid3", extra=other)
        feats = LabsAdminBoundarySource().list_in_bbox(_bbox(*_AROUND_SQUARE), levels=[3])
        assert sorted(f.boundary_id for f in feats) == ["geopode-1", "grid3-2"]

    def test_level_filter(self):
        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        _make_boundary("Jere", 2, _INSIDE, "ng-bo-jere", parent_boundary_id="ng-bo")
        feats = LabsAdminBoundarySource().list_in_bbox(_bbox(*_AROUND_SQUARE), levels=[2])
        assert [f.name for f in feats] == ["Jere"]

    def test_iso_filter_excludes_other_countries(self):
        from django.contrib.gis.geos import GEOSGeometry, MultiPolygon

        from connect_labs.labs.admin_boundaries.models import AdminBoundary

        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        AdminBoundary.objects.create(
            iso_code="KEN",
            admin_level=1,
            name="Nairobi",
            boundary_id="ke-nbi",
            geometry=MultiPolygon(GEOSGeometry(_INSIDE, srid=4326), srid=4326),
            source="grid3",
        )
        feats = LabsAdminBoundarySource().list_in_bbox(_bbox(*_AROUND_SQUARE), iso="NGA")
        assert {f.name for f in feats} == {"Borno"}

    def test_simplify_tolerance_yields_valid_geometry(self):
        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        feats = LabsAdminBoundarySource().list_in_bbox(_bbox(*_AROUND_SQUARE), tolerance=0.001)
        assert feats[0].geometry["type"] in ("Polygon", "MultiPolygon")


class TestOvertureViewport:
    def test_calls_bbox_query_and_normalises(self, monkeypatch):
        captured = {}

        def fake_bbox(a2, bbox_wkt, subtypes=None, simplify=None, limit=1500):
            captured.update(a2=a2, subtypes=subtypes, simplify=simplify, bbox_wkt=bbox_wkt)
            return [
                {
                    "name": "Jere",
                    "subtype": "county",
                    "region": "NG-BO",
                    "area_km2": 12.3,
                    "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
                }
            ]

        monkeypatch.setattr(ab.boundaries, "list_admin_areas_in_bbox", fake_bbox)
        feats = OvertureBoundarySource().list_in_bbox(_bbox(*_AROUND_SQUARE), iso="NGA", tolerance=0.002)
        assert captured["a2"] == "NG" and captured["simplify"] == 0.002
        assert len(feats) == 1
        f = feats[0]
        assert f.source == "overture" and f.level == ab.LEVEL_COUNTY and f.name == "Jere"
        assert f.geometry["type"] == "Polygon" and f.area_km2 == 12.3

    def test_requires_iso(self):
        # Overture can't prune the parquet without a country; no iso -> empty, no query.
        assert OvertureBoundarySource().list_in_bbox(_bbox(*_AROUND_SQUARE), iso=None) == []

    def test_a_viewport_never_fetches_whole_countries_unless_asked(self, monkeypatch):
        # A country outline is huge and the map draws countries from its own tiles.
        captured = {}

        def fake_bbox(a2, bbox_wkt, subtypes=None, simplify=None, limit=1500):
            captured["subtypes"] = subtypes
            return []

        monkeypatch.setattr(ab.boundaries, "list_admin_areas_in_bbox", fake_bbox)
        OvertureBoundarySource().list_in_bbox(_bbox(*_AROUND_SQUARE), iso="NGA")
        assert captured["subtypes"] == ["region", "county", "locality"]
        OvertureBoundarySource().list_in_bbox(_bbox(*_AROUND_SQUARE), iso="NGA", levels=[ab.LEVEL_COUNTY])
        assert captured["subtypes"] == ["county"]


class TestWholeCountries:
    """Level 0 is a whole country: Overture's ``country`` subtype, found by code."""

    def test_level_zero_is_a_country_everywhere(self):
        assert ab.level_label(ab.LEVEL_COUNTRY) == "Country"
        assert ab.level_label(ab.LEVEL_COUNTRY, "NGA") == "Country"
        assert OvertureBoundarySource().covers("NGA", ab.LEVEL_COUNTRY)

    def test_a_countrys_outline_is_looked_up_as_the_country_subtype(self, monkeypatch):
        seen = {}

        def fake_geom(a2, name, subtype, region=None):
            seen.update(a2=a2, subtype=subtype)
            return {"type": "Polygon", "coordinates": []}

        monkeypatch.setattr(ab.boundaries, "get_admin_area_geojson", fake_geom)
        area = AdminArea(name="Nigeria", level=0, source="overture", country="NGA", ref={"alpha2": "NG"})
        assert OvertureBoundarySource().get_geometry(area)["type"] == "Polygon"
        assert seen == {"a2": "NG", "subtype": "country"}

    def test_the_country_query_ignores_the_name_and_takes_the_land_outline(self, monkeypatch):
        from connect_labs.microplans.core import boundaries

        ran = {}

        class Con:
            def execute(self, sql, params):
                ran.update(sql=" ".join(sql.split()), params=params)
                return self

            def fetchall(self):
                return [('{"type": "Polygon", "coordinates": []}',)]

        monkeypatch.setattr(boundaries.overture, "connect", lambda: Con())
        monkeypatch.setattr(boundaries, "_division_area", lambda: "divisions.parquet")
        monkeypatch.setattr(boundaries, "_key", lambda *parts: "test-" + str(abs(hash(parts))))
        geom = boundaries.get_admin_area_geojson("CI", "Ivory Coast", "country", region="CI-AB")
        assert geom["type"] == "Polygon"
        # A map's name for a country need not be Overture's, so only the code is matched;
        # of its land and maritime outlines, the smaller (land) one comes first.
        assert ran["params"] == ["CI", "country"]
        assert "names.primary = ?" not in ran["sql"]
        assert "ORDER BY coalesce(class, 'land') = 'maritime', ST_Area(geometry)" in ran["sql"]

        # A named area is matched by name; of a coastal one's land and maritime outlines,
        # the land one comes first (#3345). No size ordering is needed there.
        boundaries.get_admin_area_geojson("NG", "Jere", "county", region="NG-BO")
        assert ran["params"] == ["NG", "county", "Jere", "NG-BO"]
        assert "ORDER BY coalesce(class, 'land') = 'maritime' LIMIT 1" in ran["sql"]


@pytest.mark.django_db
class TestResolverViewport:
    def test_dispatches_to_labs_and_flags_truncation(self):
        for i in range(3):
            _make_boundary(f"Area{i}", 1, _SQUARE, f"a{i}")
        feats, truncated = BoundaryResolver().boundaries_in_bbox(
            _bbox(*_AROUND_SQUARE), source="labs", iso="NGA", limit=2
        )
        assert truncated is True
        assert len(feats) == 2

    def test_no_truncation_under_cap(self):
        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        feats, truncated = BoundaryResolver().boundaries_in_bbox(_bbox(*_AROUND_SQUARE), source="labs", iso="NGA")
        assert truncated is False and [f.name for f in feats] == ["Borno"]

    def test_source_pick_overture(self, monkeypatch):
        _make_boundary("Borno", 1, _SQUARE, "ng-bo")  # labs present, but user picks overture

        def fake_bbox(a2, bbox_wkt, subtypes=None, simplify=None, limit=1500):
            return [
                {
                    "name": "Ovr",
                    "subtype": "region",
                    "region": "x",
                    "area_km2": 1.0,
                    "geometry": {"type": "Polygon", "coordinates": []},
                }
            ]

        monkeypatch.setattr(ab.boundaries, "list_admin_areas_in_bbox", fake_bbox)
        feats, _ = BoundaryResolver().boundaries_in_bbox(_bbox(*_AROUND_SQUARE), source="overture", iso="NGA")
        assert [f.name for f in feats] == ["Ovr"]


def _login_labs(client, django_user_model):
    import time

    user = django_user_model.objects.create(username="vp", email="vp@example.com")
    client.force_login(user)
    s = client.session
    s["labs_oauth"] = {"access_token": "t", "expires_at": time.time() + 3600}
    s.save()


@pytest.mark.django_db
class TestViewportEndpoint:
    def test_returns_featurecollection_for_bbox(self, client, django_user_model):
        from django.urls import reverse

        _make_boundary("Borno", 1, _SQUARE, "ng-bo", population=5_000_000)
        _make_boundary("Far", 1, _OUTSIDE, "far")
        _login_labs(client, django_user_model)
        resp = client.get(
            reverse("microplans:boundary_viewport"),
            {"bbox": "12.9,10.9,13.3,11.3", "iso": "NGA", "source": "labs", "zoom": "9"},
        )
        data = resp.json()
        assert data["status"] == "ok"
        assert data["type"] == "FeatureCollection"
        assert data["source"] == "labs"
        assert data["truncated"] is False
        assert [f["properties"]["name"] for f in data["features"]] == ["Borno"]
        props = data["features"][0]["properties"]
        assert props["admin_level"] == 1 and props["population"] == 5_000_000
        assert data["features"][0]["geometry"]["type"] in ("Polygon", "MultiPolygon")
        assert "labs" in data["available_sources"]
        assert data["source_labels"]["labs"]

    def test_level_filter_param(self, client, django_user_model):
        from django.urls import reverse

        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        _make_boundary("Jere", 2, _INSIDE, "ng-bo-jere", parent_boundary_id="ng-bo")
        _login_labs(client, django_user_model)
        resp = client.get(
            reverse("microplans:boundary_viewport"),
            {"bbox": "12.9,10.9,13.3,11.3", "iso": "NGA", "level": "2"},
        )
        assert [f["properties"]["name"] for f in resp.json()["features"]] == ["Jere"]

    def test_wards_around_a_point_carry_ward_lga_state_and_provider(self, client, django_user_model):
        """Simple Microplan fills blank Ward/LGA/State from the ward containing a work
        area's centroid: it asks this endpoint for the level-3 labs wards around the
        point and picks the preferred provider when GeoPoDe and GRID3 both load it."""
        from django.urls import reverse

        parents = {"parent_names": {"state": "Kaduna", "lga": "Sabon Gari"}}
        _make_boundary("Sabon Gari", 3, _SQUARE, "ng-sg-geopode", source="geopode", extra=parents)
        _make_boundary("Sabongari", 3, _SQUARE, "ng-sg-grid3", source="grid3", extra=parents)
        _make_boundary("Kaduna", 1, _SQUARE, "ng-kd")  # not a ward: filtered out by level
        _login_labs(client, django_user_model)
        url = reverse("microplans:boundary_viewport")

        # a point inside the ward
        resp = client.get(url, {"bbox": "13.09,11.09,13.11,11.11", "level": "3", "source": "labs", "zoom": "14"})
        data = resp.json()
        assert data["status"] == "ok" and data["source"] == "labs"
        props = sorted((f["properties"] for f in data["features"]), key=lambda p: p["provider_rank"])
        assert [(p["name"], p["lga"], p["state"], p["provider"]) for p in props] == [
            ("Sabon Gari", "Sabon Gari", "Kaduna", "geopode"),
            ("Sabongari", "Sabon Gari", "Kaduna", "grid3"),
        ]
        assert props[0]["provider_rank"] < props[1]["provider_rank"]

        # a point outside every ward
        resp = client.get(url, {"bbox": "14.49,12.49,14.51,12.51", "level": "3", "source": "labs", "zoom": "14"})
        assert resp.json()["features"] == []

    def test_missing_bbox_is_400(self, client, django_user_model):
        from django.urls import reverse

        _login_labs(client, django_user_model)
        assert client.get(reverse("microplans:boundary_viewport")).status_code == 400

    def test_malformed_bbox_is_400(self, client, django_user_model):
        from django.urls import reverse

        _login_labs(client, django_user_model)
        assert client.get(reverse("microplans:boundary_viewport"), {"bbox": "nope"}).status_code == 400


@pytest.mark.django_db
class TestCountryLevels:
    """Countries differ in depth: the levels on offer come from the data."""

    def test_levels_are_what_any_source_has_for_the_country(self, monkeypatch):
        # Coverage unknown (no country outline): an unknown coverage never hides a level.
        monkeypatch.setattr(ab.boundaries, "division_coverage", lambda a2: {"country_km2": None, "share": {}})
        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        _make_boundary("Settlement", 4, _SQUARE, "ng-s1")

        class TwoLevels(BoundarySource):
            name = "two"

            def covers(self, country3, level):
                return level in (0, 1, 2)

        resolver = BoundaryResolver(sources=[LabsAdminBoundarySource(), TwoLevels()])
        # labs adds the fourth level it holds; the country itself (0) is never a sub-level
        assert resolver.levels_for("NGA") == [1, 2, 4]
        assert resolver.levels_for("KEN") == [1, 2]

    def test_the_levels_endpoint_needs_a_login_and_a_country(self, client, django_user_model, monkeypatch):
        from django.urls import reverse

        monkeypatch.setattr(
            ab.boundaries,
            "division_coverage",
            lambda a2: {"country_km2": 900000.0, "share": {"region": 1.0, "county": 1.0, "locality": 0.42}},
        )

        url = reverse("microplans:boundary_levels")
        assert client.get(url + "?iso=NG").status_code in (302, 403)
        _login_labs(client, django_user_model)
        assert client.get(url).status_code == 400
        body = client.get(url + "?iso=NG").json()
        # No labs boundaries here, so Overture's levels; its localities cover 42% of
        # the country, so Level 3 is reported and not offered.
        assert body["levels"] == [1, 2]
        assert body["coverage"]["3"] == {"source": "overture", "coverage": 0.42, "offered": False}
        assert body["coverage"]["1"]["offered"] is True


@pytest.mark.django_db
class TestLevelCoverage:
    """A level is offered only when the source that would draw it covers the country."""

    def test_a_scatter_of_villages_is_not_a_level(self, monkeypatch):
        # Somalia on Overture 2026-10-21.0: regions and counties cover it, 89 localities do not.
        monkeypatch.setattr(
            ab.boundaries,
            "division_coverage",
            lambda a2: {"country_km2": 635556.0, "share": {"region": 1.0, "county": 1.0, "locality": 0.0002}},
        )
        resolver = BoundaryResolver(sources=[OvertureBoundarySource()])
        assert resolver.levels_for("SOM") == [1, 2]
        assert resolver.level_coverage("SOM")[3]["offered"] is False

    def test_labs_coverage_is_its_areas_against_the_country(self, monkeypatch):
        from django.core.cache import cache

        cache.clear()
        # _SQUARE is 0.2 x 0.2 degrees at 11N: about 480 km2.
        _make_boundary("Borno", 1, _SQUARE, "ng-bo")
        _make_boundary("Ward", 3, _INSIDE, "ng-w1")
        monkeypatch.setattr(ab.boundaries, "division_coverage", lambda a2: {"country_km2": 500.0, "share": {}})
        labs = LabsAdminBoundarySource()
        assert 0.9 < labs.coverage("NGA", 1) < 1.0
        assert labs.coverage("NGA", 3) < 0.01
        resolver = BoundaryResolver(sources=[labs], country_order={"NGA": ("labs",)})
        assert resolver.levels_for("NGA") == [1]

    def test_unknown_coverage_keeps_the_level(self, monkeypatch):
        def broken(a2):
            raise RuntimeError("no snapshot")

        monkeypatch.setattr(ab.boundaries, "division_coverage", broken)
        resolver = BoundaryResolver(sources=[OvertureBoundarySource()])
        assert resolver.levels_for("SOM") == [1, 2, 3]
        assert all(row["coverage"] is None for row in resolver.level_coverage("SOM").values())


def test_a_non_finite_country_area_is_unknown_so_the_levels_stay_offered(monkeypatch):
    # India's Overture outline returned NaN (release 2026-10-21.0); NaN is truthy, so every
    # share became NaN and `NaN >= 0.8` hid all three levels. Unknown must keep them.
    import math

    from django.core.cache import cache

    from connect_labs.microplans.core import boundaries as b

    class _Con:
        def execute(self, *_a, **_k):
            return self

        def fetchall(self):
            return [("country", math.nan), ("region", 3.2e6), ("county", math.nan)]

    cache.clear()
    monkeypatch.setattr(b.overture, "connect", lambda: _Con())
    monkeypatch.setattr(b, "_division_area", lambda: "s3://x/*.parquet")
    result = b.division_coverage("IN")
    assert result["country_km2"] is None
    assert result["share"] == {"region": None, "county": None}


class TestProviderTwins:
    """One area from two providers, by where it is and how big, whatever each calls it."""

    def test_the_preferred_providers_area_is_kept(self):
        rows = [("b", 1, "geoboundaries", 1.0, 0.0, 100.0), ("a", 1, "geopode", 0.0, 0.0, 95.0)]
        assert provider_twins(rows) == {"b": "a"}

    def test_a_third_providers_copy_goes_to_the_same_area(self):
        rows = [(s, 1, s, 0.0, 0.0, 100.0) for s in ("geoboundaries", "grid3", "geopode")]
        assert provider_twins(rows) == {"grid3": "geopode", "geoboundaries": "geopode"}

    def test_areas_that_only_look_alike_are_kept(self):
        one = ("a", 1, "geopode", 0.0, 0.0, 100.0)
        for other in (
            ("b", 1, "geopode", 0.0, 0.0, 100.0),  # the same provider
            ("b", 2, "grid3", 0.0, 0.0, 100.0),  # another level
            ("b", 1, "grid3", 0.0, 0.0, 20.0),  # a town inside it
            ("b", 1, "grid3", 10.0, 0.0, 100.0),  # its neighbour
            ("b", 1, "grid3", None, None, None),  # no outline
        ):
            assert provider_twins([one, other]) == {}

    def test_wards_are_never_judged_by_shape(self):
        assert provider_twins([(s, 3, s, 0.0, 0.0, 100.0) for s in ("geopode", "grid3")]) == {}
