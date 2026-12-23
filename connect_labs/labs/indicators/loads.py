"""The indicator loads, as plain functions with explicit parameters.

Each was a management command's ``handle``; ``load_africa_boundaries`` and
``load_indicators`` are now thin wrappers over these, and ``labs/data_loads/registry.py``
names them for the ``data_load_run`` MCP tool.

* :func:`load_africa_boundaries` -- ADM0 + ADM1 (and, where IGME publishes it, ADM2) from
  geoBoundaries for Africa, or for named countries in ``africa.SCOPE``.
* :func:`load_indicators` -- the loader stages (``stages.py`` declares their order and why),
  one or all, for Africa or named countries. Every stage is idempotent: values upsert on
  ``(indicator, boundary, year, source)``, so a rerun repairs rather than duplicates.

Both start a new version of the targeting page's cached answers when they finish, since
they may rewrite rows in place.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from django.utils import timezone

from connect_labs.labs.data_loads import InvalidParams, Log, null_log
from connect_labs.labs.indicators import boundaries as boundary_set
from connect_labs.labs.indicators import policy, stages
from connect_labs.labs.indicators.africa import BEYOND_AFRICA, ISO_CODES, name_for
from connect_labs.labs.indicators.models import IndicatorValue, IngestRun, Source
from connect_labs.labs.indicators.sources import (
    accessibility,
    base,
    calibrate,
    derive,
    dhs,
    espen,
    fsnau,
    gsap,
    hapi,
    igme,
    igme_cod,
    igme_subnational,
    ihme_lbd,
    malaria_atlas,
    rainfall,
    settlement,
    ucdp,
    unicef_lbw,
    unicef_national,
    unicef_sdmx,
    who_pct,
    worldbank,
    worldpop,
    worldpop_agesex,
    worldpop_raster,
    wpp,
)

STAGES = stages.NAMES  # the order and the reasons live in labs/indicators/stages.py

# ---------------------------------------------------------------------------
# Boundaries for the targeting analysis
# ---------------------------------------------------------------------------

AFRICA_BOUNDARY_LEVELS = [0, 1]

#: Countries where IGME publishes subnational child mortality at ADM2. Loading ADM2 everywhere
#: would treble the boundary table for data we cannot use; these are the ones where a deeper
#: boundary is backed by a deeper estimate.
ADM2_COUNTRIES = [
    "AGO",
    "BEN",
    "CMR",
    "ETH",
    "GIN",
    "LBR",
    "MDG",
    "MLI",
    "MRT",
    "MWI",
    "NAM",
    "RWA",
    "SEN",
    "SLE",
    "TZA",
    "UGA",
    "ZMB",
    "ZWE",
]


def _codes(iso_codes: list[str] | None) -> list[str]:
    """Named countries, upper-cased, or all of Africa when none are named.

    Not checked against ``africa.SCOPE`` here, so the management commands keep taking any
    code; the registry's schema (``data_loads/registry.py``) holds a remote caller to it.
    """
    codes = [c.strip().upper() for c in (iso_codes or []) if c and c.strip()]
    return codes or list(ISO_CODES)


def load_africa_boundaries(
    iso_codes: list[str] | None = None,
    clear: bool = False,
    adm2: bool = False,
    missing_only: bool = False,
    log: Log = null_log,
) -> dict:
    """ADM0 and ADM1 from geoBoundaries for each country (default: all of Africa).

    ADM1 is where subnational under-5 mortality lives, so that is as deep as the targeting
    analysis goes; ``adm2`` adds ADM2 for ``ADM2_COUNTRIES`` only. Countries beyond Africa
    (``africa.BEYOND_AFRICA``) load the same way, only when named. ``missing_only`` skips
    countries that already have ADM1.
    """
    from connect_labs.labs.admin_boundaries.services import GeoBoundariesLoader
    from connect_labs.labs.indicators import response_cache

    codes = _codes(iso_codes)
    try:
        out: dict = {"loaded": [], "failed": [], "skipped": []}
        if missing_only:
            have = set(
                boundary_set.owned()
                .filter(admin_level=1, iso_code__in=codes)
                .values_list("iso_code", flat=True)
                .distinct()
            )
            out["skipped"] = [c for c in codes if c in have]
            codes = [c for c in codes if c not in have]
            if out["skipped"]:
                log(f"skipping {len(out['skipped'])} country(ies) already loaded")

        loader = GeoBoundariesLoader()
        for i, iso in enumerate(codes, 1):
            label = f"[{i}/{len(codes)}] {iso} {name_for(iso)}"
            levels = list(AFRICA_BOUNDARY_LEVELS)
            if adm2 and iso in ADM2_COUNTRIES:
                levels.append(2)
            try:
                result = loader.load_country(iso, levels=levels, clear=clear)
                total = getattr(result, "total_loaded", 0)
                if total:
                    out["loaded"].append(iso)
                    log(f"{label}: {total} boundaries")
                else:
                    out["failed"].append(iso)
                    log(f"{label}: nothing loaded")
            except Exception as exc:  # noqa: BLE001 -- one country must not stop the sweep
                out["failed"].append(iso)
                log(f"{label}: {exc}")

        log(f"loaded {len(out['loaded'])} country(ies)")
        if out["failed"]:
            log(f"no data for: {', '.join(out['failed'])}")
        counts = boundary_set.owned().filter(iso_code__in=ISO_CODES, admin_level__in=AFRICA_BOUNDARY_LEVELS)
        out["africa"] = {
            "adm0": counts.filter(admin_level=0).count(),
            "adm1": counts.filter(admin_level=1).count(),
        }
        log(f"Africa now holds {out['africa']['adm0']} ADM0 and {out['africa']['adm1']} ADM1 boundaries")
        beyond = [c for c in codes if c in BEYOND_AFRICA]
        if beyond:
            extra = boundary_set.owned().filter(iso_code__in=beyond, admin_level__in=AFRICA_BOUNDARY_LEVELS)
            out["beyond_africa"] = {
                "countries": beyond,
                "adm0": extra.filter(admin_level=0).count(),
                "adm1": extra.filter(admin_level=1).count(),
            }
            log(f"beyond Africa ({', '.join(beyond)}): {out['beyond_africa']}")
        return out
    finally:
        # The targeting page caches its answers per version of the data; this may rewrite
        # rows in place, so it starts a new version.
        response_cache.invalidate()


# ---------------------------------------------------------------------------
# Indicators
# ---------------------------------------------------------------------------


def load_indicators(
    iso_codes: list[str] | None = None,
    stage: str | None = None,
    workers: int | None = None,
    limit: int | None = None,
    missing_only: bool = False,
    levels: list[int] | None = None,
    source: str | None = None,
    measure: str | None = None,
    log: Log = null_log,
) -> dict:
    """Run one loader stage, or all of them in dependency order, for the named countries (default Africa).

    ``levels`` (admin levels), ``workers``, ``limit``, ``missing_only``, ``source`` and
    ``measure`` narrow particular stages; each stage's method says which it reads. Returns the
    stages run and every ``IngestRun`` they recorded.
    """
    from connect_labs.labs.indicators import response_cache

    if stage is not None and stage not in STAGES:
        raise InvalidParams(f"unknown stage {stage!r}; stages are: {', '.join(STAGES)}")
    codes = _codes(iso_codes)
    opts = {
        "workers": workers if workers is not None else worldpop.MAX_WORKERS,
        "limit": limit,
        "missing_only": missing_only,
        "levels": ",".join(str(int(x)) for x in levels) if levels else None,
        "source": source,
        "measure": measure,
    }
    try:
        if not boundary_set.owned().filter(iso_code__in=codes, admin_level=1).exists():
            log("No ADM1 boundaries for the requested countries. Run load_africa_boundaries first.")
            return {"stages": [], "runs": [], "refused": "no ADM1 boundaries for the requested countries"}
        to_run = [stage] if stage else list(STAGES)
        run = IndicatorLoad(log)
        for name in to_run:
            getattr(run, f"_stage_{name}")(codes, opts)
        log("done")
        return {"stages": to_run, "runs": run.runs}
    finally:
        # The targeting page caches its answers per version of the data; this may rewrite
        # rows in place, so it starts a new version.
        response_cache.invalidate()


class IndicatorLoad:
    """The loader stages. Each ``_stage_<name>`` is declared in ``stages.py`` (tests/test_stages.py)."""

    def __init__(self, log: Log = null_log):
        self.log = log
        #: One entry per IngestRun this load recorded, for the caller's summary.
        self.runs: list[dict] = []

    # -- stages ------------------------------------------------------------

    def _stage_mortality(self, codes, opts):
        only = opts.get("measure")
        wanted = lambda m: only is None or m == only  # noqa: E731

        for measure in ("u5mr", "imr"):
            if not wanted(measure):
                continue
            with self._run(Source.DHS, measure) as ctx:
                rows = dhs.load(measure, iso_codes=codes)
                ctx["rows"] = base.upsert(rows)
                ctx["swept"] = base.retract_unmatched(rows)
                ctx["countries"] = len({r.boundary.iso_code for r in rows})

            with self._run(Source.IGME, measure) as ctx:
                rows = igme.load(measure, iso_codes=codes)
                ctx["rows"] = base.upsert(rows)
                ctx["countries"] = len({r.boundary.iso_code for r in rows})

        # Neonatal: IGME's national series only. DHS's subnational nmr is not
        # loaded here, and the survey-based routes reach ~24 countries.
        if wanted("nmr"):
            with self._run(Source.IGME, "nmr") as ctx:
                rows = igme.load("nmr", iso_codes=codes)
                ctx["rows"] = base.upsert(rows)
                ctx["countries"] = len({r.boundary.iso_code for r in rows})

        # IGME's own small-area model — preferred over anything we derive.
        # Not narrowed by --measure: this loader retracts rows it refuses, so a
        # targeted top-up of one national series must never re-run it.
        if only is not None:
            return
        for measure in ("u5mr", "nmr"):
            with self._run(Source.IGME_SUBNATIONAL, measure) as ctx:
                rows = igme_subnational.load(measure, iso_codes=codes)
                ctx["rows"] = base.upsert(rows)
                ctx["countries"] = len({r.boundary.iso_code for r in rows})

    def _stage_calibrate(self, codes, opts):
        # Runs after mortality: needs both the raw surveys and the IGME series.
        for measure in calibrate.CALIBRATED:
            with self._run(Source.DHS_CALIBRATED, measure) as ctx:
                rows = calibrate.load(measure, iso_codes=codes)
                ctx["rows"] = base.upsert(rows)
                ctx["swept"] = base.retract_unmatched(rows)
                ctx["countries"] = len({r.boundary.iso_code for r in rows})

    def _stage_fertility(self, codes, opts):
        with self._run(Source.DHS, "tfr") as ctx:
            rows = dhs.load("tfr", iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["swept"] = base.retract_unmatched(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})

        # National fallback. Without it, a country with no recent DHS has no
        # route to a births estimate and drops out of continental totals
        # silently — a worse error than a coarser number.
        with self._run(Source.WORLDBANK, "tfr") as ctx:
            rows = worldbank.load("tfr", iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})

        # Not a targeting criterion — the series that lets a count measured in
        # one year be carried to the year a programme actually runs.
        with self._run(Source.WORLDBANK, "pop_growth_rate") as ctx:
            rows = worldbank.load("pop_growth_rate", iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})

    def _stage_population(self, codes, opts):
        # HAPI first: it returns a whole country per request, where WorldPop
        # needs a task per polygon and queues them server-side. HAPI cannot
        # supply pop_u1, so WorldPop still has work to do — but everything HAPI
        # covers is population we do not have to wait for.
        if opts.get("source") in (None, "hapi"):
            for level in (1, 2):
                with self._run(Source.HAPI, f"adm{level}") as ctx:
                    rows = hapi.load(codes, admin_level=level)
                    ctx["rows"] = base.upsert(rows)
                    ctx["countries"] = len({r.boundary.iso_code for r in rows})

        if opts.get("source") == "hapi":
            return

        self._stage_population_worldpop(codes, opts)

    def _stage_population_worldpop(self, codes, opts):
        # Never ADM0. A country's population is the sum of its regions — asking
        # the service for the country outline as well would cost a second
        # measurement that can only disagree with the first, and every ADM0 in
        # Africa is far over the service's 100,000 km2 area cap anyway.
        #
        # ADM1 is the default because it is the layer every method can use.
        # ADM2 is opt-in rather than automatic: it is 1,518 more boundaries
        # against an undocumented daily quota, and spending the quota there
        # before ADM1 is complete would leave the base layer short. It matters
        # nonetheless — where a method resolves at ADM2, a district with no
        # population of its own contributes no births, and population is a
        # count, so it can never be inherited from the province above.
        levels = [int(x) for x in str(opts.get("levels") or "1").split(",") if x.strip()]
        if any(lvl not in (1, 2) for lvl in levels):
            raise InvalidParams(f"levels must be 1 and/or 2 for WorldPop, got {opts['levels']!r}")

        boundaries = list(
            boundary_set.owned()
            .filter(iso_code__in=codes, admin_level__in=levels)
            .order_by("admin_level", "iso_code", "name")
        )
        if opts.get("missing_only"):
            # Keyed on pop_u1, NOT pop_total. HAPI supplies a total but has no
            # 0-1 band, so keying on pop_total would skip precisely the
            # boundaries that still need WorldPop — and births coverage would
            # silently plateau.
            have = set(IndicatorValue.objects.filter(indicator="pop_u1").values_list("boundary_id", flat=True))
            before = len(boundaries)
            boundaries = [b for b in boundaries if b.pk not in have]
            self.log(f"  skipping {before - len(boundaries)} boundaries already loaded")

        if opts.get("limit"):
            boundaries = boundaries[: opts["limit"]]

        if not boundaries:
            self.log("  nothing to fetch")
            return

        self.log(
            f"WorldPop: {len(boundaries)} boundaries, {opts['workers']} workers. "
            "Each is a hosted zonal-stats task; expect several seconds apiece."
        )
        started = time.time()

        def progress(done, total, boundary, n_rows):
            if done % 25 == 0 or done == total:
                rate = done / max(time.time() - started, 1e-6)
                left = (total - done) / rate if rate else 0
                self.log(
                    f"  {done}/{total} ({done * 100 // total}%) — "
                    f"{boundary.iso_code} {boundary.name} — ~{left / 60:.0f} min left"
                )

        # Written as each boundary lands, not buffered to the end: a run this
        # long must not be all-or-nothing.
        seen_countries: set[str] = set()

        def sink(rows):
            base.upsert(rows)
            seen_countries.update(r.boundary.iso_code for r in rows)

        with self._run(Source.WORLDPOP, "") as ctx:
            produced, failures = worldpop.load(
                boundaries, max_workers=opts["workers"], on_progress=progress, sink=sink
            )
            ctx["rows"] = produced
            ctx["countries"] = len(seen_countries)
            if failures:
                ctx["detail"] = f"{len(failures)} boundaries returned no data: " + ", ".join(failures[:50])
                self.log(f"  {len(failures)} boundaries returned no population")

    def _derive(self, indicator, loader, codes, **kwargs):
        """Write one derived measure and sweep what this run no longer produces.

        Every derivation sweeps, not only the coverage gaps. A derived row's
        natural key includes its YEAR, and the year is its inputs' vintage — so
        when an input moves (WorldPop 2020 to the 2022 raster, a fertility
        fallback to the infant-cohort method) the new row lands beside the old
        one instead of replacing it. The resolver then prefers the most recent
        year, which is whichever derivation happened to read the newest input,
        not whichever ran last.

        That is how Rwanda's births read 64,370 against a true ~400,000: a
        fertility-method row from HAPI's 2023 table outranked the current
        infant-cohort row from WorldPop's 2022 grid on year alone, and 700
        boundaries across the continent did the same. See derive.sweep_derived.
        """
        with self._run(Source.DERIVED, indicator) as ctx:
            rows = loader(iso_codes=codes, **kwargs)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})
            ctx["swept"] = derive.sweep_derived(rows, [indicator], iso_codes=codes)
            if ctx["swept"]:
                self.log(f"  swept {ctx['swept']} {indicator} rows the derivation no longer produces")
        return rows

    def _stage_births(self, codes, opts):
        # The UN's national births first: they are only read afterwards, by the audit at the end of this stage.
        with self._run(Source.WPP, wpp.MEASURE) as ctx:
            rows = wpp.load(iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})
        self._derive("births", derive.load, codes)
        self._derive("births_fertility_check", derive.load_fertility_crosscheck, codes)

        # Depend on births, so they run last in this stage.
        self._derive("expected_deaths", derive.load_expected_deaths, codes)
        self._derive("births_lbw", derive.load_lbw_births, codes)

        off = [a for a in derive.births_audit(iso_codes=codes) if a["off"]]
        if off:
            self.log(
                "  births vs UN WPP, countries more than "
                f"{derive.BIRTHS_TOLERANCE:.0%} apart: "
                + ", ".join(f"{a['iso']} {a['ratio']:.2f}x" for a in sorted(off, key=lambda a: a["iso"]))
            )

        div = derive.births_divergence(iso_codes=codes)
        if div:
            wide = sum(1 for d in div.values() if d > 0.25)
            self.log(f"  births cross-check: {wide} of {len(div)} regions disagree by >25%")

    def _stage_conflict(self, codes, opts):
        """Reported conflict deaths (UCDP GED) and the rate per 100,000 people.

        Additive: writes conflict_deaths and conflict_rate only. The rate needs population, so it follows the
        population stage; without one the deaths still load and the rate waits.
        """
        with self._run(Source.UCDP, ucdp.MEASURE) as ctx:
            rows = ucdp.load(iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})
        self._derive("conflict_rate", derive.load_conflict_rate, codes)

    def _stage_lbw(self, codes, opts):
        """Low birthweight, the facility-delivery signal beside it, and their counts.

        What Kangaroo Mother Care is sized on. Additive by construction: it
        writes lbw_rate, facility_delivery, births_lbw and facility_delivery_gap,
        and its sweeps are scoped to those measures alone, so it can be run
        against a populated database without touching anything else in it.
        Needs births, so it follows the births stage.
        """
        with self._run(Source.UNICEF_LBW, "lbw_rate") as ctx:
            rows = unicef_lbw.load(iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})
            regional = sorted(r.boundary.iso_code for r in rows if r.extra.get("regional_proxy"))
            ctx["detail"] = f"regional proxy for: {', '.join(regional) or 'none'}"
            self.log(f"  regional proxy (no national estimate): {', '.join(regional) or 'none'}")

        with self._run(Source.DHS, "facility_delivery") as ctx:
            rows = dhs.load("facility_delivery", iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["swept"] = base.retract_unmatched(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})

        self._derive("births_lbw", derive.load_lbw_births, codes)
        self._derive(
            "facility_delivery_gap",
            lambda iso_codes: derive.load_coverage_gaps(iso_codes=iso_codes, only=["facility_delivery"]),
            codes,
        )

    def _stage_child_health(self, codes, opts):
        """Diarrhoea, ORS and breastfeeding — and the ORS gap they imply.

        Runs after population and births, since the derived gap needs pop_u5.
        """
        for measure in (
            "diarrhoea_prevalence",
            "ors_coverage",
            "diarrhoea_untreated",
            "exclusive_breastfeeding",
            "stunting",
            "wasting",
            "vitamin_a_coverage",
            "deworming_coverage",  # the CHC cost-effectiveness model's dw_cov (connect_labs/effectiveness)
            "measles_vaccination",
            "dpt3_vaccination",
            "full_immunisation",
            "malaria_prevalence",
            "malaria_treatment",
            "itn_use_children",
            "ari_prevalence",
            "fever_prevalence",
            "ari_antibiotics",
            "zinc_coverage",
            "skilled_birth_attendance",
            "facility_delivery",
            "anc4",
            "mean_household_size",
            "improved_water",
            "improved_sanitation",
            # Tier 1 of docs/indicators-data-acquisition.md.
            "zero_dose",
            "fp_unmet_need",
            "fp_modern_method",
            "fp_demand_satisfied",
            "itn_household",
            "itn_pregnant",
            "iptp3",
            "careseeking_diarrhoea",
            "careseeking_fever",
            "underweight",
            "severe_wasting",
            "child_anaemia",
            "women_anaemia",
            "iron_pregnancy",
            "min_meal_frequency",
            "postnatal_2days",
            "handwashing",
            "water_on_premises",
            "open_defecation",
            "birth_certificate",
        ):
            with self._run(Source.DHS, measure) as ctx:
                rows = dhs.load(measure, iso_codes=codes)
                ctx["rows"] = base.upsert(rows)
                ctx["swept"] = base.retract_unmatched(rows)
                ctx["countries"] = len({r.boundary.iso_code for r in rows})

        self._derive("ors_gap_children", derive.load_ors_gap, codes)
        self._derive("households", derive.load_households, codes)

        # One row per coverage measure, driven by the registry, and a sweep --
        # a derived row is a function of other rows, so one the derivation no
        # longer produces is the previous version of the arithmetic rather than
        # data worth keeping. See derive.sweep_derived.
        with self._run(Source.DERIVED, "coverage_gaps") as ctx:
            rows = derive.load_coverage_gaps(iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})
            ctx["swept"] = derive.sweep_derived(rows, derive.gap_indicators(), iso_codes=codes)

    def _stage_national_survey(self, codes, opts):
        """The survey's own country figure for every survey indicator the policy admits it for.

        Additive and independent of the regional stages: it writes ``dhs_national``
        rows only, so it can be run alone (``--stage national_survey``) against a
        populated database. Needs ADM0 boundaries, which every other stage already does.
        """
        for measure in dhs.INDICATORS:
            if not any(e.source == Source.DHS_NATIONAL for e in policy.POLICY.get(measure, ())):
                continue  # a row no policy admits would sit unread
            with self._run(Source.DHS_NATIONAL, measure) as ctx:
                rows = dhs.load_national(measure, iso_codes=codes)
                ctx["rows"] = base.upsert(rows)
                ctx["countries"] = len({r.boundary.iso_code for r in rows})

    def _stage_poverty(self, codes, opts):
        """Poverty by region (World Bank GSAP), joined to admin-1 boundaries by name.

        Additive and independent of every other stage: it writes the two poverty measures only. Regions that match no
        boundary are named in the run's detail and left without a value.
        """
        with self._run(Source.GSAP, "poverty") as ctx:
            rows, misses = gsap.load(iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})
            ctx["detail"] = "; ".join(f"{iso}: {', '.join(m)}" for iso, m in sorted(misses.items()))
            if misses:
                self.log(f"  regions with no boundary match: {ctx['detail']}")

    def _stage_rainfall(self, codes, opts):
        """Rainfall seasonality, so a schedule can be defended rather than asserted.

        Last, and separate from the other rasters, because it fetches 120 files
        to build one climatology and a failure here should not cost the stages
        that already succeeded.
        """
        months = rainfall.climatology()
        for iso in codes or sorted(boundary_set.owned().filter(admin_level=0).values_list("iso_code", flat=True)):
            with self._run(Source.CHIRPS, f"rainfall_{iso}") as ctx:
                rows = rainfall.load_country(iso, months)
                ctx["rows"] = base.upsert(rows)
                ctx["countries"] = 1

    def _stage_unicef(self, codes, opts):
        """UNICEF's subnational SDMX warehouse.

        Here to reach the places DHS never surveyed. See sources/unicef_sdmx.py
        for why MICS proper is not reachable and this is the closest thing.
        """
        wash = [
            ("improved_water", "Proportion of population using improved drinking water sources"),
            ("improved_sanitation", "Proportion of population using improved sanitation facilities"),
            (
                "water_on_premises",
                "Proportion of population using improved drinking water sources located on premises",
            ),
            ("open_defecation", "Proportion of population practising open defecation"),
        ]
        payload = unicef_sdmx.fetch("WASH_HOUSEHOLD_SUBNAT")
        for measure, indicator in wash:
            with self._run(Source.UNICEF_SDMX, measure) as ctx:
                rows = unicef_sdmx.load("WASH_HOUSEHOLD_SUBNAT", indicator, measure, iso_codes=codes, payload=payload)
                ctx["rows"] = base.upsert(rows)
                ctx["countries"] = len({r.boundary.iso_code for r in rows})

        # Neonatal mortality, at both levels. ADM2 is where this earns its
        # place: nothing else here publishes neonatal mortality below the
        # region.
        payload = unicef_sdmx.fetch("CME_SUBNATIONAL")
        for level in (1, 2):
            with self._run(Source.UNICEF_SDMX, f"nmr_adm{level}") as ctx:
                rows = unicef_sdmx.load(
                    "CME_SUBNATIONAL",
                    "Neonatal mortality rate",
                    "nmr",
                    admin_level=level,
                    iso_codes=codes,
                    payload=payload,
                )
                ctx["rows"] = base.upsert(rows)
                ctx["countries"] = len({r.boundary.iso_code for r in rows})

    def _stage_cea_sources(self, codes, opts):
        """The public sources behind the CEA models' country inputs that no other stage loads.

        UNICEF's global database (each country's DHS, MICS and national survey figures for ORS, zinc, care-seeking and
        exclusive breastfeeding; vitamin A two-dose as reported; WHO/UNICEF rotavirus coverage) and UN IGME / CA CODE
        under-five diarrhoea deaths over UN WPP population. National, every year published; additive and
        independent of every other stage. See sources/unicef_national.py and sources/igme_cod.py.
        """
        groups = (
            (Source.UNICEF_SURVEY, unicef_national.SURVEY),
            (Source.UNICEF_ADMIN, unicef_national.ADMIN),
            (Source.WUENIC, unicef_national.WUENIC),
        )
        for source, measures in groups:
            for measure in measures:
                with self._run(source, measure) as ctx:
                    rows = unicef_national.load(measure, iso_codes=codes)
                    ctx["rows"] = base.upsert(rows)
                    ctx["countries"] = len({r.boundary.iso_code for r in rows})
        with self._run(Source.IGME_COD, igme_cod.MEASURE) as ctx:
            rows = igme_cod.load(iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})

    def _stage_deworming(self, codes, opts):
        """Worms and deworming below the country: WHO ESPEN's STH survey sites, placed on our boundaries by their
        coordinates (prevalence at every level), and its school-age treatment programme by state; WHO's national
        programme-reported pre-school deworming. Additive and independent of every other stage. See
        sources/espen.py and sources/who_pct.py.
        """
        with self._run(Source.ESPEN, "") as ctx:
            rows = espen.load(iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})
        with self._run(Source.WHO_PCT, who_pct.MEASURE) as ctx:
            rows = who_pct.load(iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})

    def _stage_ihme_lbd(self, codes, opts):
        """IHME's Local Burden of Disease estimates, already aggregated on our boundaries (the vendored file in
        effectiveness/data/sources/ihme_lbd; the rasters need a signed-in IHME download the server cannot make).
        Internal testing only. See sources/ihme_lbd.py."""
        with self._run(Source.IHME_LBD, "") as ctx:
            rows = ihme_lbd.load(iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})
            doomed = ihme_lbd.stale(rows, sorted({r.boundary.iso_code for r in rows}))
            IndicatorValue.objects.filter(pk__in=doomed).delete()
            ctx["removed"] = len(doomed)

    def _stage_acute_malnutrition(self, codes, opts):
        """FSNAU's expected acute malnutrition cases in Somalia, from the vendored table, on the OCHA districts and
        regions and the geoBoundaries regions. Additive and independent of every other stage. See sources/fsnau.py."""
        if fsnau.ISO not in codes:
            return
        with self._run(Source.FSNAU, "") as ctx:
            rows, misses = fsnau.load()
            ctx["rows"] = base.upsert(rows)
            ctx["swept"] = base.retract_unmatched(rows)
            ctx["countries"] = len({r.boundary.iso_code for r in rows})
            ctx["detail"] = "; ".join(f"no {kind} boundary: {', '.join(m)}" for kind, m in sorted(misses.items()))
            if misses:
                self.log(f"  {ctx['detail']}")

    def _stage_malaria(self, codes, opts):
        """MAP's modelled surfaces, aggregated onto our own boundaries.

        Last, because it is the only stage that reads rasters rather than an
        API, and because a country that fails here should not cost the survey
        stages that already succeeded.

        Countries run concurrently. Unlike WorldPop there is no daily quota to
        husband — the work is one GetCoverage per layer per country, and the
        time is dominated by the server rendering the subset, so a handful of
        countries in flight is a straight multiplier.
        """
        levels = tuple(int(x) for x in str(opts.get("levels") or "0,1,2").split(","))
        workers = max(1, int(opts.get("workers") or 4))

        with self._run(Source.MAP, f"map_{malaria_atlas.RELEASE}") as ctx:
            written = 0
            done = 0
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(malaria_atlas.load_country, iso, levels=levels): iso for iso in codes}
                for future in as_completed(futures):
                    iso = futures[future]
                    done += 1
                    try:
                        rows = future.result()
                    except Exception as exc:  # noqa: BLE001 — one country must not lose the rest
                        self.log(f"  {iso}: {exc}")
                        continue
                    # Writing happens on this thread: the loaders are pure, and
                    # concurrent upserts on the same table buy nothing here.
                    written += base.upsert(rows)
                    self.log(f"  [{done}/{len(codes)}] {iso}: {len(rows)} values")
            ctx["rows"] = written
            ctx["countries"] = len(codes)

    def _stage_population_raster(self, codes, opts):
        """Population summed from WorldPop's own grid, per country.

        Exists because the hosted statistics service refuses some geometries
        outright — the outstanding ADM2 units come back as errors, not as
        throttling, so no amount of waiting finishes that backfill. The raster
        has those units regardless.

        It is also the only population figure we can check: a country's grid
        summed whole against the same grid summed per boundary. Nigeria loses
        0.09% to cell-centre membership across 37 states.
        """
        levels = tuple(int(x) for x in str(opts.get("levels") or "1,2").split(","))
        workers = max(1, int(opts.get("workers") or 4))
        missing_only = bool(opts.get("missing_only"))

        with self._run(Source.WORLDPOP_RASTER, "pop_total") as ctx:
            written = 0
            done = 0
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(worldpop_raster.load_country, iso, levels=levels, missing_only=missing_only): iso
                    for iso in codes
                }
                for future in as_completed(futures):
                    iso = futures[future]
                    done += 1
                    try:
                        rows = future.result()
                    except Exception as exc:  # noqa: BLE001 — one country must not lose the rest
                        self.log(f"  {iso}: {exc}")
                        continue
                    written += base.upsert(rows)
                    self.log(f"  [{done}/{len(codes)}] {iso}: {len(rows)} values")
            ctx["rows"] = written
            ctx["countries"] = len(codes)

    def _stage_population_agesex(self, codes, opts):
        """The age bands summed from WorldPop's own grids, per country.

        The sibling of ``population_raster``, and it exists for the same reason:
        the hosted statistics service refuses geometries rather than queues
        them, so ``pop_u1``, ``pop_u5`` and ``pop_f_15_49`` stalled at roughly
        half the ADM2 units and no amount of waiting moves them.

        It costs eleven rasters per country against the total's one, so it runs
        after that stage rather than as part of it — the total is the figure
        most of the tool leans on, and it should not wait behind the bands.
        """
        levels = tuple(int(x) for x in str(opts.get("levels") or "1,2").split(","))
        workers = max(1, int(opts.get("workers") or 4))

        with self._run(Source.WORLDPOP_RASTER, "pop_agesex") as ctx:
            written = 0
            done = 0
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(worldpop_agesex.load_country, iso, levels=levels): iso for iso in codes}
                for future in as_completed(futures):
                    iso = futures[future]
                    done += 1
                    try:
                        rows = future.result()
                    except Exception as exc:  # noqa: BLE001 — one country must not lose the rest
                        self.log(f"  {iso}: {exc}")
                        continue
                    written += base.upsert(rows)
                    self.log(f"  [{done}/{len(codes)}] {iso}: {len(rows)} values")
            ctx["rows"] = written
            ctx["countries"] = len(codes)

    def _stage_accessibility(self, codes, opts):
        """Walking time to healthcare, weighted by where the people are.

        Runs after population_raster only by convention — it fetches the
        population grid itself, because the weighting happens per cell and a
        boundary total cannot stand in for it.
        """
        levels = tuple(int(x) for x in str(opts.get("levels") or "0,1,2").split(","))
        workers = max(1, int(opts.get("workers") or 4))

        with self._run(Source.MAP_WORLDPOP, "healthcare_access") as ctx:
            written = 0
            done = 0
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(accessibility.load_country, iso, levels=levels): iso for iso in codes}
                for future in as_completed(futures):
                    iso = futures[future]
                    done += 1
                    try:
                        rows = future.result()
                    except Exception as exc:  # noqa: BLE001 — one country must not lose the rest
                        self.log(f"  {iso}: {exc}")
                        continue
                    written += base.upsert(rows)
                    self.log(f"  [{done}/{len(codes)}] {iso}: {len(rows)} values")
            ctx["rows"] = written
            ctx["countries"] = len(codes)

    def _stage_settlement(self, codes, opts):
        """Rural and urban by DEGURBA, counted over people rather than land.

        The global grid is fetched once and shared: it is 33 MB, and every
        country reads a window out of it rather than its own copy.
        """
        levels = tuple(int(x) for x in str(opts.get("levels") or "0,1,2").split(","))
        workers = max(1, int(opts.get("workers") or 4))

        with self._run(Source.GHSL, "degurba") as ctx:
            written = 0
            done = 0
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(settlement.load_country, iso, levels=levels): iso for iso in codes}
                for future in as_completed(futures):
                    iso = futures[future]
                    done += 1
                    try:
                        rows = future.result()
                    except Exception as exc:  # noqa: BLE001 — one country must not lose the rest
                        self.log(f"  {iso}: {exc}")
                        continue
                    written += base.upsert(rows)
                    self.log(f"  [{done}/{len(codes)}] {iso}: {len(rows)} values")
            ctx["rows"] = written
            ctx["countries"] = len(codes)

    # -- run bookkeeping ---------------------------------------------------

    def _run(self, source: str, indicator: str):
        """Context manager recording one loader execution as an IngestRun.

        Swallows a failure, so one failing source does not abort the whole ingest; the
        failure is on the IngestRun and in the caller's summary.
        """
        load = self

        class _CM:
            def __enter__(self_inner):
                self_inner.run = IngestRun.objects.create(source=source, indicator=indicator)
                self_inner.ctx = {"rows": 0, "countries": 0}
                load.log(f"> {source}/{indicator or 'all'}")
                return self_inner.ctx

            def __exit__(self_inner, exc_type, exc, tb):
                run = self_inner.run
                run.finished_at = timezone.now()
                run.rows_written = self_inner.ctx.get("rows", 0)
                run.detail = self_inner.ctx.get("detail", "") or run.detail
                run.countries = self_inner.ctx.get("countries", 0)
                run.ok = exc is None
                if exc is not None:
                    run.detail = f"{exc_type.__name__}: {exc}"
                    load.log(f"  failed: {exc}")
                else:
                    load.log(f"  {run.rows_written} rows across {run.countries} country(ies)")
                run.save()
                load.runs.append(
                    {
                        "source": source,
                        "indicator": indicator,
                        "ok": run.ok,
                        "rows": run.rows_written,
                        "countries": run.countries,
                        **({"detail": run.detail[:500]} if run.detail else {}),
                    }
                )
                return exc is not None

        return _CM()
