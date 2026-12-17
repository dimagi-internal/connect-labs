"""People per place in the places the baseline selects: the count every market is sized from.

Market size (the page and the ``cea_market_size`` tool) asks the baseline one question, *which places*, and needs back
how many people each model serves in each place (children under 5 for CHC, low-birthweight births for KC, births for
MBW), and how risky each place is (newborn mortality, for the models whose risk scales to the place). This module is
that seam: it reads the baseline through its public ``Question`` and hands the pure sizing code (``market``) plain
dictionaries.

A place is a country or, at the ``territory`` grain, a state or province: the same selection, one entry per region.
"""

from __future__ import annotations

import dataclasses
import hashlib
from types import SimpleNamespace

from django.core.cache import cache

from connect_labs.effectiveness import engine, market, mortality
from connect_labs.effectiveness.baseline import Baselines
from connect_labs.effectiveness.scenario import CAPS, EVERYWHERE, Scenario
from connect_labs.labs.indicators import boundaries as boundary_set
from connect_labs.labs.indicators import measures, response_cache
from connect_labs.labs.indicators.africa import ISO_CODES, name_for
from connect_labs.labs.indicators.query import Question, float_param, indicator_param

#: The burden indicators the market page offers for choosing places (higher means more need).
TARGET_INDICATORS = ("u5mr", "nmr", "diarrhoea_prevalence")
#: "Everywhere with data" (``scenario.EVERYWHERE``): the indicator that has values in the most countries, with no
#: threshold, so the market is every place the baseline can count people in rather than only the highest-burden ones.
EVERYWHERE_INDICATOR = "diarrhoea_prevalence"
#: How "everywhere" sizes a country its indicator cannot place (no survey there: Somalia, South Sudan): from the
#: counts of its regions, at country level, by the national method that has a figure for nearly every country. Any
#: under-five mortality clears 0, so this picks the country whole; the indicator itself is never used for the sizing.
NATIONAL_FALLBACK_INDICATOR, NATIONAL_FALLBACK_METHOD = "u5mr", "national_igme"
#: ``sized_at``/``sized_by`` of a region its country's survey has no figure for (``size_unsurveyed``).
UNSURVEYED, COUNTRY_FIGURES = "unsurveyed_region", "country_figures"


def question_for(scenario: Scenario) -> tuple[Question, bool]:
    """The baseline question a scenario's places ask, and whether it means everywhere (``indicator=all``).

    The baseline reads a question from ``request.GET``; a scenario hands it the same keys, so there is one reader."""
    ask = SimpleNamespace(GET=scenario.place_params())
    if scenario.places.everywhere:
        return Question.from_request(ask, indicator=EVERYWHERE_INDICATOR, threshold=0.0), True
    indicator = indicator_param(ask)
    threshold = float_param(ask, "threshold", measures.get(indicator).threshold_default)
    return Question.from_request(ask, indicator=indicator, threshold=threshold), False


def indicator_choices() -> list[dict]:
    """What a page offers for choosing places: everywhere, then each burden indicator with its usual threshold."""
    return [{"key": EVERYWHERE, "label": "Everywhere with data", "threshold": None}] + [
        {"key": k, "label": measures.get(k).label, "threshold": measures.get(k).threshold_default}
        for k in TARGET_INDICATORS
        if k in measures.MEASURES
    ]


def africa_total() -> int:
    return len(ISO_CODES)


def describe(question: Question, found: dict, everywhere: bool) -> dict:
    """How the places were chosen and what came back, for a page to say beside the numbers."""
    return {
        "indicator": question.indicator,
        "indicator_label": measures.get(question.indicator).label,
        "threshold": question.threshold,
        "method": found["method"],
        "grain": found["grain"],
        "places": len(found["places"]),
        "countries": len({p["iso3"] for p in found["places"].values()}),
        "africa_total": africa_total(),
        "everywhere": everywhere,
        "regions": found["regions"],
        "unsupported": found["unsupported"],
        "not_sized": found.get("not_sized", []),
        "sized_nationally": found.get("sized_nationally", []),
        "without_survey": found.get("without_survey", []),
    }


#: Why a requested country is not in the market, by kind; ``below_threshold`` is the one that is not a lack of data.
NOT_SIZED_REASONS = {
    "out_of_scope": "outside Labs' country scope: Labs holds no boundaries or counts for it",
    "unknown_code": "not a country code Labs knows",
    "no_boundaries": "Labs holds no boundaries for it, so there is nothing to count people in",
    "no_counts": "no population or birth counts for its regions",
    "no_national_estimate": "no figure to place it by, and no national under-five mortality to size it whole",
    "no_indicator_data": "no figure for the indicator by this method, so it cannot be judged against the threshold",
    "no_level": "no boundaries at the admin level asked for",
    "below_threshold": "none of its places clears the threshold",
}


def not_sized_entry(iso3: str, name: str, why: str) -> dict:
    return {"iso3": iso3, "name": name, "why": why, "reason": NOT_SIZED_REASONS[why]}


def with_requested(selection: dict, requested, asked=()) -> dict:
    """``describe``'s answer with the requested countries the baseline never saw (``asked`` is what it was asked:
    the question keeps only the countries Labs answers for): outside Labs' scope, or not a country code at all. Every
    requested country not sized is then named with why (connect-labs#3371); ``unsupported`` stays the names of those
    that lack data, as it always was."""
    from connect_labs.microplans.core import iso as iso_names

    skip = {c.upper() for c in asked} | {e["iso3"] for e in selection.get("not_sized", [])}
    extra = []
    for code in dict.fromkeys(c.upper() for c in requested or ()):
        if code in skip:
            continue
        name = iso_names.country_name(code)
        extra.append(not_sized_entry(code, name or code, "out_of_scope" if name else "unknown_code"))
    if not extra:
        return selection
    return {
        **selection,
        "not_sized": [*selection.get("not_sized", []), *extra],
        "unsupported": [*selection.get("unsupported", []), *(e["name"] for e in extra)],
    }


def group_selection(selection, grain: str = "country") -> dict:
    """A baseline selection as people per place, for every model's count, with what it could not count.

    At the ``country`` grain a place is a country and its regions are added together; at ``territory`` each region is
    a place. ``partial`` names the counts a place is missing for some of its areas, so its total is a floor.
    ``boundaries`` (territory grain only, dropped before the answer is kept) are the regions' own boundaries.
    """
    places: dict[str, dict] = {}
    boundaries: dict[str, object] = {}
    for area in selection.areas:
        key = str(area.boundary.pk) if grain == "territory" else area.iso_code
        c = places.setdefault(
            key,
            {
                "name": area.name if grain == "territory" else area.country_name,
                "country": area.country_name,
                "iso3": area.iso_code,
                "counts": {},
                "partial": set(),
                "proxied": set(),
            },
        )
        if grain == "territory":
            boundaries[key] = area.boundary
            rate = (getattr(area, "values", None) or {}).get(getattr(selection, "indicator", None))
            if rate is not None:  # what the place was chosen on, to show beside the threshold
                c["chosen_on"] = rate.value
        for m in market.count_measures():
            v = area.counts.get(m)
            if v is None:
                c["partial"].add(m)
            else:
                c["counts"][m] = c["counts"].get(m, 0) + v
            if area.regional_proxy_units.get(m):  # the count rests on a regional rate, not the country's own
                c["proxied"].add(m)
    return {
        "places": {
            k: {**c, "partial": sorted(c["partial"]), "proxied": sorted(c["proxied"])} for k, c in places.items()
        },
        "boundaries": boundaries,
        "regions": selection.unit_count,
        "unsupported": selection.countries_unsupported,
        "method": selection.method,
        "grain": grain,
    }


def attach_risk(found: dict) -> dict:
    """Put each place's own figures on it, for the models whose answer depends on the place.

    ``measures``: the place's newborn mortality, and the country's beside it (so a figure far from its country's can be
    flagged and ``trust`` has something to pull toward). A country's is the country's own estimate; a territory's is
    its own figure where Labs has one, else the country's scaled by how the territory's under-five mortality compares
    (``Baselines.newborn_mortality``). A place with no figure is left without one and is sized at the model's own risk.

    ``inputs`` (territories only): for each model, the place inputs the baseline holds for the territory itself, by the
    same recipes Implementations value a delivery with (``Baselines.for_area``): survey coverage for the territory, the
    country's death rates scaled by its mortality. An input with nothing local is left out, so the model's country
    figure stands.
    """
    isos = sorted({p["iso3"] for p in found["places"].values()})
    if not isos:
        return found
    territory = found["grain"] == "territory"
    if territory:
        # a country sized whole (``sized_at: country``) has no region: it takes its country's figures
        baselines = Baselines([b for b in found["boundaries"].values() if b is not None], countries=isos)
    else:
        baselines = Baselines(list(boundary_set.owned().filter(iso_code__in=isos, admin_level=0)))
    country = {iso: baselines.newborn_mortality(iso, None) for iso in isos}
    got = {
        key: baselines.newborn_mortality(p["iso3"], found["boundaries"].get(key)) for key, p in found["places"].items()
    }
    shrunk = _shrink_by_country(*_with_peers(found, got)) if territory else {}
    for key, p in found["places"].items():
        boundary = found["boundaries"].get(key)
        n, est = got[key], shrunk.get(key)
        p["measures"], p["measures_how"] = {}, {}
        # what the figure is worth: its standard error on the log scale (after any shrinkage) and the part shared
        p["measures_se"], p["measures_shared_se"], p["measures_raw"] = {}, {}, {}
        if n:
            p["measures"]["nmr"] = est.value if est else n.value
            pulled = " (pulled toward the country's figure)" if est and est.shrunk else ""
            p["measures_how"]["nmr"] = n.how + pulled
            if est and est.se or n.se:
                p["measures_se"]["nmr"] = est.se if est else n.se
            if n.shared_se:
                p["measures_shared_se"]["nmr"] = n.shared_se
            if est and est.shrunk:
                p["measures_raw"]["nmr"] = n.published or n.value
        if country[p["iso3"]]:
            p["measures"]["nmr_country"] = country[p["iso3"]].value
        births = baselines.births_check(p["iso3"])
        if births:
            p["births_off"] = births["off"]
            p["measures"]["births_vs_wpp"] = births["ratio"]
            p["measures_how"][
                "births_vs_wpp"
            ] = f"our births {births['ours']:,.0f} against the UN's {births['wpp']:,.0f} ({births['year']})"
        for cap in CAPS:  # the figures a plan can be held to a ceiling on
            got_figure = baselines.place_figure(cap.indicator, p["iso3"], boundary)
            if got_figure:
                p["measures"][cap.field], p["measures_how"][cap.field] = got_figure
        # births per woman, for MBW's later children by Richmond's rule (``choices.later_richmond``)
        # (a territory with none of its own takes its country's: fertility varies less within a country than mortality)
        tfr = baselines.place_figure("tfr", p["iso3"], boundary) or (
            baselines.place_figure("tfr", p["iso3"], None) if boundary is not None else None
        )
        if tfr:
            p["measures"]["tfr"], p["measures_how"]["tfr"] = tfr
        if territory:
            local = {}
            for model in engine.MODELS:
                values = baselines.for_area(model, p["iso3"], boundary)
                # a place's risk input is scaled by ``market.size`` from ``measures`` (``place_risk``), with
                # ``trust``; taking ``for_area``'s already-scaled one as well would scale it twice
                risk = market.PLACE_RISK.get(model)
                own = {
                    k: v.value
                    for k, v in values.items()
                    if v.level not in LABS_NOT_LOCAL and not (risk is not None and k == risk.input)
                }
                if own:
                    local[model] = own
            p["inputs"] = local
    return found


#: Where a ``Baselines`` value says it came from when it is the model's own figure, not the place's: nothing local.
LABS_NOT_LOCAL = ("model country figure", "model default")


def _with_peers(found: dict, got: dict) -> tuple[dict, dict]:
    """``found``'s places and their figures with every other region of the same countries and level added.

    A territory is pulled toward its country's typical value, so the country's regions all have to be there: taken
    from the selected ones alone, a place's result moved when another was added or left out.
    """
    chosen = {b.pk: b for b in found["boundaries"].values() if b is not None}
    levels = {(b.iso_code, b.admin_level) for b in chosen.values()}
    if not levels:
        return found["places"], got
    peers = [
        b
        for b in boundary_set.owned()
        .filter(iso_code__in={iso for iso, _ in levels}, admin_level__in={lvl for _, lvl in levels})
        .defer("geometry")
        if (b.iso_code, b.admin_level) in levels and b.pk not in chosen
    ]
    if not peers:
        return found["places"], got
    baselines = Baselines(peers)
    places = {**found["places"], **{("peer", b.pk): {"iso3": b.iso_code} for b in peers}}
    return places, {**got, **{("peer", b.pk): baselines.newborn_mortality(b.iso_code, b) for b in peers}}


def _shrink_by_country(places: dict, got: dict) -> dict:
    """Each territory's own mortality figure pulled toward its country's by what its interval warrants
    (``mortality.shrink``), per country; only figures measured below the country are shrunk."""
    by_country: dict[str, list] = {}
    for key, n in got.items():
        if n is not None and n.kind == "own" and n.se:
            by_country.setdefault(places[key]["iso3"], []).append(mortality.Area(key, n.value, n.se))
    out = {}
    for areas in by_country.values():
        out.update(mortality.shrink(areas))
    return out


def data_version() -> str:
    """The version of the data answers are made from (changes with a load and a deploy): what a cached answer is keyed
    under, for the modules that may not read the baseline themselves."""
    return response_cache.data_version()


#: How long the places behind an answer are kept. They are keyed by the data's version, so a longer life than an
#: answer's is safe (a load or a deploy makes a new key); ``warm`` makes them again when they lapse.
PEOPLE_TTL_SECONDS = 24 * 60 * 60


def people_by_place(question: Question, grain: str = "country", everywhere: bool = False) -> dict:
    """``group_selection`` for the question with each place's risk, kept with the data (a selection resolves hundreds
    of regions, and a territory grain resolves every one of them).

    ``everywhere`` (``question_for``'s second answer): the indicator only picks places, so a country it cannot place
    is sized from its own counts at country level (``size_nationally``) instead of left out, and so is a region its
    country's survey has no figure for (``size_unsurveyed``). A real question (an
    indicator with a threshold) never does that: a country with no figure cannot be judged above or below it, so it
    is reported in ``not_sized``, not sized."""
    key = (
        "market:people:v7:"
        + hashlib.sha1(
            f"{response_cache.data_version()}|{grain}|{everywhere}|{question.cache_key()}".encode()
        ).hexdigest()
    )
    got = cache.get(key)
    if got is not None:
        return got
    selection = question.select(extra_counts=market.count_measures())
    found = group_selection(selection, grain)
    found["without_survey"] = without_survey(selection)
    national = None
    if everywhere:
        size_unsurveyed(question, selection, found, grain)
        wanted = [c.upper() for c in question.iso_codes]
        missing = sorted(set(wanted) - {a.iso_code for a in selection.areas})
        if missing:
            national = size_nationally(question, missing, grain)
            found["places"].update(national["places"])
            found["boundaries"].update(national["boundaries"])
            found["regions"] += national["regions"]
            found["sized_nationally"] = sorted({p["country"] for p in national["places"].values()})
    found["not_sized"] = not_sized(question, selection, found, national, everywhere)
    found["unsupported"] = [e["name"] for e in found["not_sized"] if e["why"] != "below_threshold"]
    out = attach_risk(found)
    out.pop("boundaries", None)
    cache.set(key, out, PEOPLE_TTL_SECONDS)
    return out


def below_threshold(question: Question, grain: str, named, found: dict, everywhere: bool) -> dict[str, dict]:
    """The regions of the countries someone named that the threshold left out, as ``people_by_place`` gives places.

    Asked about a country, a page that shows nine of its twelve regions reads as if the other three did not exist.
    They are returned apart from ``found`` so no total or plan counts them."""
    named = {c.upper() for c in named or ()}
    if everywhere or grain != "territory" or not named:
        return {}
    lowest = float("inf") if question.indicator in measures.LOWER_IS_WORSE else -1.0
    whole = people_by_place(
        dataclasses.replace(question, threshold=lowest, iso_codes=tuple(i for i in question.iso_codes if i in named)),
        grain,
    )
    return {k: p for k, p in whole["places"].items() if k not in found["places"] and p["iso3"] in named}


def without_survey(selection) -> list[dict]:
    """Each country the indicator has a figure for in only some of its regions: how many it lacks, of how many, and
    which. ``counted`` says whether their people are in the answer (``size_unsurveyed`` sets it); where they are not,
    the country's total is short by them and a reader has to be told."""
    out = []
    for iso, (level, of, units) in sorted((getattr(selection, "units_no_data", None) or {}).items()):
        names = sorted(b.name for b in units)
        out.append(
            {
                "iso3": iso,
                "country": name_for(iso),
                "admin_level": level,
                "regions": len(units),
                "of": of,
                "names": names,
                "counted": False,
                "uncounted": names,
                "share": None,
            }
        )
    return out


def size_unsurveyed(question: Question, selection, found: dict, grain: str) -> None:
    """Add to ``found`` the people of the regions a country's survey has no figure for, at the country's figures.

    The survey only picks the places here, and a region it missed (too few cases, a zone reported whole, a region made
    since) is not an empty one: left out, Cameroon was counted at two fifths of its children. At the country grain
    their people join the country's; at the territory grain each is a place of its own, marked ``sized_at:
    unsurveyed_region``, and ``attach_risk`` gives it its own figures where Labs has some and its country's otherwise.
    A region with no count stays out and is named in ``without_survey``'s ``uncounted``."""
    short = {e["iso3"]: e for e in found["without_survey"]}
    if not short:
        return
    wanted = {b.pk for _, _, units in selection.units_no_data.values() for b in units}
    ask = dataclasses.replace(
        question,
        indicator="pop_u5",  # asked of the count itself, so every region anybody was counted in answers
        threshold=-1.0,
        iso_codes=tuple(sorted(short)),
        method="",
        rollup=False,
        admin_level=1,
    )
    counted = ask.select(extra_counts=market.count_measures())
    surveyed: dict[str, float] = {}
    for a in counted.areas:
        if a.boundary.pk not in wanted:
            surveyed[a.iso_code] = surveyed.get(a.iso_code, 0) + (a.counts.get("pop_u5") or 0)
    counted.areas = [a for a in counted.areas if a.boundary.pk in wanted]
    got = group_selection(counted, "territory")
    added: dict[str, float] = {}
    for key, p in got["places"].items():
        p.pop("chosen_on", None)  # the count it was found by, not a rate
        entry = short[p["iso3"]]
        entry["counted"] = True
        entry["uncounted"] = [n for n in entry["uncounted"] if n != p["name"]]
        added[p["iso3"]] = added.get(p["iso3"], 0) + p["counts"].get("pop_u5", 0)
        if grain == "territory":
            found["places"][key] = {**p, "sized_at": UNSURVEYED, "sized_by": COUNTRY_FIGURES}
            found["boundaries"][key] = got["boundaries"][key]
            continue
        c = found["places"].get(p["iso3"])
        if c is None:  # surveyed, with none of its surveyed regions in the answer
            continue
        for m, v in p["counts"].items():
            c["counts"][m] = c["counts"].get(m, 0) + v
        c["partial"] = sorted({*c["partial"], *p["partial"]})
        c["proxied"] = sorted({*c["proxied"], *p["proxied"]})
    found["regions"] += len(got["places"])
    for iso, entry in short.items():
        total = added.get(iso, 0) + surveyed.get(iso, 0)
        entry["share"] = added.get(iso, 0) / total if total else None
        c = found["places"].get(iso) if grain == "country" else None
        if c is not None:
            c["unsurveyed"] = {"regions": entry["regions"], "of": entry["of"], "share": entry["share"]}
            if entry["uncounted"]:  # people missing from the total: a floor
                c["partial"] = sorted(market.count_measures())


def size_nationally(question: Question, isos: list[str], grain: str) -> dict:
    """The countries ``isos`` sized whole from the counts of their regions (``NATIONAL_FALLBACK_METHOD``), one place
    each at every grain, marked ``sized_at: country``. One place, not its regions with the country's rates copied on:
    nothing placed its regions, so a row per region would claim a finer answer than Labs has. A country with no count
    at all is left out (it would add a row of nothing); ``not_sized`` says why."""
    ask = dataclasses.replace(
        question,
        indicator=NATIONAL_FALLBACK_INDICATOR,
        threshold=0.0,
        iso_codes=tuple(isos),
        method=NATIONAL_FALLBACK_METHOD,
        rollup=True,
        admin_level=None,
    )
    selection = ask.select(extra_counts=market.count_measures())
    selection.areas = [a for a in selection.areas if any(a.counts.get(m) is not None for m in market.count_measures())]
    got = group_selection(selection, "country")
    places, boundaries = {}, {}
    for iso, p in got["places"].items():
        key = iso if grain == "country" else f"country:{iso}"
        places[key] = {
            **p,
            "name": p["country"],
            "sized_at": "country",
            "sized_by": NATIONAL_FALLBACK_METHOD,
        }
        boundaries[key] = None  # no region: the country's own figures (``attach_risk``)
    return {"places": places, "boundaries": boundaries, "regions": got["regions"], "selection": selection}


def not_sized(question: Question, selection, found: dict, national: dict | None, everywhere: bool) -> list[dict]:
    """Every country the question asked about that has no place in ``found``, with why (``NOT_SIZED_REASONS``)."""
    sized = {p["iso3"] for p in found["places"].values()}
    wanted = [c.upper() for c in question.iso_codes]
    missing = [iso for iso in wanted if iso not in sized]
    if not missing:
        return []
    names = {name_for(iso): iso for iso in missing}
    why: dict[str, str] = {}
    if everywhere:
        bounded = set(boundary_set.owned().filter(iso_code__in=missing).values_list("iso_code", flat=True).distinct())
        answered = set(national["selection"].countries_supported) if national else set()
        for iso in missing:
            if iso not in bounded:
                why[iso] = "no_boundaries"
            elif national is not None and name_for(iso) not in answered:
                why[iso] = "no_national_estimate"
            else:
                why[iso] = "no_counts"
    else:
        for listed, kind in (
            (selection.countries_unsupported, "no_indicator_data"),
            (selection.skipped_no_data, "no_indicator_data"),
            (selection.countries_missing_level, "no_level"),
        ):
            for name in listed:
                if name in names:
                    why.setdefault(names[name], kind)
        for iso in missing:
            why.setdefault(iso, "below_threshold")
    return [not_sized_entry(iso, name_for(iso), why[iso]) for iso in sorted(missing, key=name_for)]


def for_model(found: dict, model: str) -> dict:
    """One model's people per place from ``people_by_place``/``group_selection``, in ``market.size``'s shape."""
    measure = market.UNITS[model].measure
    return {
        key: {
            "name": p["name"],
            "country": p["country"],
            "iso3": p["iso3"],
            "units": p["counts"].get(measure),
            "partial": measure in p["partial"],
            "proxied": measure in p["proxied"],
            "measures": p.get("measures", {}),
            "measures_how": p.get("measures_how", {}),
            "inputs": p.get("inputs", {}).get(model, {}),
            "measures_se": p.get("measures_se", {}),
            "measures_shared_se": p.get("measures_shared_se", {}),
            "measures_raw": p.get("measures_raw", {}),
            "births_off": p.get("births_off", False),
            **({"sized_at": p["sized_at"], "sized_by": p["sized_by"]} if p.get("sized_at") else {}),
            **({"unsurveyed": p["unsurveyed"]} if p.get("unsurveyed") else {}),
        }
        for key, p in found["places"].items()
    }


def counts_sources() -> dict:
    """Where the counts of people a scenario sizes come from, in words: the "Where these numbers come from" panel and
    the country page (``register``) say the same. The years are the source modules' own, so the words follow a
    re-load."""
    from connect_labs.labs.indicators import measures
    from connect_labs.labs.indicators.sources import worldpop_agesex, worldpop_raster

    years = sorted({worldpop_raster.YEAR, worldpop_agesex.YEAR})
    span = f"{years[0]}–{str(years[-1])[2:]}" if len(years) > 1 else str(years[0])
    return {
        "short": f"WorldPop {span}",
        "people": (
            f"People: WorldPop's {worldpop_raster.YEAR} total population and its {worldpop_agesex.YEAR} age bands "
            "(1 km grids, adjusted to the UN's national totals), added up inside each place's boundaries."
        ),
        "births": (
            "Births: calculated from WorldPop's under-1 population and the infant mortality rate "
            "(births = under-1 ÷ (1 − IMR/1,000)), and checked against the UN World Population Prospects' births for "
            "the country."
        ),
        "lbw": (
            "Low-birthweight births: births × the country's UNICEF-WHO low-birthweight rate. Where a country "
            "publishes none, its UN subregion's rate stands in, and the place is marked as using a regional rate."
        ),
        "by_model": {
            k: {"measure": u.measure, "label": measures.get(u.measure).label, "noun": u.noun}
            for k, u in market.UNITS.items()
        },
    }
