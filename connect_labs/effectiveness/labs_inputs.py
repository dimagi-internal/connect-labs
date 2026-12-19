"""A country's coverage inputs from Labs' newest data, not the copy in the vendored model specs.

The models' specs (``data/chc.json``, ``data/mbw.json``) carry each country's place inputs as connect-cea-models last
vendored them. Labs' indicators database holds the same survey measures, loaded from the DHS Program (``labs/indicators
/sources/dhs.py``: the newest survey per country, its national figure under ``dhs_national``), and it is refreshed
when a new survey is published: Nigeria's 2025 DHS gives ORS 57.4% where the spec still has 46.6% from 2024.

Owner decision (Jon, 18 Dec 2026): "The CEA system in labs should be applying the models to the best data inputs and
dials we are [using]"; "Labs is supposed to have every source of data we can find and as up to date as possible ...
understand clearly and defend each and every value from the best source available." So by default every country-level
coverage input the database can supply comes from Labs' newest figure (``MAPPED``), carrying its survey and year; the
Baseline section's ``inputs_from`` keeps the published model's own figures one choice away, so a GiveWell-comparable
number stays reproducible (``inputs_from=model`` gives exactly what the specs give).

Every country input of CHC and MBW is read from Labs (owner, Jon, 18 Dec 2026: "There should be no data the model
has that labs doesn't also have ... If we lack that source in labs, go get it"):

* Survey coverage (``MAPPED``): CHC ``ors``, ``vas``, ``dw_cov`` and MBW ``ebf`` are the same survey measures the
  spec's own sources name (DHS CH_DIAT_C_ORS, CN_MIAC_C_VAS, CN_MIAC_C_DWM, CN_BFSS_C_EBF; the spec's ORS is "given
  ORS", the UNICEF / DHS measure, not ORS and zinc). Labs holds the DHS Program's surveys and, for ORS and
  breastfeeding, UNICEF's (MICS and national surveys); the newest survey across them wins. The database holds a
  percent; the model takes a share, so it is divided by 100. Vitamin A with no survey figure takes the
  programme-reported two-dose coverage (UNICEF, admin data), as the model does.
* Labs' own figures (``OWN``): CHC ``deaths`` (UN IGME / CA CODE under-five diarrhoea deaths over UN WPP population,
  ``igme_cod``), ``mort659`` (``1 - (1 - (U5MR - IMR) / (1000 - IMR))^(1/4)`` on Labs' UN IGME series), ``rota_gain``
  (WUENIC rotavirus coverage by the model's rule) and ``worm`` (GiveWell's worm burden table, January 2022,
  ``data/sources/givewell_worm_2022``); MBW ``nmr`` and ``imr`` (Labs' UN IGME series, one year for the pair).
  The baseline method (``sources``) still moves the mortality inputs to another family when a scenario asks.
* Labs' fallbacks (``MEDIANS``): a country with no deworming survey or no GiveWell worm figure takes the median the
  model states, labelled as Labs' fallback with the median's basis.
* Left on the spec (``LEFT_ON_SPEC``): CHC ``scaling`` and ``rota_on``, switches rather than country figures.

Newest wins: Labs' figure is used unless the spec's own survey is clearly newer (``NEWER_BY`` years or more: a MICS
the DHS Program's API does not carry), in which case the spec stands and says why. A survey's fieldwork spans two
years and the two sides date it differently (Ethiopia's 2024-25 DHS is 2024 in the database and 2025 in the spec), so
a year's difference is the same survey. A country the database holds nothing for keeps the spec's figure, labelled.

A territory with its own survey figure keeps it (``people.attach_risk``, the territory recipes in ``baseline``); a
territory without one, and every country, takes the country's figure from here.

Pure: no Django. The figures themselves are read by ``baseline.labs_national``.
"""

from __future__ import annotations

import csv
import datetime
import math
import re
import statistics
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

#: GiveWell's worm burden table, extracted from the workbook the published model reads (see its README).
WORM_CSV = Path(__file__).with_name("data") / "sources" / "givewell_worm_2022" / "worm_burden.csv"
WORM_RELEASE = "GiveWell worm burden, SCI grant workbook (January 2022)"

#: The link key, its values and the default.
KEY = "inputs_from"
LABS = "labs"
MODEL = "model"
OPTIONS = (LABS, MODEL)
DEFAULT = LABS
#: The spec's figure stands over Labs' only when its survey is at least this many years newer.
NEWER_BY = 2

#: How a survey input is chosen among the national figures Labs holds for it (``choose``), link key ``input_rule``.
RULE_KEY = "input_rule"
NEWEST = "newest"
CONFIDENT = "confident"
BLEND = "blend"
RULES = (NEWEST, CONFIDENT, BLEND)
DEFAULT_RULE = NEWEST
RULE_LABELS = {
    NEWEST: "Newest survey",
    CONFIDENT: "Most confident recent survey",
    BLEND: "Blend of recent surveys",
}
#: "Most confident" looks no further back than this many years before the newest survey: a large survey from a decade
#: earlier is precise about a different time.
CONFIDENT_WITHIN = 5
#: "Blend" pools the surveys whose fieldwork began within this many years of the newest: the same period.
BLEND_WITHIN = 3
#: A survey with a sample size but no published interval: its standard error is the binomial one over the sample
#: divided by this design effect (DHS's child-health indicators typically run 1.5 to 2.5; 2 is the usual planning
#: figure).
DESIGN_EFFECT = 2.0
Z95 = 1.959964


@dataclass(frozen=True)
class Mapped:
    """One model input Labs' database supplies: its indicator, the DHS Program id, and what it measures."""

    indicator: str
    dhs_id: str
    what: str
    #: Database unit to the model's: percent to share.
    scale: float = 0.01


MAPPED: dict[str, dict[str, Mapped]] = {
    "chc": {
        "ors": Mapped(
            "ors_coverage",
            "CH_DIAT_C_ORS",
            "children under 5 with diarrhoea in the last two weeks given ORS (packets or pre-packaged; not zinc)",
        ),
        "vas": Mapped(
            "vitamin_a_coverage", "CN_MIAC_C_VAS", "children 6-59 months given vitamin A in the last six months"
        ),
        "dw_cov": Mapped(
            "deworming_coverage", "CN_MIAC_C_DWM", "children 12-59 months given deworming medication in six months"
        ),
    },
    "mbw": {
        "ebf": Mapped("exclusive_breastfeeding", "CN_BFSS_C_EBF", "babies under 6 months exclusively breastfed"),
    },
}

#: Place inputs Labs works out from its own store rather than reads as one survey measure, and from what.
OWN: dict[str, dict[str, str]] = {
    "chc": {
        "deaths": "UN IGME / CA CODE under-five diarrhoea deaths over UN WPP under-five population (Labs, igme_cod)",
        "mort659": "1 - (1 - (U5MR - IMR) / (1000 - IMR))^(1/4) on Labs' UN IGME under-five and infant mortality",
        "rota_gain": "WHO/UNICEF rotavirus coverage (WUENIC): today's if the vaccine came after the death rate's year",
        "worm": "GiveWell's worm burden table (January 2022 SCI grant workbook; DtW, END Fund, SCI, Sightsavers)",
    },
    "mbw": {
        "nmr": "Labs' UN IGME neonatal mortality, the newest year held, as a pair with infant mortality",
        "imr": "Labs' UN IGME infant mortality, the same year as neonatal mortality",
    },
    "kc": {},
}

#: The indicator each own input reads, and the sources it may come from (a mortality rate from UN IGME only).
OWN_INDICATORS = {
    "deaths": ("u5_diarrhoea_mortality",),
    "mort659": ("u5mr", "imr"),
    "rota_gain": ("rotavirus_vaccination",),
    "nmr": ("nmr", "imr"),
    "imr": ("nmr", "imr"),
}
ONLY_FROM = {"u5mr": ("igme",), "imr": ("igme",), "nmr": ("igme",), "u5_diarrhoea_mortality": ("igme_cod",)}
#: Indicators whose first year with any coverage is carried (when a vaccine came in).
FIRST_YEAR_OF = ("rotavirus_vaccination",)
#: A coverage input with no survey figure: the programme-reported figure, as the model takes vitamin A's. Deworming's
#: is WHO's national pre-school figure (PCT databank, ``who_pct``), ahead of the stated median.
ADMIN_FALLBACK = {"vas": "vitamin_a_two_dose", "dw_cov": "deworming_presac_admin"}
#: Deworming's programme figure stands only when it is recent and a coverage at all: no older than this many years,
#: and under 100% (WHO's figure is capped there; at 100% the programme counted more treatments than children, so it is
#: not a share of them). Botswana's 2017, Sudan's 2010 and South Sudan's 2020 figures all read 100% and would say every
#: child is already dewormed.
ADMIN_GUARDED = {"dw_cov": 10}

#: Labs' fallback where it holds no figure for a country: the median the model states, and its basis.
MEDIANS = {
    "dw_cov": (
        0.46,
        "the median of 36 sub-Saharan countries' latest DHS deworming figures (CN_MIAC_C_DWM), as the published "
        "model states it",
    ),
    "worm": (
        0.093,
        "the median of the 19 sub-Saharan countries in GiveWell's END Fund, SCI and Sightsavers worm burden figures "
        "(January 2022), as the published model states it",
    ),
}

#: The place inputs left on the spec, and why (shown on the Inputs and sources page and the docs).
LEFT_ON_SPEC: dict[str, dict[str, str]] = {
    "chc": {
        "scaling": "A switch on the death rate (1 = as entered), not a country figure.",
        "rota_on": "A switch for the rotavirus adjustment, not a country figure.",
    },
    "mbw": {},
    "kc": {},
}

#: A survey input's modelled counterpart: IHME's Local Burden of Disease estimate of the same measure, a candidate
#: beside the surveys (``choose``) with an interval of its own. INTERNAL TESTING ONLY (owner, 19 Dec 2026). "Newest"
#: never takes it (it is the newest SURVEY); "most confident" and "blend" may.
MODELLED = {"ors_coverage": "lbd_ors_coverage", "exclusive_breastfeeding": "lbd_exclusive_breastfeeding"}

INDICATORS = tuple(
    dict.fromkeys(
        [m.indicator for by in MAPPED.values() for m in by.values()]
        + list(ADMIN_FALLBACK.values())
        + list(MODELLED.values())
        + [i for inds in OWN_INDICATORS.values() for i in inds]
    )
)


def keys_for(model: str) -> dict[str, Mapped]:
    return MAPPED.get(model, {})


def reads(model: str) -> bool:
    """True when Labs supplies any of the model's place inputs (CHC and MBW)."""
    return bool(MAPPED.get(model) or OWN.get(model))


# ---------------------------------------------------------------------------------------------------- settings


def from_params(params: Mapping[str, str]) -> dict[str, str]:
    """``{KEY: "model"}`` when a link asks for the published model's figures, and ``{RULE_KEY: rule}`` when it asks for
    a rule other than the default; else nothing (the defaults)."""
    out = {}
    v = str(params.get(KEY) or "").strip().lower()
    if v == MODEL:
        out[KEY] = MODEL
    r = str(params.get(RULE_KEY) or "").strip().lower()
    if r in RULES and r != DEFAULT_RULE:
        out[RULE_KEY] = r
    return out


def rule_of(settings: Mapping[str, str]) -> str:
    """The rule a scenario picks survey inputs by (the default, newest, when it names none)."""
    r = str(settings.get(RULE_KEY) or DEFAULT_RULE)
    return r if r in RULES else DEFAULT_RULE


def on(settings: Mapping[str, str]) -> bool:
    """True when Labs' newest figures are used (the default)."""
    return str(settings.get(KEY) or DEFAULT) != MODEL


LABELS = {
    LABS: "Labs' newest data (DHS and MICS surveys, UN IGME, WUENIC, GiveWell's worm table)",
    MODEL: "The published model's figures (as connect-cea-models vendored them)",
}


def label(settings: Mapping[str, str]) -> str:
    return LABELS[LABS if on(settings) else MODEL]


# ---------------------------------------------------------------------------------------------------- choosing


def se_of(c: Mapping) -> tuple[float | None, str]:
    """A candidate's standard error in percentage points, and where it came from: the published 95% interval, else
    the sample size under ``DESIGN_EFFECT``; (None, "") when it has neither."""
    lo, hi, v = c.get("ci_low"), c.get("ci_high"), c.get("value")
    if lo is not None and hi is not None and hi > lo:
        return (hi - lo) / (2 * Z95), "its published 95% interval"
    n = c.get("n")
    if n and v is not None and n > 0:
        p = min(max(float(v) / 100, 0.0), 1.0)
        if 0 < p < 1:
            return (
                100 * math.sqrt(p * (1 - p) / (n / DESIGN_EFFECT)),
                f"its sample ({int(n):,} children, design effect 2)",
            )
    return None, ""


def _same_survey(a: Mapping, b: Mapping) -> bool:
    """UNICEF's copy of a DHS the DHS Program also publishes: dated alike (both by fieldwork's start), named DHS."""
    named = str(b.get("release") or "") + " " + str(b.get("survey") or "")
    return (
        a.get("source") == "dhs_national"
        and b.get("source") == "unicef_survey"
        and a.get("year") == b.get("year")
        and ("Demographic and Health" in named or "DHS" in named)
    )


def distinct(cands: list[Mapping]) -> list[dict]:
    """Each survey once: UNICEF's copy of a DHS the DHS Program publishes is dropped (the DHS Program's is kept, as
    the newest rule keeps it), newest first."""
    cs = [dict(c) for c in cands if c.get("value") is not None]
    keep = [c for c in cs if not any(_same_survey(o, c) for o in cs if o is not c)]
    return sorted(keep, key=lambda c: (-(c.get("year") or 0), c.get("source") != "dhs_national"))


def choose(cands: list[Mapping], rule: str) -> dict | None:
    """The figure a rule gives from a country's national survey figures for one input (percent, as held).

    * ``newest``: the newest survey (the DHS Program's at a tie), as Labs has always taken it; a modelled candidate
      (``MODELLED``, ``"modelled": True``) is never the newest survey.
    * ``confident``: of the surveys within ``CONFIDENT_WITHIN`` years of the newest, the one with the smallest
      standard error (``se_of``); the newest where none says how sure it is.
    * ``blend``: the surveys within ``BLEND_WITHIN`` years of the newest, weighted by the inverse of their variance
      when every one has a standard error, else equally. One survey in the period is that survey.

    Every candidate shares the input's definition (one indicator, one DHS / UNICEF measure), so only the period and
    the uncertainty decide. Returns ``{"value", "year", "source", "release", "survey_id", "url", "se", "rule",
    "how", "candidates": [... each with "used" and "weight"]}``, or None with no candidate."""
    cs = distinct(cands)
    if not cs:
        return None
    for c in cs:
        c["se"], c["se_from"] = se_of(c)
    newest = cs[0]
    used: list[tuple[dict, float]]
    if rule == CONFIDENT:
        pool = [c for c in cs if c["year"] >= newest["year"] - CONFIDENT_WITHIN and c["se"] is not None]
        best = min(pool, key=lambda c: (c["se"], -c["year"])) if pool else newest
        used = [(best, 1.0)]
        how = (
            f"the most confident survey within {CONFIDENT_WITHIN} years of the newest (standard error "
            f"{best['se']:.1f} points, from {best['se_from']})"
            if pool
            else "the newest survey (no survey in the period says how sure it is, so none is more confident)"
        )
    elif rule == BLEND:
        pool = [c for c in cs if c["year"] >= newest["year"] - BLEND_WITHIN]
        if len(pool) == 1:
            used, how = [(newest, 1.0)], f"the newest survey (the only one within {BLEND_WITHIN} years)"
        elif all(c["se"] for c in pool):
            ws = [1 / c["se"] ** 2 for c in pool]
            used = [(c, w / sum(ws)) for c, w in zip(pool, ws)]
            how = (
                f"{len(pool)} surveys within {BLEND_WITHIN} years of the newest, weighted by the inverse of their "
                "variance"
            )
        else:
            used = [(c, 1 / len(pool)) for c in pool]
            how = (
                f"{len(pool)} surveys within {BLEND_WITHIN} years of the newest, weighted equally (not every one "
                "says how sure it is)"
            )
    else:
        surveys = [c for c in cs if not c.get("modelled")]
        pick = surveys[0] if surveys else newest
        used, how = [(pick, 1.0)], ("the newest survey" if surveys else "the only figure held (modelled)")
    value = sum(c["value"] * w for c, w in used)
    se = math.sqrt(sum((w * c["se"]) ** 2 for c, w in used)) if all(c["se"] is not None for c, _ in used) else None
    lead = max((c for c, _ in used), key=lambda c: c["year"])
    weights = {id(c): w for c, w in used}
    return {
        "value": value,
        "year": lead["year"],
        "source": lead.get("source"),
        "release": (
            lead.get("release") if len(used) == 1 else " + ".join(str(c.get("release")) for c, _ in used) + " (blend)"
        ),
        "survey_id": lead.get("survey_id") if len(used) == 1 else None,
        "url": lead.get("url") if len(used) == 1 else None,
        "se": se,
        "rule": rule,
        "how": how,
        "candidates": [
            {
                "release": c.get("release"),
                "source": c.get("source"),
                "year": c.get("year"),
                "value": c["value"],
                "se": None if c["se"] is None else round(c["se"], 2),
                "used": id(c) in weights,
                "weight": round(weights[id(c)], 3) if id(c) in weights else 0.0,
                **({"modelled": True} if c.get("modelled") else {}),
            }
            for c in cs
        ],
    }


# ---------------------------------------------------------------------------------------------------- deciding


def _pct(v: float) -> str:
    return f"{v * 100:.1f}%"


def pick(
    model: str,
    key: str,
    spec_value: float | None,
    spec_source: Mapping | None,
    held: Mapping | None,
    rule: str = DEFAULT_RULE,
) -> dict:
    """The figure one input runs at in one country, and the note that says where it came from.

    ``spec_value`` / ``spec_source`` are the spec's figure and its ``input_sources`` entry; ``held`` is Labs' newest
    national figure for the input's indicator (``baseline.labs_national``: ``{"value" (percent), "year", "source",
    "release", "survey_id", "url", "candidates"}``) or None. ``rule`` chooses among the candidates (``choose``); the
    newest still decides whether the spec's survey is clearly newer. Returns a note: ``{"kind": "labs_input",
    "input", "value", "fallback", "rule", "candidates", ...}``; ``fallback`` True means the spec's figure stands."""
    m = MAPPED[model][key]
    spec_year = (spec_source or {}).get("year")
    spec_from = (spec_source or {}).get("source") or "the published model"
    base = {"kind": "labs_input", "input": key, "indicator": m.indicator, "model_value": spec_value}
    model_words = (
        f"the published model's {_pct(spec_value)} ({spec_from}{f', {spec_year}' if spec_year else ''})"
        if spec_value is not None
        else "the model's default"
    )
    if not held or held.get("value") is None:
        return {
            **base,
            "value": spec_value,
            "fallback": True,
            "source": "model",
            "release": spec_from,
            "year": spec_year,
            "how": f"Labs holds no national survey figure for {m.what}: {model_words} is used.",
        }
    chosen = choose(held.get("candidates") or [held], rule) or {
        **held,
        "rule": DEFAULT_RULE,
        "how": "the newest survey",
    }
    year = held.get("year")
    if (
        spec_value is not None
        and spec_year
        and year
        and spec_year - year >= NEWER_BY
        and not same_survey(spec_from, year, held.get("survey_id"))
    ):
        return {
            **base,
            "value": spec_value,
            "fallback": True,
            "source": "model",
            "release": spec_from,
            "year": spec_year,
            "labs_value": float(held["value"]) * m.scale,
            "labs_year": year,
            "rule": rule,
            "candidates": [{**c, "value": c["value"] * m.scale} for c in chosen.get("candidates") or []],
            "how": f"The published model's survey is newer than Labs' ({held.get('release')}, {year}, "
            f"{_pct(float(held['value']) * m.scale)}): {model_words} is used.",
        }
    value = float(chosen["value"]) * m.scale
    same = spec_value is not None and abs(value - spec_value) < 0.0005
    picked_by = chosen.get("rule") or DEFAULT_RULE
    words = (
        f"Labs' newest national survey figure, {chosen.get('release')} ({m.dhs_id}): {_pct(value)}"
        if picked_by == NEWEST
        else f"Labs' national survey figure by the rule \"{RULE_LABELS[picked_by]}\" ({chosen.get('how')}), "
        f"{chosen.get('release')} ({m.dhs_id}): {_pct(value)}"
    )
    return {
        **base,
        "value": value,
        "fallback": False,
        "source": chosen.get("source") or "dhs_national",
        "release": chosen.get("release"),
        "year": chosen.get("year"),
        "survey_id": chosen.get("survey_id"),
        "url": chosen.get("url"),
        "basis": "survey",
        "rule": picked_by,
        "se": None if chosen.get("se") is None else chosen["se"] * m.scale,
        "candidates": [{**c, "value": c["value"] * m.scale} for c in chosen.get("candidates") or []],
        "how": words + ("" if same else f"; {model_words}") + ".",
    }


def same_survey(spec_from: str | None, labs_year: int | None, survey_id: str | None) -> bool:
    """True when the spec's source names the survey Labs holds, however the two date it: the same DHS survey id, or a
    fieldwork range that starts in Labs' year (Gabon's 2019-21 DHS: Labs dates it 2019, by fieldwork's start, and the
    spec 2021, by its end; a three-year fieldwork beat the one-year tolerance, so the spec kept its copy of the same
    survey)."""
    text = str(spec_from or "")
    if survey_id and survey_id in text:
        return True
    for start, _end in re.findall(r"\b((?:19|20)\d\d)\s*[-–/]\s*((?:19|20)?\d\d)\b", text):
        if labs_year and int(start) == int(labs_year):
            return True
    return False


def _labs(key: str, value: float, spec_value, *, release, year, basis, how, indicator=None, source=None) -> dict:
    return {
        "kind": "labs_input",
        "input": key,
        "indicator": indicator,
        "model_value": spec_value,
        "value": value,
        "fallback": False,
        "labs_fallback": False,
        "source": source or "labs",
        "release": release,
        "year": year,
        "basis": basis,
        "how": how,
    }


def labs_fallback(key: str, spec_value) -> dict:
    """Labs' fallback for an input it holds no figure for in a country: the median the model states, with its basis."""
    value, basis = MEDIANS[key]
    note = _labs(
        key,
        value,
        spec_value,
        release=f"Labs' fallback: median ({_pct(value)})",
        year=None,
        basis="median",
        how=f"Labs holds no figure for this country, so its fallback is used: {_pct(value)}, {basis}.",
    )
    return {**note, "labs_fallback": True}


def admin_figure(key: str, held: Mapping | None, spec_value) -> dict | None:
    """A coverage input with no survey figure: the programme-reported figure Labs holds (vitamin A two-dose from
    UNICEF, as the model takes it; deworming from WHO's PCT databank, within ``ADMIN_GUARDED``'s limits)."""
    ind = ADMIN_FALLBACK.get(key)
    got = (held or {}).get(ind) if ind else None
    if not got or got.get("value") is None:
        return None
    max_age = ADMIN_GUARDED.get(key)
    if max_age is not None and (
        float(got["value"]) >= 100 or (got.get("year") or 0) < datetime.date.today().year - max_age
    ):
        return None
    v = float(got["value"]) / 100
    return _labs(
        key,
        v,
        spec_value,
        release=got.get("release"),
        year=got.get("year"),
        basis="admin",
        indicator=ind,
        source=got.get("source"),
        how=f"No national survey figure; the programme-reported figure Labs holds, {got.get('release')}: "
        f"{_pct(v)} (admin data often reads higher than a survey).",
    )


def _deaths(held: Mapping, spec_value) -> dict | None:
    got = held.get("u5_diarrhoea_mortality")
    if not got or not got.get("value") or got["value"] <= 0:
        return None  # IGME estimates no deaths (a small island state): no rate the model can divide by
    return _labs(
        "deaths",
        float(got["value"]),
        spec_value,
        release=got.get("release"),
        year=got.get("year"),
        basis="modelled",
        indicator="u5_diarrhoea_mortality",
        source=got.get("source"),
        how=f"Labs' {got.get('release')}: {float(got['value']):.2f} under-five diarrhoea deaths per 100,000 children.",
    )


def mort659_of(u5mr: float, imr: float) -> float:
    """The model's yearly death rate at ages one to four from under-five and infant mortality (per 1,000)."""
    return 1 - (1 - (u5mr - imr) / (1000 - imr)) ** 0.25


def _mort659(held: Mapping, spec_value) -> dict | None:
    u, i = held.get("u5mr"), held.get("imr")
    if not u or not i or u.get("year") != i.get("year"):
        return None
    v = mort659_of(float(u["value"]), float(i["value"]))
    return _labs(
        "mort659",
        v,
        spec_value,
        release=f"UN IGME {u['year']} (Labs)",
        year=u["year"],
        basis="modelled",
        indicator="u5mr, imr",
        source="igme",
        how=f"1 - (1 - (U5MR {float(u['value']):.1f} - IMR {float(i['value']):.1f}) / (1000 - IMR))^(1/4) = "
        f"{v:.6f}, on Labs' UN IGME {u['year']} figures.",
    )


def rota_gain_of(held: Mapping, death_year: int | None) -> tuple[float, str, int | None]:
    """The model's rule on Labs' WUENIC series: where the vaccine came in after the death rate's year, today's coverage
    is taken out (coverage then was nil); where it came in by then, 0; no WUENIC estimate, 0 (no vaccine)."""
    got = held.get("rotavirus_vaccination")
    if not got or not got.get("first_year"):
        return 0.0, "0: WUENIC holds no rotavirus vaccine coverage for this country (no vaccine in use).", None
    first, now, year = got["first_year"], float(got["value"]) / 100, got.get("year")
    if death_year and first > death_year:
        return (
            now,
            (
                f"{_pct(now)}: the vaccine came in {first}, after the {death_year} death rate, so today's coverage "
                f"(WUENIC {year}) is taken out."
            ),
            year,
        )
    return (
        0.0,
        (
            f"0: the vaccine came in {first}, by the {death_year} death rate's year, so the rate already reflects it "
            f"(WUENIC {year}: {_pct(now)})."
        ),
        year,
    )


def _rota(held: Mapping, spec_value, death_year) -> dict | None:
    if "rotavirus_vaccination" not in held:
        if "u5_diarrhoea_mortality" not in held:
            return None  # the stage that loads WUENIC has not run for this country: Labs cannot say
        # WUENIC was loaded for the country and records no rotavirus coverage: no vaccine, so the model's rule gives 0
        return _labs(
            "rota_gain",
            0.0,
            spec_value,
            release="WUENIC (no rotavirus coverage recorded)",
            year=None,
            basis="modelled",
            indicator="rotavirus_vaccination",
            source="wuenic",
            how="0: WUENIC records no rotavirus vaccine coverage for this country (no vaccine in use).",
        )
    v, how, year = rota_gain_of(held, death_year)
    return _labs(
        "rota_gain",
        v,
        spec_value,
        release=f"WUENIC {year}" if year else "WUENIC",
        year=year,
        basis="modelled",
        indicator="rotavirus_vaccination",
        source="wuenic",
        how=how,
    )


def _pair(held: Mapping, key: str, spec_value) -> dict | None:
    n, i = held.get("nmr"), held.get("imr")
    if not n or not i or n.get("year") != i.get("year"):
        return None
    got = n if key == "nmr" else i
    return _labs(
        key,
        float(got["value"]),
        spec_value,
        release=f"UN IGME {got['year']} (Labs)",
        year=got["year"],
        basis="modelled",
        indicator=key,
        source="igme",
        how=f"Labs' UN IGME {got['year']} {'neonatal' if key == 'nmr' else 'infant'} mortality: "
        f"{float(got['value']):.1f} per 1,000 live births (the pair from one year).",
    )


@lru_cache(maxsize=1)
def worm_table() -> dict[str, dict]:
    """GiveWell's worm burden figures by country: ``{iso3: {"value", "areas", "sheets"}}``, a country's areas averaged
    (Zanzibar kept apart from Tanzania), as the published model reads the same workbook."""
    out: dict[str, list] = {}
    with WORM_CSV.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["iso3"]:
                out.setdefault(r["iso3"], []).append(r)
    return {
        iso: {
            # rounded to four places, as the published model rounds the same mean
            "value": round(statistics.mean(float(r["worm_burden"]) for r in rs), 4),
            "areas": [r["area"] for r in rs],
            "sheets": sorted({r["sheet"] for r in rs}),
        }
        for iso, rs in out.items()
    }


def _worm(iso3: str | None, spec_value, spec_basis: str | None) -> dict | None:
    got = worm_table().get((iso3 or "").upper())
    if not got:
        # the median only where the model has no figure either; never over a figure of its own
        return labs_fallback("worm", spec_value) if spec_basis in (None, "median") else None
    n = len(got["areas"])
    return _labs(
        "worm",
        got["value"],
        spec_value,
        release=WORM_RELEASE,
        year=2022,
        basis="modelled",
        source="givewell",
        how=f"GiveWell's worm burden adjustment, {_pct(got['value'])}"
        + (f", the mean of {n} areas" if n > 1 else "")
        + f" ({', '.join(got['sheets'])} tabs of its January 2022 SCI grant workbook).",
    )


def own(
    model: str,
    iso3: str | None,
    held: Mapping | None,
    spec_inputs: Mapping[str, float],
    spec_sources: Mapping[str, Mapping] | None = None,
) -> list[dict]:
    """A note for each of the model's ``OWN`` inputs: Labs' own figure, or its fallback; none where Labs holds
    nothing (the spec's figure then stands, as before)."""
    held = held or {}
    notes = []
    death_year = None
    for key in OWN.get(model, {}):
        spec_value = spec_inputs.get(key)
        if key == "deaths":
            got = _deaths(held, spec_value)
            death_year = got["year"] if got else 2024  # the model's own death rate is IGME / CA CODE 2024
        elif key == "mort659":
            got = _mort659(held, spec_value)
        elif key == "rota_gain":
            got = _rota(held, spec_value, death_year or 2024)
        elif key == "worm":
            got = _worm(iso3, spec_value, ((spec_sources or {}).get(key) or {}).get("basis"))
        else:
            got = _pair(held, key, spec_value)
        if got is not None:
            notes.append(got)
    return notes


def apply(
    model: str,
    inputs: dict,
    held: Mapping[str, Mapping] | None,
    spec_inputs: Mapping[str, float],
    spec_sources: Mapping[str, Mapping],
    *,
    local: frozenset | set = frozenset(),
    trust: float = 1.0,
    iso3: str | None = None,
    rule: str = DEFAULT_RULE,
) -> tuple[dict, list[dict]]:
    """``inputs`` with each of the model's place inputs on Labs' figure, and a note per input: a survey measure on
    Labs' newest national survey (``pick``; vitamin A with none on the programme-reported figure; deworming with none
    on Labs' fallback), the rest on Labs' own figures (``own``). ``held`` is the country's figures by indicator.
    ``local`` names inputs the place already took from its own (territory) figure: those are left as they are.
    ``trust`` (0-1) pulls Labs' figure toward the published model's, as a country's own figures are pulled under the
    scenario's trust."""
    out = dict(inputs)
    notes = []
    for key, m in keys_for(model).items():
        if key in local:
            continue
        note = pick(model, key, spec_inputs.get(key), spec_sources.get(key), (held or {}).get(m.indicator), rule)
        spec_basis = (spec_sources.get(key) or {}).get("basis")
        if note["fallback"] and note.get("labs_value") is None and spec_basis != "survey":
            # no survey figure anywhere: the programme-reported one (vitamin A), else Labs' stated median
            note = admin_figure(key, held, spec_inputs.get(key)) or (
                labs_fallback(key, spec_inputs.get(key)) if key in MEDIANS else note
            )
        notes.append(note)
    if spec_inputs:
        # a country the published model values: its other place inputs from Labs. One it leaves unvalued (no place in
        # the spec, so no multiple) keeps the defaults it is counted at, as before.
        notes.extend(n for n in own(model, iso3, held, spec_inputs, spec_sources) if n["input"] not in local)
    for i, note in enumerate(notes):
        if note["fallback"]:
            continue
        key, v = note["input"], note["value"]
        anchor = spec_inputs.get(key)
        if anchor is not None and trust < 1.0:
            v = anchor + trust * (v - anchor)
            notes[i] = note = {**note, "value": v}
        out[key] = v
    return out, notes


def place_rule(
    model: str,
    inputs: dict,
    candidates: Mapping[str, list] | None,
    spec_inputs: Mapping[str, float],
    rule: str = DEFAULT_RULE,
    trust: float = 1.0,
) -> tuple[dict, list[dict]]:
    """A region's survey inputs by the scenario's rule, from the area's own figures (``baseline`` recipes: its
    survey's and, where Labs holds one, its modelled counterpart's, IHME LBD, internal testing only).

    ``newest`` keeps the region's survey figure as it stands (a modelled figure is never the newest survey), so the
    default moves nothing; ``confident`` and ``blend`` choose among the area's figures (``choose``), pulled toward
    the country figure by ``trust`` as any of a region's own figures is. Every one records its rule and candidates
    (note kind ``labs_place``)."""
    out, notes = dict(inputs), []
    for key, cands in (candidates or {}).items():
        m = MAPPED.get(model, {}).get(key)
        got = choose(cands, rule) if m and cands else None
        if got is None:
            continue
        share = got["value"] * m.scale
        if rule != NEWEST:
            anchor = spec_inputs.get(key)
            out[key] = share if anchor is None else anchor + trust * (share - anchor)
        notes.append(
            {
                "kind": "labs_place",
                "input": key,
                "value": out.get(key),
                "rule": got["rule"],
                "release": got.get("release"),
                "year": got.get("year"),
                "candidates": [{**c, "value": c["value"] * m.scale} for c in got["candidates"]],
                "how": (
                    f"the region's own figures by the rule \"{RULE_LABELS[got['rule']]}\" ({got['how']}): "
                    f"{_pct(share)}, {got.get('release')}"
                ),
            }
        )
    return out, notes
