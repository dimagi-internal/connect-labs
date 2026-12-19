"""The place layer: each model's location inputs, from the most local figure Labs holds.

A model's location inputs (``block == "location"`` in its spec) describe the
place it runs in: how many children die of diarrhoea, how many already get ORS.
Each opportunity is valued with the figures for where its visits actually
happened. For every input and every area:

1. The area's own figure, if Labs has one (a district, else its state or
   province). ``indicators.resolve.BulkResolver`` walks up from the area to the
   nearest ancestor that has the measure, and says where it was measured.
2. Else the model's own figure for the country (the spec's ``places``), which is
   what the published per-country results were run at.

The recipes follow the models' own method for a subnational place, as their North
West Nigeria scenario does (connect-cea-models ``build_chc_model.py``): survey
coverage for the zone, and the country's diarrhoea death rate scaled by the
zone's child mortality.

Inputs with no recipe (CHC's rotavirus gain, for example) always take the country
figure and say so. CHC's worm burden is the country's figure moved by the area's
STH prevalence over the country's (WHO ESPEN survey sites), the same recipe.
KC has no location inputs in the model: its risk is 13%
for enrolled small babies in every place. Labs scales that risk to the place (``place_risk.PLACE_RISK``), from the
newborn mortality ``Baselines.newborn_mortality`` returns, wherever a place is valued: Market size, the Workspace and,
since the owner's decision of 2026-12-02 (superseding the 30 Oct 2026 note that KC is not scaled by place), the
delivered-opportunity ranking, where ``for_area`` returns it as the area's ``post_ref``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

from connect_labs.effectiveness import engine, labs_inputs, mortality, place_risk
from connect_labs.labs.admin_boundaries.models import AdminBoundary
from connect_labs.labs.indicators import boundaries as boundary_set
from connect_labs.labs.indicators.models import IndicatorValue, kind_of
from connect_labs.labs.indicators.resolve import BulkResolver, Resolved
from connect_labs.labs.indicators.sources import derive

LEVEL_NAMES = {0: "country", 1: "state or province", 2: "district"}


@dataclass
class Value:
    """One resolved location input, with where it came from."""

    key: str
    value: float
    level: str  # "district", "state or province", "country" (Labs) or "model country figure"
    measured_at: str  # the area's name
    source: str  # e.g. "dhs 2018", "igme_subnational 2021; country rate scaled", "connect-cea-models"
    how: str  # one line: how the number was made
    country_value: float | None  # the model's own figure for the country, to compare
    #: A survey input's figures for the area, for the CEA's survey rules (``labs_inputs.choose``): the survey's, and
    #: its modelled counterpart's (IHME LBD, internal) where Labs holds one for the same area. Percent, as held.
    candidates: list | None = None
    #: The registered steps that made it (``provenance.ASSUMPTIONS`` keys), e.g. ``area_pattern_scaling``.
    assumptions: tuple = ()

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "value": self.value,
            "level": self.level,
            "measured_at": self.measured_at,
            "source": self.source,
            "how": self.how,
            "country_value": self.country_value,
            "assumptions": list(self.assumptions),
        }


def _local(r: Resolved | None) -> Resolved | None:
    """Only a figure measured below the country counts as local.

    At country level the model's own figure wins, so an opportunity with nothing
    more local is valued exactly as the published per-country result is.
    """
    if r is None:
        return None
    b = r.measured_at or r.boundary
    return r if b.admin_level > 0 else None


def _level(r: Resolved) -> tuple[str, str]:
    b = r.measured_at or r.boundary
    return LEVEL_NAMES.get(b.admin_level, f"ADM{b.admin_level}"), b.name


def _se(r: Resolved) -> float | None:
    """Standard error of ln(value) for a resolved figure, from the interval it was published with."""
    return mortality.se_ln(r.ci_low, r.ci_high, (r.extra or {}).get("interval_level", 0.95))


def _src(r: Resolved) -> str:
    return f"{r.source} {r.year}"


def _pct(indicator: str):
    """A survey percentage, as the share the model takes."""

    def recipe(ctx, key):
        r = _local(ctx.get(indicator))
        if r is None:
            return None
        lvl, where = _level(r)
        survey = {
            "value": r.value,
            "year": r.measured_year,
            "source": r.source,
            "release": r.source_ref or _src(r),
            "n": r.sample_unweighted,
            "ci_low": r.ci_low,
            "ci_high": r.ci_high,
        }
        modelled = ctx.modelled(labs_inputs.MODELLED.get(indicator))
        return Value(
            key,
            r.value / 100.0,
            lvl,
            where,
            _src(r),
            f"Labs {indicator}, as a share",
            None,
            candidates=[survey, *([modelled] if modelled else [])],
            assumptions=("area_survey",),
        )

    return recipe


#: Area mortality series, and the national series each is levelled to. IGME's
#: subnational model and DHS "re-levelled" (``dhs_calibrated``) are both expressed
#: relative to IGME's national estimate, so an area's ratio is taken against that.
NATIONAL_FOR = {"igme_subnational": "igme", "dhs_calibrated": "igme", "igme": "igme"}


def _ratio(ctx, indicator: str) -> tuple[float, Resolved] | None:
    """The area's figure over the country's, from the same series, nearest year.

    Two series can disagree by more than the subnational differences being
    measured, so a ratio across series would be noise. None when the area has no
    figure of its own, or no national figure in its series.
    """
    area = _local(ctx.get(indicator))
    if area is None:
        return None
    nat = ctx.country_row(indicator, NATIONAL_FOR.get(area.source, area.source), area.year)
    if nat is None or not nat.value:
        return None
    return area.value / nat.value, area


def _scaled(indicator: str, what: str):
    """The model's country figure x the area's ``indicator`` / the country's, as the models do subnationally.

    This keeps every area on the same footing as the published national result:
    the model's own source and year for the level, the area's survey or model
    estimate only for how it differs from the country.
    """

    def recipe(ctx, key):
        got = _ratio(ctx, indicator)
        country = ctx.country_inputs.get(key)
        if got is None or country is None:
            return None
        ratio, area = got
        lvl, where = _level(area)
        return Value(
            key,
            country * ratio,
            lvl,
            where,
            f"{_src(area)} ({indicator})",
            f"the country's {what} x the area's {indicator} / the country's ({ratio:.2f})",
            None,
            assumptions=("area_pattern_scaling",),
        )

    return recipe


def _child_gap(ctx) -> tuple[float, str] | None:
    """The area's deaths after the first month over the country's: how far to move the country's post-newborn deaths.

    Under-five less newborn mortality, when one source and year gives the area both, against the same gap
    nationally. Else the area's under-five mortality over the country's, which subtracts nothing across sources.
    """
    newborn, child = _local(ctx.get("nmr")), _local(ctx.get("u5mr"))
    if child is None:
        return None
    if newborn is not None and (newborn.source, newborn.year) == (child.source, child.year):
        series = NATIONAL_FOR.get(child.source, child.source)
        nat_newborn, nat_child = (ctx.country_row(m, series, child.year) for m in ("nmr", "u5mr"))
        if nat_newborn and nat_child and nat_newborn.year == nat_child.year:
            here, there = child.value - newborn.value, nat_child.value - nat_newborn.value
            if here > 0 and there > 0:
                return here / there, f"its under-five less newborn mortality / the country's ({here / there:.2f})"
    got = _ratio(ctx, "u5mr")
    return (got[0], f"the area's u5mr / the country's ({got[0]:.2f})") if got else None


def _levelled_newborn(ctx, key):
    """The country's newborn rate x the area's IGME figure levelled as Kangaroo Care's is / the country's current one.

    IGME's subnational figures are benchmarked to the national estimate of their own release, which has since been
    revised. Dividing an area's figure by today's national figure for the same year missed that revision, so a
    country's regions no longer averaged to the country (Angola's by about a third). ``Baselines.level_factor`` scales
    them so they do, and this uses the same factor, so MBW and Kangaroo Care take one newborn rate for an area.
    None when the country cannot be levelled (a unit without its own figure or births): the plain ratio then stands.
    """
    area = _local(ctx.get("nmr"))
    country, level, national = ctx.country_inputs.get(key), ctx.nmr_level, ctx.nmr_national
    if area is None or area.source != "igme_subnational" or None in (country, level, national) or not national:
        return None
    ratio = area.value * level / national
    lvl, where = _level(area)
    return Value(
        key,
        country * ratio,
        lvl,
        where,
        f"{_src(area)} (nmr)",
        f"the country's newborn death rate x the area's nmr, levelled to the country's current IGME figure"
        f" (x{level:.2f}), / the country's ({ratio:.2f})",
        None,
        assumptions=("area_pattern_scaling", "levelled_to_country"),
    )


def _newborn(ctx, key):
    """MBW's newborn rate: the country's x the area's levelled newborn mortality / the country's
    (``_levelled_newborn``); else x the area's newborn, or under-five, mortality / the country's."""
    return (
        _levelled_newborn(ctx, key)
        or _scaled("nmr", "newborn death rate")(ctx, key)
        or _scaled("u5mr", "newborn death rate")(ctx, key)
    )


def _infant(ctx, key):
    """MBW's infant rate: the area's newborn rate plus the country's post-newborn deaths moved by ``_child_gap``.

    The model subtracts the two rates, so they are made as a pair. IGME publishes newborn and under-five mortality
    below the country but not infant mortality; taking the infant rate from a survey instead put it below the newborn
    rate in some regions, and the model then counted negative deaths.
    """
    newborn = _newborn(ctx, "nmr")
    country, country_newborn = ctx.country_inputs.get(key), ctx.country_inputs.get("nmr")
    if newborn is None or country is None or country_newborn is None:
        return None
    gap = _child_gap(ctx)
    ratio, why = gap or (1.0, "no area figure to move them by")
    return Value(
        key,
        newborn.value + (country - country_newborn) * ratio,
        newborn.level,
        newborn.measured_at,
        newborn.source,
        (
            f"the area's newborn death rate + the country's deaths after the first month x {why}"
            if gap
            else f"the area's newborn death rate + the country's deaths after the first month ({why})"
        ),
        None,
        assumptions=(*newborn.assumptions, "area_pattern_scaling"),
    )


RECIPES = {
    "chc": {
        "ors": _pct("ors_coverage"),
        "vas": _pct("vitamin_a_coverage"),
        "dw_cov": _pct("deworming_coverage"),
        # The models' North West Nigeria method: the country's diarrhoea death rate,
        # and its child death rate, scaled by the area's under-five mortality.
        "deaths": _scaled("u5mr", "diarrhoea death rate"),
        "mort659": _scaled("u5mr", "child death rate"),
        # the same recipe for worms: the country's worm burden (GiveWell's) moved by how the area's STH prevalence at
        # WHO ESPEN's survey sites compares with the country's (sources/espen.py)
        "worm": _scaled("sth_prevalence", "worm burden"),
    },
    "mbw": {
        # a pair: the model subtracts them, so both are made from one source's figures for the area
        "nmr": _newborn,
        "imr": _infant,
        "ebf": _pct("exclusive_breastfeeding"),
    },
    "kc": {},
}

#: Every Labs measure a recipe reads, so one BulkResolver load covers them all.
MEASURES = (
    "ors_coverage",
    "vitamin_a_coverage",
    "deworming_coverage",
    "u5mr",
    "nmr",
    "exclusive_breastfeeding",
    "sth_prevalence",
)


#: Every indicator this layer reads from the baseline, so a rebuild of the baseline can be checked against what the
#: sizing needs (``tests/test_baseline_reads.py``: each is registered and policy-governed, and none is read that is not
#: listed). Which loader stage writes each: u5mr, imr, nmr in ``mortality``; the coverage and survey shares in
#: ``child_health``; births and births_wpp in ``births``; conflict_rate in ``conflict``.
MEASURES_READ = (
    "u5mr",
    "imr",
    "nmr",
    "conflict_rate",
    "share_beyond_2h",
    "births",
    "births_wpp",
    "ors_coverage",
    "vitamin_a_coverage",
    "deworming_coverage",
    "exclusive_breastfeeding",
    "tfr",  # births per woman, for MBW's later children by Richmond's rule (choices.later_richmond)
    "sth_prevalence",  # an area's worm pattern, for CHC's worm burden below the country (``deworming`` stage)
)

#: The country-level series ``Baselines`` prefetches for a whole country in one query.
COUNTRY_MEASURES = ("u5mr", "imr", "nmr", "conflict_rate", "share_beyond_2h", "tfr", "sth_prevalence")


@dataclass
class _Row:
    source: str
    year: int
    value: float
    ci_low: float | None = None
    ci_high: float | None = None
    #: The coverage of the published interval; surveys publish 95%, IGME 90% (its loaders say so in ``extra``).
    level: float = 0.95


class Nmr(NamedTuple):
    """A place's neonatal mortality (per 1,000 live births) with how it was made and how sure it is."""

    value: float
    how: str
    #: Standard error of ln(value) from the published interval, None when none was kept.
    se: float | None = None
    #: The part of ``se`` every territory of the country shares (the national estimate's), None for a national figure.
    shared_se: float | None = None
    #: "own" (measured below the country), "ratio" (the country's scaled by the area's under-five mortality)
    #: or "country".
    kind: str = "country"
    #: What the source published, before the territory was levelled to the country's current figure (``kind`` "own"
    #: only).
    published: float | None = None
    #: The factor it was levelled by (1 when it was not).
    level: float = 1.0


#: A level factor further from 1 than this is applied but said to be large: the two releases disagree a lot there.
LARGE_LEVEL = 1.5


class _Ctx:
    """What a recipe sees for one area."""

    def __init__(self, resolver: BulkResolver, boundary: AdminBoundary, country_inputs: dict, country_rows: dict):
        self._resolver, self._boundary = resolver, boundary
        self._modelled: dict = {}
        self.country_inputs = country_inputs
        self._country_rows = country_rows
        # the country's current IGME newborn mortality and the factor that levels its territories to it
        # (``Baselines.level_factor``); set by ``Baselines.for_area``, None where they do not apply
        self.nmr_national: float | None = None
        self.nmr_level: float | None = None

    def get(self, indicator: str) -> Resolved | None:
        try:
            return self._resolver.get(indicator, self._boundary)
        except KeyError:  # a measure this database has not registered yet
            return None

    def modelled(self, code: str | None) -> dict | None:
        """The area's own modelled figure for ``code`` (IHME LBD, internal testing only), as a candidate."""
        got = (self._modelled or {}).get((self._boundary.pk, code)) if code else None
        return dict(got) if got else None

    def country_row(self, indicator: str, source: str, year: int):
        rows = [r for r in self._country_rows.get(indicator, ()) if r.source == source]
        # Nearest year to the area's, so a ratio compares like with like.
        if not rows:
            return None
        return min(rows, key=lambda r: (abs(r.year - year), -r.year))


class Baselines:
    """Resolve location inputs for many areas of one or more countries, in a bounded number of queries."""

    def __init__(self, boundaries: list[AdminBoundary], countries=()):
        """``countries``: alpha-3 codes whose national series to load even with no boundary of theirs (a delivery
        valued at its country's figures still needs the country's newborn mortality for ``place_risk``)."""
        self._resolver = BulkResolver(boundaries) if boundaries else None
        self._isos = sorted({b.iso_code for b in boundaries})
        self._births_audit: dict[str, dict] | None = None
        self._levels: dict[str, float | None] = {}
        self._country_rows: dict[str, dict[str, list]] = {}
        #: each area's own modelled figures (IHME LBD, internal), candidates beside its survey's
        self._modelled: dict[tuple[int, str], dict] = {}
        if boundaries:
            for bid, ind, src, year, value, low, high, ref in IndicatorValue.objects.filter(
                boundary_id__in=[b.pk for b in boundaries], indicator__in=tuple(labs_inputs.MODELLED.values())
            ).values_list("boundary_id", "indicator", "source", "year", "value", "ci_low", "ci_high", "source_ref"):
                self._modelled[(bid, ind)] = {
                    "value": value,
                    "year": year,
                    "source": src,
                    "release": ref or f"{src} {year}",
                    "ci_low": low,
                    "ci_high": high,
                    "modelled": True,
                }
        isos = {b.iso_code for b in boundaries} | {c for c in countries if c}
        if not isos:  # the models' country figures only: no database needed
            return
        # Only the numbers: a boundary row carries its whole geometry, and a country's
        # mortality series is ~35 years x 3 measures (loading the boundary with each
        # row ran a production task out of memory, 2026-11-09).
        adm0 = boundary_set.owned().filter(iso_code__in=isos, admin_level=0).values("pk")
        for iso, ind, src, year, value, low, high, extra in IndicatorValue.objects.filter(
            boundary__in=adm0, indicator__in=COUNTRY_MEASURES
        ).values_list("iso_code", "indicator", "source", "year", "value", "ci_low", "ci_high", "extra"):
            self._country_rows.setdefault(iso, {}).setdefault(ind, []).append(
                _Row(src, year, value, low, high, (extra or {}).get("interval_level", 0.95))
            )

    def for_area(self, model: str, iso3: str, boundary: AdminBoundary | None) -> dict[str, Value]:
        """Every location input of ``model`` for one area (or the country, when ``boundary`` is None)."""
        place = engine.country(model, iso3) or {"inputs": {}}
        country_inputs = place["inputs"]
        out: dict[str, Value] = {}
        ctx = (
            _Ctx(self._resolver, boundary, country_inputs, self._country_rows.get(iso3, {}))
            if (boundary is not None and self._resolver is not None)
            else None
        )
        if ctx is not None:
            ctx._modelled = self._modelled
        if ctx is not None and model == "mbw":
            national = self._national_nmr(iso3)
            ctx.nmr_national, ctx.nmr_level = national, self.level_factor(iso3, national)
        for key in engine.location_keys(model):
            country = country_inputs.get(key)
            v = None
            recipe = RECIPES.get(model, {}).get(key)
            if ctx is not None and recipe is not None:
                v = recipe(ctx, key)
            if v is None:
                v = Value(
                    key,
                    country if country is not None else engine.defaults(model)[key],
                    "model country figure" if country is not None else "model default",
                    place.get("name") or iso3,
                    "connect-cea-models",
                    (
                        "the model's figure for the country"
                        if recipe is not None
                        else "the model's figure for the country (Labs has no area figure for this input)"
                    ),
                    None,
                    assumptions=("country_figure",),
                )
            v.country_value = country
            out[key] = v
        risk = place_risk.PLACE_RISK.get(model)
        if risk is not None and risk.measure == "nmr" and risk.input not in out:
            v = self._place_risk(model, risk, iso3, boundary, place.get("name") or iso3)
            if v is not None:
                out[risk.input] = v
        return out

    def _place_risk(self, model, risk, iso3: str, boundary: AdminBoundary | None, country_name: str) -> Value | None:
        """The model's risk input scaled to the area's newborn mortality (``place_risk``), or None when Labs holds no
        newborn mortality for the area or its country: the model's own risk then stands, as it always did."""
        nmr = self.newborn_mortality(iso3, boundary)
        if nmr is None:
            return None
        default = engine.defaults(model)[risk.input]
        national = self.newborn_mortality(iso3, None) if boundary is not None else nmr
        local = boundary is not None and nmr.kind in ("own", "ratio")
        ref = place_risk.reference(model, iso3)
        return Value(
            risk.input,
            place_risk.scaled(model, default, nmr.value, iso3),
            LEVEL_NAMES.get(boundary.admin_level, f"ADM{boundary.admin_level}") if local else "country",
            boundary.name if local else country_name,
            f"newborn mortality {nmr.value:.1f} per 1,000",
            f"the model's {default:.3g} x the {risk.label} here / {ref:.1f} ({nmr.how})",
            place_risk.scaled(model, default, national.value, iso3) if national else None,
        )

    def births_check(self, iso3: str) -> dict | None:
        """Our births for a country beside the UN's (``derive.births_audit``): ``{ratio, ours, wpp, off}``, or None
        when either is missing. ``off`` says the country is more than the audit's tolerance from the UN figure."""
        if self._births_audit is None:
            self._births_audit = {a["iso"]: a for a in derive.births_audit(self._isos)} if self._isos else {}
        return self._births_audit.get(iso3)

    def level_factor(self, iso3: str, national: float | None) -> float | None:
        """The factor that makes a country's territories average (births-weighted) to its current national figure.

        IGME's subnational estimates are benchmarked to the national estimate of their own release, which is later
        revised: Zimbabwe's current national series says 33.7 while the provinces' last model averages about 23. The
        national figure is the better-constrained quantity and the territories give the pattern around it, so each
        territory is scaled by ``national / weighted mean``, and a territory-grain plan then adds up to the same
        country as the country grain. It needs EVERY admin-1 unit of the country (a partial selection would level to
        the wrong mean), each with its own figure and births; otherwise None: a country is never levelled on part of
        its territories.
        """
        if national is None:
            return None
        if iso3 not in self._levels:
            self._levels[iso3] = self._compute_level(iso3, national)
        return self._levels[iso3]

    def _compute_level(self, iso3: str, national: float) -> float | None:
        units = list(boundary_set.owned().filter(iso_code=iso3, admin_level=1).defer("geometry"))
        if len(units) < 2:
            return None
        resolver = BulkResolver(units)
        total = weighted = 0.0
        for b in units:
            try:
                nmr, births = resolver.get("nmr", b), resolver.get("births", b)
            except KeyError:
                return None
            nmr = _local(nmr)
            if nmr is None or nmr.source != "igme_subnational" or not births or births.value <= 0:
                return None
            total += births.value
            weighted += births.value * nmr.value
        return national / (weighted / total) if total and weighted else None

    def place_figure(self, indicator: str, iso3: str, boundary: AdminBoundary | None) -> tuple[float, str] | None:
        """One baseline figure for a place (a ceiling's, ``scenario.CAPS``) and where it came from.

        A territory's own figure, or the country's for ``boundary`` None. None when Labs holds none (a place a source
        was not loaded for): never a zero, because nothing then says the place is quiet, or near.
        """
        if boundary is not None and self._resolver is not None:
            ctx = _Ctx(self._resolver, boundary, {}, self._country_rows.get(iso3, {}))
            own = _local(ctx.get(indicator))
            return (own.value, f"{_level(own)[1]}, {_src(own)}") if own else None
        rows = self._country_rows.get(iso3, {}).get(indicator, [])
        latest = max(rows, key=lambda r: r.year) if rows else None
        return (latest.value, f"the country's, {latest.source} {latest.year}") if latest else None

    def _latest_nmr(self, iso3: str):
        """The country's most recent IGME newborn mortality row (any source if it has no IGME one), or None."""
        rows = self._country_rows.get(iso3, {}).get("nmr", [])
        igme = [r for r in rows if r.source == "igme"] or rows
        return max(igme, key=lambda r: r.year) if igme else None

    def _national_nmr(self, iso3: str) -> float | None:
        """The country's newborn mortality, the published model's where it holds one (``place_risk.national_nmr``)."""
        latest = self._latest_nmr(iso3)
        return place_risk.national_nmr(iso3, latest.value if latest else None, from_store=True)

    def newborn_mortality(self, iso3: str, boundary: AdminBoundary | None) -> Nmr | None:
        """Neonatal deaths per 1,000 live births for a place, how the figure was made, and how sure it is. None when
        there is none.

        The place's own figure when Labs has one below the country; else the country's IGME figure scaled by how the
        place's under-five mortality compares with the country's (the models' own recipe for a subnational place, as
        ``RECIPES["mbw"]["nmr"]`` does); else the country's. ``boundary`` is None for the country as a whole. The
        uncertainty is what the published interval says (``mortality.se_ln``), None where Labs kept none.
        """
        latest = self._latest_nmr(iso3)
        national = self._national_nmr(iso3)
        national_se = mortality.se_ln(latest.ci_low, latest.ci_high, latest.level) if latest else None
        if boundary is not None and self._resolver is not None:
            ctx = _Ctx(self._resolver, boundary, {}, self._country_rows.get(iso3, {}))
            own = _local(ctx.get("nmr"))
            if own is not None:
                lvl, where = _level(own)
                factor = self.level_factor(iso3, national) if own.source == "igme_subnational" else None
                how = f"{where} ({lvl}), {_src(own)}"
                if factor is not None:
                    how += f", levelled to the country's current IGME figure (x{factor:.2f})"
                    if not 1 / LARGE_LEVEL <= factor <= LARGE_LEVEL:
                        how += ": a large adjustment, the subnational and national releases disagree a lot here"
                return Nmr(
                    own.value * (factor or 1.0),
                    how,
                    _se(own),
                    national_se,
                    "own",
                    own.value if factor else None,
                    factor or 1.0,
                )
            got = _ratio(ctx, "u5mr") if national is not None else None
            if got is not None:
                ratio, area = got
                return Nmr(
                    national * ratio,
                    f"the country's x the area's under-five mortality / the country's ({ratio:.2f})",
                    mortality.combine(_se(area), national_se),
                    national_se,
                    "ratio",
                )
        return Nmr(national, "the country's IGME estimate", national_se) if national is not None else None


#: How long Labs' national coverage figures are kept (keyed by the data version: a load or a deploy re-reads them).
LABS_NATIONAL_TTL = 6 * 60 * 60


def labs_national() -> dict[str, dict[str, dict]]:
    """Labs' newest national figure for every indicator a model's place input reads (``labs_inputs.INDICATORS``), by
    country: ``{iso3: {indicator: {"value" (as stored), "year", "source", "release", "survey_id", "url"}}}``.

    The newest year wins across every source that holds the indicator (the DHS Program's ``dhs_national`` and UNICEF's
    ``unicef_survey`` together, so a newer MICS beats an older DHS); at the same year the DHS Program's own country
    figure is preferred. A mortality rate is read from UN IGME only (``labs_inputs.ONLY_FROM``). Rotavirus coverage
    also carries ``first_year``, the first year WUENIC has any coverage (when the vaccine came in). Read once per data
    version (one query over the ADM0 rows), so every sizing, page and tool shares it."""
    from django.core.cache import cache

    from connect_labs.effectiveness import labs_inputs
    from connect_labs.labs.indicators import response_cache

    key = f"cea:labs_national:v3:{response_cache.data_version()}"
    got = cache.get(key)
    if got is not None:
        return got
    rows = IndicatorValue.objects.filter(admin_level=0, indicator__in=labs_inputs.INDICATORS).values_list(
        "iso_code",
        "indicator",
        "source",
        "year",
        "value",
        "source_ref",
        "source_url",
        "extra",
        "ci_low",
        "ci_high",
        "sample_size",
        "estimate_kind",
    )
    out: dict[str, dict[str, dict]] = {}
    first: dict[tuple[str, str], int] = {}
    #: every survey figure of a survey input, for the rules that choose among them (``labs_inputs.choose``)
    cands: dict[tuple[str, str], list[dict]] = {}
    survey = {m.indicator for by in labs_inputs.MAPPED.values() for m in by.values()}
    #: a modelled counterpart (IHME LBD, internal) is filed as a candidate of the survey indicator it estimates
    counterpart_of = {v: k for k, v in labs_inputs.MODELLED.items()}
    for iso, ind, src, year, value, ref, url, extra, lo, hi, n_held, kind_held in rows:
        if value is None:
            continue
        only = labs_inputs.ONLY_FROM.get(ind)
        if only and src not in only:
            continue
        iso = (iso or "").upper()
        if value > 0:
            first[(iso, ind)] = min(first.get((iso, ind), int(year)), int(year))
        if ind in counterpart_of:
            cands.setdefault(((iso or "").upper(), counterpart_of[ind]), []).append(
                {
                    "value": float(value),
                    "year": int(year),
                    "source": src,
                    "release": ref or f"{src} {year}",
                    "ci_low": lo,
                    "ci_high": hi,
                    "kind": kind_of(src, kind_held),
                    "modelled": True,
                }
            )
            continue
        if ind in survey:
            ex = extra or {}
            cands.setdefault((iso, ind), []).append(
                {
                    "value": float(value),
                    "year": int(year),
                    "source": src,
                    "release": ref or f"{src} {year}",
                    "survey": ex.get("survey"),
                    "survey_id": ex.get("survey_id"),
                    "url": url or None,
                    "ci_low": lo,
                    "ci_high": hi,
                    "n": n_held or ex.get("sample_unweighted") or ex.get("sample_weighted"),
                    "kind": kind_of(src, kind_held),
                    "modelled": kind_of(src, kind_held) == "modelled",
                }
            )
        rank = (int(year), src == "dhs_national")
        held = out.setdefault(iso, {}).get(ind)
        if held is not None and held["_rank"] >= rank:
            continue
        out[iso][ind] = {
            "_rank": rank,
            "value": float(value),
            "year": int(year),
            "source": src,
            "release": ref or f"{src} {year}",
            "survey_id": (extra or {}).get("survey_id"),
            "url": url or None,
        }
    for iso, by in out.items():
        for ind, v in by.items():
            v.pop("_rank", None)
            if ind in labs_inputs.FIRST_YEAR_OF:
                v["first_year"] = first.get((iso, ind))
            if (iso, ind) in cands:
                v["candidates"] = cands[(iso, ind)]
    cache.set(key, out, LABS_NATIONAL_TTL)
    return out


def national_series(iso3: str, measure: str, source: str = "igme") -> tuple[tuple[int, float], ...]:
    """One source's national series for a measure, oldest first, as ``((year, value), ...)``: what the baseline
    method's ``projected`` reads a trend from (``sources.project``). Empty where Labs holds none."""
    rows = (
        IndicatorValue.objects.filter(source=source, indicator=measure, admin_level=0, iso_code=(iso3 or "").upper())
        .order_by("year")
        .values_list("year", "value")
    )
    return tuple((int(y), float(v)) for y, v in rows)
