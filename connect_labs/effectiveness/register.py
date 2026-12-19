"""A country's input register: every input each programme's model ran at there, where it came from, and what Labs did
to it.

Two readings live here, once:

* ``place_input_sources(model, iso3)``: where each of a model's place inputs for a country came from, as
  ``{key: {"value", "source", "year", "basis", "note"}}``. The models now publish this per place
  (``input_sources`` in the vendored spec, read through ``engine.place_input_sources`` when Labs has it); a spec that
  predates it gives only free-text ``notes`` ("Vitamin A coverage from a 2012 survey."), which are read here into the
  same shape, so every page says the same thing either way. ``basis`` is the models' small vocabulary (``BASES``).
* ``fallbacks(model, iso3)``: the inputs that stand on something weaker than a recent national survey or estimate (a
  median of other countries, admin data, a survey ten or more years old, an older survey because the newer one is not
  published, the model's default, a regional figure), each named in words. Footnotes (``footnotes``) read this.

``country(scenario, iso3)`` is the register itself: for one country and each programme in a scenario, every model
input with the model's value, the value this scenario ran at (after Labs' baseline method, the chosen inputs and the
person's own changes), its source, year and basis, and whether Labs changed it; then the counts of people and where
they come from, and the country's results and footnotes. The country page, its JSON and the ``cea_country_inputs``
tool all return this. Numbers are the sizing's (``sizing.market_of``): nothing here works one out.
"""

from __future__ import annotations

import dataclasses
import datetime
import re
from collections.abc import Mapping
from functools import lru_cache

from connect_labs.effectiveness import engine, explore, market, people, provenance

#: How a model input was arrived at, in the models' own vocabulary.
BASES = ("survey", "admin", "modelled", "median", "default", "regional")
#: A survey this many years old or more is said to be old.
OLD_SURVEY_YEARS = 10

#: Which place input a free-text spec note is about: the first phrase (lower case) found in the note names it. Only for
#: specs that predate ``input_sources``.
NOTE_INPUTS: dict[str, tuple[tuple[str, str], ...]] = {
    "chc": (
        ("ors", "ors"),
        ("vitamin a", "vas"),
        ("deworming", "dw_cov"),
        ("worm burden", "worm"),
        ("rotavirus", "rota_gain"),
        ("under-five death", "mort659"),
        ("diarrhoea death", "deaths"),
    ),
    "mbw": (
        ("neonatal", "nmr"),
        ("newborn", "nmr"),
        ("infant", "imr"),
        ("breastfe", "ebf"),
    ),
}
_YEAR = re.compile(r"\b((?:19|20)\d{2})(?:\s*[-–]\s*(\d{2,4}))?\b")
_UNPUBLISHED = ("not published", "not yet published", "unpublished", "newer survey", "newer one")


def _year(text: str) -> int | None:
    """The year a note's figure is from: the end of a span ("2015-16" is 2016)."""
    m = _YEAR.search(text or "")
    if not m:
        return None
    start, end = m.group(1), m.group(2)
    if not end:
        return int(start)
    return int(end) if len(end) == 4 else int(start[:2] + end) if len(end) == 2 else int(start)


def _basis_of(note: str) -> str | None:
    low = note.lower()
    if "median" in low:
        return "median"
    if "admin data" in low or "administrative" in low:
        return "admin"
    if "regional" in low:
        return "regional"
    if "default" in low:
        return "default"
    if "survey" in low:
        return "survey"
    return None


def _source_of(basis: str | None, year: int | None, note: str) -> str | None:
    if basis == "survey":
        return "DHS or MICS survey" + (f" ({year})" if year else "")
    if basis == "admin":
        return "Administrative data" + (f" ({year})" if year else "")
    if basis == "median":
        return "Median of other countries' figures"
    return None


def read_notes(model: str, notes: list[str]) -> dict[str, dict]:
    """A spec's free-text place notes in ``input_sources``' shape (no ``value``: the caller has it). A note that names
    no input is kept under ``""``."""
    out: dict[str, dict] = {}
    for note in notes or []:
        low = note.lower()
        key = next((k for phrase, k in NOTE_INPUTS.get(model, ()) if phrase in low), "")
        basis, year = _basis_of(note), _year(note)
        if key in out:  # a second note on the same input adds to the first
            out[key]["note"] += " " + note
            out[key]["basis"] = out[key]["basis"] or basis
            out[key]["year"] = out[key]["year"] or year
            continue
        out[key] = {"source": _source_of(basis, year, note), "year": year, "basis": basis, "note": note}
    return out


def place_input_sources(model: str, iso3: str) -> dict[str, dict]:
    """Where each of the model's place inputs for a country came from: ``{key: {"value", "source", "year", "basis",
    "note", "read_from"}}``, every place input the spec holds for it. ``read_from`` says whether the models published
    it (``input_sources``) or Labs read it from their notes (``notes``); an input neither speaks of has no source."""
    place = engine.country(model, iso3) or {}
    values = place.get("inputs") or {}
    accessor = getattr(engine, "place_input_sources", None)
    published = (accessor(model, iso3) if accessor else place.get("input_sources")) or {}
    read = read_notes(model, place.get("notes") or [])
    out = {}
    for key, value in values.items():
        if key in published:
            got = published[key] or {}
            out[key] = {
                "value": got.get("value", value),
                "source": got.get("source"),
                "year": got.get("year"),
                "basis": got.get("basis"),
                "note": got.get("note"),
                "read_from": "input_sources",
            }
        elif key in read:
            out[key] = {"value": value, **read[key], "read_from": "notes"}
        else:
            out[key] = {"value": value, "source": None, "year": None, "basis": None, "note": None, "read_from": None}
    return out


def why_weak(entry: dict, today: datetime.date | None = None) -> str | None:
    """Why an input's source is a fallback, in a few words, or None when it is not one."""
    basis, year, note = entry.get("basis"), entry.get("year"), (entry.get("note") or "").lower()
    if basis == "median":
        return "median of other countries used"
    if basis == "admin":
        return f"admin data{f' ({year})' if year else ''}, no survey figure"
    if basis == "default" and "rule" not in (entry.get("source") or "").lower():
        # a default the model's own rule sets (CHC's rotavirus gain is 0 where the vaccine came first) is no fallback
        return "the model's default"
    if basis == "regional":
        return "a regional figure"
    if any(p in note for p in _UNPUBLISHED):
        return f"older survey{f' ({year})' if year else ''}: the newer one is not published"
    if basis == "survey" and year and (today or datetime.date.today()).year - year >= OLD_SURVEY_YEARS:
        return f"survey from {year}, {OLD_SURVEY_YEARS} or more years old"
    return None


def _labels(model: str) -> dict[str, dict]:
    return _labels_at(model, engine.version())


@lru_cache(maxsize=32)
def _labels_at(model: str, version: str) -> dict[str, dict]:
    return {i["key"]: {"label": i["label"]} for i in explore.inputs(model)}


def fallbacks(model: str, iso3: str, today: datetime.date | None = None, replaced: dict | None = None) -> list[dict]:
    """The model's place inputs for a country that rest on a fallback: ``[{"key", "label", "why", "note", "year",
    "source", "basis"}]``, in the spec's order. ``replaced`` (``{key: {"source", "year", "basis", "note"}}``) are the
    inputs the sizing ran on another figure for (Labs' newest survey, ``labs_inputs``): that figure is judged, not the
    spec's."""
    labels = _labels(model)
    out = []
    for key, entry in place_input_sources(model, iso3).items():
        if replaced and key in replaced:
            entry = {**entry, **replaced[key]}
        why = why_weak(entry, today)
        if why:
            out.append(
                {
                    "key": key,
                    "label": (labels.get(key) or {}).get("label", key),
                    "why": why,
                    "note": entry.get("note"),
                    "year": entry.get("year"),
                    "source": entry.get("source"),
                    "basis": entry.get("basis"),
                }
            )
    return out


# ------------------------------------------------------------------------------------------------- the counts


def _count_words(model: str, words: dict) -> list[str]:
    measure = market.UNITS[model].measure
    out = [words["people"]]
    if measure in ("births", "births_lbw"):
        out.append(words["births"])
    if measure == "births_lbw":
        out.append(words["lbw"])
    return out


# ------------------------------------------------------------------------------------------------- the register


def scenario_for_country(scenario, iso3: str):
    """The scenario narrowed to one country, with nothing that changes which inputs a place runs at taken away: the
    places, programmes and every input stay; the Plan section goes (it chooses places, never changes one)."""
    # the country whole, or the regions chosen in it (``Scenario.narrowed_to``)
    from connect_labs.effectiveness.scenario import Plan

    return dataclasses.replace(scenario.narrowed_to(iso3), plan=Plan())


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return abs(float(a) - float(b)) <= 1e-9 * max(abs(float(a)), abs(float(b)), 1.0)


def _span(values: list) -> tuple:
    got = [v for v in values if v is not None]
    if not got:
        return None, None, None
    lo, hi = min(got), max(got)
    return (lo if _same(lo, hi) else None), lo, hi


def _choice_label(model: str, key: str, settings) -> str | None:
    from connect_labs.effectiveness import choices

    for s in choices.CHOICES:
        if model not in s.models or s.key not in settings:
            continue
        if key in s.option(settings[s.key]).sets.get(model, {}):
            return f"chosen: {s.label} ({s.option(settings[s.key]).label})"
    return None


def _inputs(model: str, scenario, rows: list[dict], applied: dict) -> list[dict]:
    """Every model input for the programme: the model's value for the country, the value(s) the scenario ran at,
    the source and what changed it."""
    sources_by_key = place_input_sources(model, rows[0]["iso3"]) if rows else {}
    country_inputs = (engine.country(model, rows[0]["iso3"]) or {}).get("inputs") or {} if rows else {}
    chosen_sets = applied.get("chosen_inputs") or {}
    user = scenario.inputs_for(model)
    ran_by_key: dict[str, list] = {}
    how_by_key: dict[str, list] = {}
    for r in rows:
        for b in r.get("baseline_inputs") or []:
            ran_by_key.setdefault(b["key"], []).append(b["value"])
            how_by_key.setdefault(b["key"], []).append(b)
        for n in r.get("input_notes") or []:
            if n.get("kind") == "later":
                ran_by_key.setdefault("later", []).append(n["value"])
                how_by_key.setdefault("later", []).append(
                    {"source": "chosen", "method": "richmond", "how": n.get("how") or "", "fallback": n["fallback"]}
                )
    out = []
    for i in explore.inputs(model):
        k = i["key"]
        model_value = country_inputs.get(k, i["value"])
        if k in ran_by_key:
            ran = ran_by_key[k]
        else:
            ran = [user.get(k, chosen_sets.get(k, model_value))]
        one, lo, hi = _span(ran)
        how = how_by_key.get(k, [])
        changed_by = None
        if k in user:
            changed_by = "this scenario"
        elif k == "later" and how:
            changed_by = _choice_label(model, "later", scenario.values()) or "chosen: MBW later children (per country)"
        elif k in chosen_sets:
            changed_by = _choice_label(model, k, scenario.values()) or "chosen"
        elif how:
            kinds = {b.get("source") for b in how}
            if kinds & {"scenario"}:
                changed_by = "this scenario"
            elif kinds & {"labs"}:
                changed_by = "Labs' own place figure"
            elif kinds & {"labs_national"}:
                changed_by = "Labs' own figure"
            elif kinds & {"labs_fallback"}:
                changed_by = "Labs' fallback"
            elif model == "kc" and k == "post_ref" and any(b.get("method") != "model" for b in how):
                changed_by = "risk by place (Labs)"
            elif kinds - {"model"}:
                b = next(b for b in how if b.get("source") != "model")
                changed_by = f"baseline method: {b.get('method')} ({b.get('release') or b.get('source')})"
        src = sources_by_key.get(k) or {}
        labs = next((b for b in how if b.get("source") in ("labs_national", "labs_fallback")), None)
        if labs:
            # the figure ran at is Labs' own (its newest survey, its own store, or its labelled fallback), so that is
            # the source a reader checks (``labs_inputs``)
            src = {
                **src,
                "source": labs.get("release"),
                "year": (
                    labs.get("year")
                    if labs.get("year") is not None or labs["source"] == "labs_fallback"
                    else _year(labs.get("release") or "") or src.get("year")
                ),
                "basis": labs.get("basis") or "survey",
                "note": labs.get("how"),
                "read_from": "labs_fallback" if labs["source"] == "labs_fallback" else "labs",
                "rule": labs.get("rule"),
                "rule_version": labs.get("rule_version"),
                "candidates": labs.get("candidates"),
                "alternatives": labs.get("alternatives"),
            }
        moved = changed_by is not None and not (one is not None and _same(one, model_value))
        # every value's provenance in the one shape (``provenance.record``): source, rule, candidates, the registered
        # assumptions applied to it and what each other rule would give
        steps = [a for b in how for a in (b.get("assumptions") or [])]
        if src.get("read_from") not in ("labs", "labs_fallback") and k in country_inputs and not steps:
            steps = ["spec_figure"]
        method = next((b["rule_ref"] for b in how if b.get("rule_ref")), None)  # a mortality input's baseline method
        prov = provenance.record(
            value=one,
            source=src.get("source"),
            year=src.get("year"),
            rule=src.get("rule") or method,
            candidates=src.get("candidates"),
            assumptions=[a for a in steps if a in provenance.ASSUMPTIONS],
            alternatives=src.get("alternatives"),
        )
        out.append(
            {
                "key": k,
                "label": i["label"],
                "group": i["group"],
                "block": i["block"],
                "format": i.get("format"),
                "unit": i.get("unit"),
                "model_value": model_value,
                "model_value_is": "country" if k in country_inputs else "default",
                "ran_at": one,
                "ran_low": lo if one is None else None,
                "ran_high": hi if one is None else None,
                "source": src.get("source"),
                "year": src.get("year"),
                "basis": src.get("basis"),
                "note": src.get("note"),
                "read_from": src.get("read_from"),
                # a survey input: the rule that picked it and the surveys it chose from (``labs_inputs.choose``)
                **(
                    {"rule": src["rule"], "candidates": src.get("candidates"), "rule_text": rule_text(src)}
                    if src.get("rule")
                    else {}
                ),
                "provenance": prov,
                "assumption_labels": provenance.labels(prov["assumptions"]),
                "where": i.get("where"),
                "weak": why_weak(src) if src else None,
                "labs_changed": bool(moved),
                "changed_by": changed_by if moved else None,
                "how": "; ".join(dict.fromkeys(b.get("how") for b in how if b.get("how"))) or None,
            }
        )
    return out


def _counts(model: str, rows: list[dict], dials: dict) -> dict:
    people = [r.get("units_all") for r in rows]
    counted = [p for p in people if p is not None]
    return {
        "measure": market.UNITS[model].measure,
        "noun": market.UNITS[model].noun,
        "present": sum(counted) if counted else None,
        "reach_pct": dials.get("reach"),
        "reached": sum(r["units"] for r in rows if r.get("units") is not None) if counted else None,
        "places": len(rows),
        "sized_at": next((r.get("sized_at") for r in rows if r.get("sized_at")), None),
        "sized_by": next((r.get("sized_by") for r in rows if r.get("sized_at")), None),
        # regions its survey has no figure for: the country row says how many, or each is a row of its own
        "unsurveyed": next((r["unsurveyed"]["regions"] for r in rows if r.get("unsurveyed")), None)
        or sum(1 for r in rows if r.get("sized_at") == "unsurveyed_region"),
        "regional_proxy": any(r.get("regional_proxy") for r in rows),
        "partial": any(r.get("partial") for r in rows),
        "births_vs_wpp": next((r.get("births_vs_wpp") for r in rows if r.get("births_vs_wpp") is not None), None),
        "births_off": any(r.get("births_off") for r in rows),
    }


def rule_text(src: Mapping) -> str:
    """One line for the country page: the rule (and its version) that picked a value, every candidate it chose from,
    and what each other registered rule would give."""
    from connect_labs.effectiveness import labs_inputs

    parts = []
    for c in src.get("candidates") or []:
        se = f" ±{1.96 * c['se']:.1f}" if c.get("se") is not None else ""
        used = f", weight {c['weight']:.0%}" if c.get("used") and c.get("weight", 1) < 1 else ""
        mark = "used" if c.get("used") else "not used"
        kind = ", modelled" if c.get("modelled") else ""
        parts.append(f"{c.get('release')} {100 * c['value']:.1f}%{se} ({mark}{used}{kind})")
    rule = labs_inputs.RULE_LABELS.get(src.get("rule"), src.get("rule"))
    version = f" (v{src['rule_version']})" if src.get("rule_version") else ""
    alts = [
        f"{labs_inputs.RULE_LABELS.get(k, k)} {100 * v:.1f}%"
        for k, v in (src.get("alternatives") or {}).items()
        if k != src.get("rule")
    ]
    return (
        f"Rule: {rule}{version}."
        + (f" Figures held: {'; '.join(parts)}." if parts else "")
        + (f" Other rules would give: {', '.join(alts)}." if alts else "")
    )


def _replaced(rows: list[dict]) -> dict:
    """The inputs a country's rows ran on Labs' newest survey for (``labs_inputs``), in ``fallbacks``' shape."""
    return {
        n["input"]: {
            "source": n.get("release"),
            "year": n.get("year"),
            "basis": n.get("basis") or "survey",
            "note": n.get("how") if n.get("labs_fallback") else None,
        }
        for r in rows
        for n in r.get("input_notes") or []
        if n.get("kind") == "labs_input" and not n.get("fallback")
    }


def country(scenario, iso3: str, *, label: str | None = None, sizing_of=None) -> dict:
    """The register of one country under a scenario (see the module's docstring). ``sizing_of`` is the sizing to use
    (``sizing.market_of`` by default; a test may pass its own)."""
    from connect_labs.effectiveness import bycountry, compare, sizing

    iso3 = iso3.upper()
    narrowed = scenario_for_country(scenario, iso3)
    payload = (sizing_of or sizing.market_of)(narrowed)
    table = bycountry.of_scenario(payload)
    row = next((r for r in table["rows"] if r["iso3"] == iso3), None)
    words = people.counts_sources()
    programmes = []
    for m in payload["models"]:
        rows = [r for r in m["rows"] if r["iso3"] == iso3]
        col = next(c for c in table["columns"] if c["model"] == m["model"])
        programmes.append(
            {
                "model": m["model"],
                "programme": compare.programme(m["model"]),
                "noun": m["noun"],
                "dials": m.get("dials") or {},
                "effect_factor": (m.get("applied") or {}).get("effect_factor"),
                "places": [
                    {
                        "name": r["name"],
                        "multiple": r["multiple"],
                        "clears_bar": r["clears_bar"],
                        "people": r["units"],
                        "cost": r["market_usd"],
                        "deaths_averted": r["deaths_averted"],
                        "cost_per_person": r["cost_per_person"],
                        "risk": r.get("risk"),
                        "risk_basis": r.get("risk_basis"),
                        "source_bracket": (r.get("source_bracket") or {}).get("text"),
                    }
                    for r in rows
                ],
                "result": (row or {}).get("cells", {}).get(col["key"]),
                "inputs": _inputs(m["model"], scenario, rows, m.get("applied") or {}) if rows else [],
                "counts": {
                    **_counts(m["model"], rows, m.get("dials") or {}),
                    "words": _count_words(m["model"], words),
                },
                "fallbacks": fallbacks(m["model"], iso3, replaced=_replaced(rows)),
                "choices": col.get("choices") or [],
                "column_notes": col.get("notes") or [],
            }
        )
    not_sized = next((e for e in payload["selection"].get("not_sized", []) if e["iso3"] == iso3), None)
    name = (row or {}).get("country") or (not_sized or {}).get("name") or iso3
    return {
        "iso3": iso3,
        "country": name,
        "scenario": label,
        "link": scenario.to_params(),
        "bar": payload["bar"],
        "sized": row is not None and not (row.get("missing")),
        "not_sized": not_sized,
        "programmes": programmes,
        "notes": table["notes"],
        "row_notes": (row or {}).get("notes", []),
        "table_notes": table.get("table_notes", []),
        # what the country's own notes say, in a few words, beside its name
        "row_note_shorts": [n["short"] for n in table["notes"] if n["n"] in (row or {}).get("notes", [])],
        "choices_used": payload["choices"]["used"],
        "baseline": payload["choices"]["baseline"]["label"],
        "counts_sources": words,
        "model_version": engine.describe(),
    }
