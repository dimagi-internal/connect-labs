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

Which inputs move, and which stay on the spec (``MAPPED``, ``LEFT_ON_SPEC``):

* CHC ``ors``, ``vas``, ``dw_cov`` and MBW ``ebf`` are the same survey measures the spec's own sources name (DHS
  CH_DIAT_C_ORS, CN_MIAC_C_VAS, CN_MIAC_C_DWM, CN_BFSS_C_EBF; the spec's ORS is "given ORS", the UNICEF / DHS measure,
  not ORS and zinc). The database holds a percent; the model takes a share, so it is divided by 100.
* Mortality (CHC ``deaths`` and ``mort659``, MBW ``nmr`` and ``imr``) is the baseline method's job (``sources``:
  newest, latest, average, conservative, projected), named on every page; it is not touched here.
* CHC ``rota_gain`` is the model's own rule (vaccine introduction against the death rate's year) and ``worm`` is
  GiveWell's worm-burden workbook: Labs holds no equivalent of either.

Newest wins: Labs' figure is used unless the spec's own survey is clearly newer (``NEWER_BY`` years or more: a MICS
the DHS Program's API does not carry), in which case the spec stands and says why. A survey's fieldwork spans two
years and the two sides date it differently (Ethiopia's 2024-25 DHS is 2024 in the database and 2025 in the spec), so
a year's difference is the same survey. A country the database holds nothing for keeps the spec's figure, labelled.

A territory with its own survey figure keeps it (``people.attach_risk``, the territory recipes in ``baseline``); a
territory without one, and every country, takes the country's figure from here.

Pure: no Django. The figures themselves are read by ``baseline.labs_national``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

#: The link key, its values and the default.
KEY = "inputs_from"
LABS = "labs"
MODEL = "model"
OPTIONS = (LABS, MODEL)
DEFAULT = LABS
#: The spec's figure stands over Labs' only when its survey is at least this many years newer.
NEWER_BY = 2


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

#: The place inputs deliberately left on the spec, and why (shown on the Inputs and sources page and the docs).
LEFT_ON_SPEC: dict[str, dict[str, str]] = {
    "chc": {
        "deaths": "Mortality: chosen by the baseline method (UN IGME / IHME GBD), not by this setting.",
        "mort659": "Worked out from UN IGME under-five and infant mortality; the baseline method's series.",
        "rota_gain": "The model's own rule (rotavirus vaccine year against the death rate's year); no survey measure.",
        "worm": "GiveWell's worm-burden workbook; Labs holds no worm prevalence equivalent.",
        "scaling": "A switch on the death rate (1 = as entered), not a country figure.",
        "rota_on": "A switch for the rotavirus adjustment, not a country figure.",
    },
    "mbw": {
        "nmr": "Mortality: chosen by the baseline method (UN IGME / IHME GBD), not by this setting.",
        "imr": "Mortality: chosen by the baseline method, as a pair with newborn mortality.",
    },
    "kc": {},
}

INDICATORS = tuple(dict.fromkeys(m.indicator for by in MAPPED.values() for m in by.values()))


def keys_for(model: str) -> dict[str, Mapped]:
    return MAPPED.get(model, {})


# ---------------------------------------------------------------------------------------------------- settings


def from_params(params: Mapping[str, str]) -> dict[str, str]:
    """``{KEY: "model"}`` when a link asks for the published model's figures, else nothing (the default)."""
    v = str(params.get(KEY) or "").strip().lower()
    return {KEY: MODEL} if v == MODEL else {}


def on(settings: Mapping[str, str]) -> bool:
    """True when Labs' newest figures are used (the default)."""
    return str(settings.get(KEY) or DEFAULT) != MODEL


LABELS = {
    LABS: "Labs' newest data (DHS national surveys, newest per country)",
    MODEL: "The published model's figures (as connect-cea-models vendored them)",
}


def label(settings: Mapping[str, str]) -> str:
    return LABELS[LABS if on(settings) else MODEL]


# ---------------------------------------------------------------------------------------------------- deciding


def _pct(v: float) -> str:
    return f"{v * 100:.1f}%"


def pick(model: str, key: str, spec_value: float | None, spec_source: Mapping | None, held: Mapping | None) -> dict:
    """The figure one input runs at in one country, and the note that says where it came from.

    ``spec_value`` / ``spec_source`` are the spec's figure and its ``input_sources`` entry; ``held`` is Labs' newest
    national figure for the input's indicator (``baseline.labs_national``: ``{"value" (percent), "year", "source",
    "release", "survey_id", "url"}``) or None. Returns a note: ``{"kind": "labs_input", "input", "value", "fallback",
    ...}``; ``fallback`` True means the spec's figure stands."""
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
    value = float(held["value"]) * m.scale
    year = held.get("year")
    if spec_value is not None and spec_year and year and spec_year - year >= NEWER_BY:
        return {
            **base,
            "value": spec_value,
            "fallback": True,
            "source": "model",
            "release": spec_from,
            "year": spec_year,
            "labs_value": value,
            "labs_year": year,
            "how": f"The published model's survey is newer than Labs' ({held.get('release')}, {year}, "
            f"{_pct(value)}): {model_words} is used.",
        }
    same = spec_value is not None and abs(value - spec_value) < 0.0005
    return {
        **base,
        "value": value,
        "fallback": False,
        "source": held.get("source") or "dhs_national",
        "release": held.get("release"),
        "year": year,
        "survey_id": held.get("survey_id"),
        "url": held.get("url"),
        "how": f"Labs' newest national survey figure, {held.get('release')} ({m.dhs_id}): {_pct(value)}"
        + ("" if same else f"; {model_words}")
        + ".",
    }


def apply(
    model: str,
    inputs: dict,
    held: Mapping[str, Mapping] | None,
    spec_inputs: Mapping[str, float],
    spec_sources: Mapping[str, Mapping],
    *,
    local: frozenset | set = frozenset(),
    trust: float = 1.0,
) -> tuple[dict, list[dict]]:
    """``inputs`` with each mapped input on Labs' newest national figure (``pick``), and a note per input. ``held`` is
    the country's figures by indicator. ``local`` names inputs the place already took from its own (territory) survey
    figure: those are left as they are. ``trust`` (0-1) pulls Labs' figure toward the published model's, as a
    country's own figures are pulled under the scenario's trust."""
    out = dict(inputs)
    notes = []
    for key, m in keys_for(model).items():
        if key in local:
            continue
        note = pick(model, key, spec_inputs.get(key), spec_sources.get(key), (held or {}).get(m.indicator))
        if not note["fallback"]:
            v = note["value"]
            anchor = spec_inputs.get(key)
            if anchor is not None and trust < 1.0:
                v = anchor + trust * (v - anchor)
                note = {**note, "value": v}
            out[key] = v
        notes.append(note)
    return out, notes
