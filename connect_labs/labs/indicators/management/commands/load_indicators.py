"""Ingest indicators from their sources.

Order matters: mortality before population before births, because births are
derived from the two. Running a single stage is fine — the derive stage simply
finds fewer inputs and says so.

    python manage.py load_indicators                    # everything, all of Africa
    python manage.py load_indicators --stage mortality
    python manage.py load_indicators --iso NGA,KEN
    python manage.py load_indicators --stage population --iso NGA
    python manage.py load_indicators --stage mortality --measure nmr   # one series only
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from connect_labs.labs.indicators import boundaries as boundary_set
from connect_labs.labs.indicators import policy, stages
from connect_labs.labs.indicators.africa import ISO_CODES
from connect_labs.labs.indicators.models import IndicatorValue, IngestRun, Source
from connect_labs.labs.indicators.sources import (
    accessibility,
    base,
    calibrate,
    derive,
    dhs,
    gsap,
    hapi,
    igme,
    igme_subnational,
    malaria_atlas,
    rainfall,
    settlement,
    ucdp,
    unicef_lbw,
    unicef_sdmx,
    worldbank,
    worldpop,
    worldpop_agesex,
    worldpop_raster,
    wpp,
)

STAGES = stages.NAMES  # the order and the reasons live in labs/indicators/stages.py


class Command(BaseCommand):
    help = "Load targeting indicators from DHS, UN IGME, WorldPop, and derivations"

    def add_arguments(self, parser):
        parser.add_argument(
            "--iso",
            help="Comma-separated ISO-3 codes; default is all of Africa (name IND,PAK for the countries beyond it)",
        )
        parser.add_argument(
            "--stage",
            choices=STAGES,
            help="Run one stage only; default runs all four in dependency order",
        )
        parser.add_argument(
            "--workers",
            type=int,
            default=worldpop.MAX_WORKERS,
            help="Concurrent WorldPop requests; more is not faster (see worldpop.MAX_WORKERS)",
        )
        parser.add_argument("--limit", type=int, help="Cap boundaries in the population stage (for a quick trial run)")
        parser.add_argument(
            "--missing-only",
            action="store_true",
            help="Population stage: fetch only boundaries that have no population yet",
        )
        parser.add_argument(
            "--levels",
            help=(
                "Comma-separated admin levels. WorldPop defaults to 1; MAP, which has no "
                "quota to husband, defaults to every level. "
                "Level 2 is 1,518 more boundaries against a daily quota, so it is opt-in"
            ),
        )
        parser.add_argument(
            "--source",
            choices=("hapi", "worldpop"),
            help="Population stage: run just one source; default runs HAPI then WorldPop",
        )
        parser.add_argument(
            "--measure",
            choices=("u5mr", "imr", "nmr"),
            help=(
                "Mortality stage: load just this measure's NATIONAL series (DHS and "
                "IGME), so adding one does not re-fetch every other mortality source. "
                "Skips IGME's small-area model, which only runs on a full stage"
            ),
        )

    def handle(self, *args, **opts):
        # The targeting page caches its answers per version of the data; this
        # command may rewrite rows in place, so it starts a new version.
        from connect_labs.labs.indicators import response_cache

        try:
            return self._handle(*args, **opts)
        finally:
            response_cache.invalidate()

    def _handle(self, *args, **opts):
        codes = (
            [c.strip().upper() for c in opts["iso"].split(",") if c.strip()] if opts.get("iso") else list(ISO_CODES)
        )
        stages = [opts["stage"]] if opts.get("stage") else list(STAGES)

        if not boundary_set.owned().filter(iso_code__in=codes, admin_level=1).exists():
            self.stdout.write(
                self.style.ERROR(
                    "No ADM1 boundaries for the requested countries. " "Run `manage.py load_africa_boundaries` first."
                )
            )
            return

        for stage in stages:
            getattr(self, f"_stage_{stage}")(codes, opts)

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("Done. Recent runs:"))
        for run in IngestRun.objects.all()[:6]:
            self.stdout.write(f"  {run}")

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
                ctx["countries"] = len({r.boundary.iso_code for r in rows})

    def _stage_fertility(self, codes, opts):
        with self._run(Source.DHS, "tfr") as ctx:
            rows = dhs.load("tfr", iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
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
            raise CommandError(f"--levels must be 1 and/or 2, got {opts['levels']!r}")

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
            self.stdout.write(f"  skipping {before - len(boundaries)} boundaries already loaded")

        if opts.get("limit"):
            boundaries = boundaries[: opts["limit"]]

        if not boundaries:
            self.stdout.write("  nothing to fetch")
            return

        self.stdout.write(
            f"WorldPop: {len(boundaries)} boundaries, {opts['workers']} workers. "
            "Each is a hosted zonal-stats task; expect several seconds apiece."
        )
        started = time.time()

        def progress(done, total, boundary, n_rows):
            if done % 25 == 0 or done == total:
                rate = done / max(time.time() - started, 1e-6)
                left = (total - done) / rate if rate else 0
                self.stdout.write(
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
                self.stdout.write(self.style.WARNING(f"  {len(failures)} boundaries returned no population"))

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
                self.stdout.write(f"  swept {ctx['swept']} {indicator} rows the derivation no longer produces")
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
            self.stdout.write(
                "  births vs UN WPP, countries more than "
                f"{derive.BIRTHS_TOLERANCE:.0%} apart: "
                + ", ".join(f"{a['iso']} {a['ratio']:.2f}x" for a in sorted(off, key=lambda a: a["iso"]))
            )

        div = derive.births_divergence(iso_codes=codes)
        if div:
            wide = sum(1 for d in div.values() if d > 0.25)
            self.stdout.write(f"  births cross-check: {wide} of {len(div)} regions disagree by >25%")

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
            self.stdout.write(f"  regional proxy (no national estimate): {', '.join(regional) or 'none'}")

        with self._run(Source.DHS, "facility_delivery") as ctx:
            rows = dhs.load("facility_delivery", iso_codes=codes)
            ctx["rows"] = base.upsert(rows)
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
                self.stdout.write(f"  regions with no boundary match: {ctx['detail']}")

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
                        self.stdout.write(self.style.WARNING(f"  {iso}: {exc}"))
                        continue
                    # Writing happens on this thread: the loaders are pure, and
                    # concurrent upserts on the same table buy nothing here.
                    written += base.upsert(rows)
                    self.stdout.write(f"  [{done}/{len(codes)}] {iso}: {len(rows)} values")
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
                        self.stdout.write(self.style.WARNING(f"  {iso}: {exc}"))
                        continue
                    written += base.upsert(rows)
                    self.stdout.write(f"  [{done}/{len(codes)}] {iso}: {len(rows)} values")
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
                        self.stdout.write(self.style.WARNING(f"  {iso}: {exc}"))
                        continue
                    written += base.upsert(rows)
                    self.stdout.write(f"  [{done}/{len(codes)}] {iso}: {len(rows)} values")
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
                        self.stdout.write(self.style.WARNING(f"  {iso}: {exc}"))
                        continue
                    written += base.upsert(rows)
                    self.stdout.write(f"  [{done}/{len(codes)}] {iso}: {len(rows)} values")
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
                        self.stdout.write(self.style.WARNING(f"  {iso}: {exc}"))
                        continue
                    written += base.upsert(rows)
                    self.stdout.write(f"  [{done}/{len(codes)}] {iso}: {len(rows)} values")
            ctx["rows"] = written
            ctx["countries"] = len(codes)

    # -- run bookkeeping ---------------------------------------------------

    class _RunContext(dict):
        pass

    def _run(self, source: str, indicator: str):
        """Context manager recording one loader execution as an IngestRun."""
        stdout, style = self.stdout, self.style

        class _CM:
            def __enter__(self_inner):
                self_inner.run = IngestRun.objects.create(source=source, indicator=indicator)
                self_inner.ctx = Command._RunContext(rows=0, countries=0)
                stdout.write(f"\n> {source}/{indicator or 'all'}")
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
                    stdout.write(style.ERROR(f"  failed: {exc}"))
                else:
                    stdout.write(style.SUCCESS(f"  {run.rows_written} rows across {run.countries} country(ies)"))
                run.save()
                # Swallow so one failing source does not abort the whole ingest.
                return exc is not None

        return _CM()
