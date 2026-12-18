"""One row per country: a scenario's programmes, or a group's scenarios, side by side, with their footnotes.

``sizing.market_of`` answers per (place, programme). A reader comparing programmes, or scenarios, wants one row per
country with a column group for each: the multiple (and whether it clears the bar), the people reached, the cost a
year and the deaths averted. This module reshapes that answer, and nothing else: every number is the sizing's, and a
country sized as several territories adds up its territories (people, cost and deaths summed; the multiple blended by
spend, as ``market.blended_multiple`` blends a programme's).

* ``of_scenario(payload)``: one column group per programme of one scenario. The programmes add up, so a row's deaths
  are their sum.
* ``of_group(items)``: one column group per (scenario, programme) of a scenario group, headed with the programme and
  the scenario's short name ("MBW — with 30 Nov deep-dive changes"). Scenarios may run on different places: a country
  missing from one shows no figures there, with a footnote saying why. Scenarios are alternatives, so nothing is added
  across them.

Both give the same shape (``build``): ``columns``, ``rows`` (each with its cells by column, its best column and its
footnote markers), ``totals`` per column (with the part that clears the bar) and ``notes``, every footnote numbered
once (``footnotes``). ``csv_rows`` lays the same table out for a spreadsheet, footnotes at the end. Pure: no Django.
"""

from __future__ import annotations

import re

from connect_labs.effectiveness import compare, footnotes, market, register
from connect_labs.effectiveness.footnotes import Book, Note

#: What a row carries from the sizing, for a cached copy of an answer (``compact``): the fields the table and its
#: footnotes read.
ROW_FIELDS = (
    "key",
    "iso3",
    "country",
    "name",
    "units",
    "units_all",
    "market_usd",
    "deaths_averted",
    "multiple",
    "modelled",
    "clears_bar",
    "cost_per_person",
    "partial",
    "regional_proxy",
    "sized_at",
    "sized_by",
    "unsurveyed",
    "births_off",
    "births_vs_wpp",
    "far_from_country",
    "risk",
    "risk_basis",
)

#: The shape ``compact`` caches; bump it when a field a footnote reads is added, so a cached copy is not read short.
SHAPE = 3

SORTS = (("multiple", "Best multiple"), ("deaths", "Most deaths averted"))


def compact(payload: dict) -> dict:
    """The part of ``sizing.market_of``'s answer the table reads, small enough to cache for every scenario of a
    group."""
    return {
        "bar": payload["bar"],
        "link": payload["link"],
        "choices": {"used": payload["choices"]["used"]},
        "selection": {"not_sized": payload["selection"].get("not_sized", [])},
        "models": [
            {
                "model": m["model"],
                "noun": m["noun"],
                "totals": m["totals"],
                "plan": bool(m.get("plan")),
                "rows": [
                    {
                        **{k: r.get(k) for k in ROW_FIELDS},
                        "input_notes": [
                            {k: n.get(k) for k in ("kind", "fallback", "derived", "input", "release", "year")}
                            for n in r.get("input_notes") or []
                        ],
                        "source_bracket": (
                            {k: r["source_bracket"].get(k) for k in ("text", "disagree", "disagreement")}
                            if r.get("source_bracket")
                            else None
                        ),
                    }
                    for r in m["rows"]
                ],
            }
            for m in payload["models"]
        ],
    }


def _used(payload: dict, model: str) -> list[str]:
    """The chosen inputs a programme of this answer ran under, where they differ from the models as published."""
    from connect_labs.effectiveness import choices, explore
    from connect_labs.effectiveness.scenario import Scenario

    try:
        sc = Scenario.from_params(payload["link"])
    except explore.ExploreError:
        return list(payload["choices"]["used"])
    return choices.phrases(sc.values(), sc.baseline.place_risk, [model])


def _baseline_moot(payload: dict, model: str) -> bool:
    """True where the baseline method moves nothing in this programme: KC with risk by place off (its risk is the
    model's 13% everywhere, and the baseline method only moves the newborn mortality that scales it by place)."""
    from connect_labs.effectiveness import explore
    from connect_labs.effectiveness.scenario import Scenario

    if model != "kc":
        return False
    try:
        return not Scenario.from_params(payload["link"]).baseline.place_risk
    except explore.ExploreError:
        return False


def _columns_of(payload: dict, *, key_prefix: str = "", label=None, scenario: dict | None = None) -> list[dict]:
    out = []
    for m in payload["models"]:
        code = footnotes.programme_code(m["model"])
        out.append(
            {
                "key": f"{key_prefix}{m['model']}",
                "model": m["model"],
                "code": code,
                "programme": compare.programme(m["model"]),
                "label": label(code) if label else compare.programme(m["model"]),
                "noun": m["noun"],
                "bar": payload["bar"],
                "rows": m["rows"],
                "model_totals": m["totals"],
                "planned": bool(m.get("plan")),
                # a country is a row only when someone asked for it by name, not when it is merely below the threshold
                "not_sized": (
                    payload["selection"].get("not_sized", [])
                    if payload["link"].get("iso") or payload["link"].get("regions")
                    else []
                ),
                "choices": _used(payload, m["model"]),
                "baseline_moot": _baseline_moot(payload, m["model"]),
                **(scenario or {}),
            }
        )
    return out


def of_scenario(payload: dict) -> dict:
    """One row per country of one scenario's answer, a column group per programme."""
    return build(_columns_of(payload), additive=True)


def short_label(code: str, short: str) -> str:
    """A group column's heading: the programme's code and the scenario's short name, the code not said twice."""
    rest = short.strip()
    for lead in (code, compare.programme(code.lower())):
        if rest.upper().startswith(lead.upper()):
            rest = rest[len(lead) :].lstrip(" ,:—-·").strip()
    return f"{code} — {rest}" if rest else code


def of_group(items: list[dict]) -> dict:
    """``items``: the group's scenarios in order, ``[{"id", "name", "short", "payload"}]`` (``payload`` the scenario's
    answer, full or ``compact``) or ``{"id", "name", "short", "models", "error"}`` for one that cannot be run. One row
    per country, a column group per scenario and programme."""
    cols = []
    for it in items:
        scenario = {"scenario_id": it["id"], "scenario_name": it["name"], "scenario_short": it["short"]}
        if it.get("error"):
            for model in it.get("models") or ["chc"]:
                code = footnotes.programme_code(model)
                cols.append(
                    {
                        "key": f"s{it['id']}.{model}",
                        "model": model,
                        "code": code,
                        "programme": compare.programme(model),
                        "label": short_label(code, it["short"]),
                        "noun": market.UNITS[model].noun,
                        "bar": None,
                        "rows": [],
                        "model_totals": None,
                        "planned": False,
                        "not_sized": [],
                        "choices": [],
                        "error": it["error"],
                        **scenario,
                    }
                )
            continue
        cols.extend(
            _columns_of(
                it["payload"],
                key_prefix=f"s{it['id']}.",
                label=lambda code, short=it["short"]: short_label(code, short),
                scenario=scenario,
            )
        )
    return build(cols, additive=False)


# --------------------------------------------------------------------------------------------------- building


def _sum(values):
    got = [v for v in values if v is not None]
    return sum(got) if got else None


def _cell(col: dict, rows: list[dict]) -> dict:
    """One programme's figures in one country: the place itself, or its territories added up."""
    counted = [r for r in rows if r.get("market_usd") is not None]
    if len(rows) == 1:
        r = rows[0]
        multiple, clears = r.get("multiple"), bool(r.get("clears_bar"))
    else:
        multiple = market.blended_multiple(counted)
        clears = multiple is not None and col["bar"] is not None and multiple >= col["bar"]
    modelled = any(r.get("modelled", True) for r in rows)
    return {
        "multiple": multiple if modelled else None,
        "clears": bool(clears and modelled),
        "modelled": modelled,
        "people": _sum(r.get("units") for r in rows),
        "floor": any(r.get("partial") or r.get("units") is None for r in rows),
        "cost": _sum(r.get("market_usd") for r in rows),
        "deaths": _sum(r.get("deaths_averted") for r in rows),
        "cost_per_person": rows[0].get("cost_per_person") if len(rows) == 1 else None,
        "places": len(rows),
        "clearing_places": sum(1 for r in rows if r.get("clears_bar")),
        "missing": False,
    }


def _totals(col: dict) -> dict | None:
    t = col.get("model_totals")
    if not t:
        return None
    clearing = [r for r in col["rows"] if r.get("clears_bar") and r.get("market_usd") is not None]
    return {
        "people": t["units"],
        "cost": t["market_usd"],
        "deaths": t["deaths_averted"],
        "multiple": t["multiple"],
        "places": t["places"],
        "countries": len({r["iso3"] for r in col["rows"]}),
        "floor": t["is_floor"],
        "clearing": {
            "places": t["clearing_countries"],
            "countries": len({r["iso3"] for r in clearing}),
            "people": t["clearing_units"],
            "cost": t["clearing_usd"],
            "deaths": sum(r["deaths_averted"] or 0 for r in clearing),
        },
    }


def _baseline_phrase(p: str) -> bool:
    # the baseline method's phrase ("Baseline: Blend of …"); a projection of counts moves every programme
    return p.startswith("Baseline: ") and "project" not in p


def shared_choices(cols: list[dict]) -> list[str]:
    """The chosen inputs every column runs under (the baseline method a whole group shares, say): said once in the
    table's caption, not as a footnote on each column. A chosen input only some columns use stays a column note. A
    column the baseline method moves nothing in (``baseline_moot``: KC with its flat risk) does not stop the baseline
    being shared. Nothing is shared by a single column (its notes already say it once)."""
    ran = [c for c in cols if not c.get("error")]
    if len(ran) < 2:
        return []
    seen: list[str] = []
    for c in ran:
        seen.extend(p for p in c["choices"] if p not in seen)
    out = []
    for p in seen:
        has = [c for c in ran if p in c["choices"]]
        rest = [c for c in ran if p not in c["choices"]]
        if len(has) >= 2 and all(_baseline_phrase(p) and c.get("baseline_moot") for c in rest):
            out.append(p)
    return out


def caption(shared: list[str], cols: list[dict]) -> str:
    """The line under the table's heading naming what the columns share ("Every column runs under: Baseline: Blend of
    published estimates (UN IGME, IHME GBD 2023)."), naming any column the shared baseline moves nothing in. Blank when
    nothing is shared."""
    if not shared:
        return ""
    ran = [c for c in cols if not c.get("error")]
    every = [p for p in shared if all(p in c["choices"] for c in ran)]
    partial = [p for p in shared if p not in every]
    out = []
    if every:
        out.append(f"{'Both columns run' if len(ran) == 2 else 'Every column runs'} under: {'; '.join(every)}.")
    if partial:
        moot = [c for c in ran if any(p not in c["choices"] for p in partial)]
        names = ", ".join(c["label"] for c in moot)
        out.append(
            f"Every column except {names} runs under: {'; '.join(partial)}. {names} uses no baseline figure: "
            f"{'its' if len(moot) == 1 else 'their'} risk is the model's 13% everywhere."
        )
    return " ".join(out)


def _over_places(col: dict, mine: list[dict], got: list[Note], cell: dict) -> list[Note]:
    """The notes of a country sized as several territories, said once for the country rather than once per
    territory: whether the country's blended figure clears the bar (not whether one territory does), one "sources
    disagree" (the published estimates are the country's) and one "births far from the UN's"."""
    out = [n for n in got if n.key not in ("below_bar", "sources_disagree", "births_off")]
    lead = []
    if cell["modelled"] and cell["multiple"] is not None and col["bar"] is not None:
        if not cell["clears"]:
            lead.append(footnotes.below_bar(col["bar"]))
        elif any(r.get("multiple") is not None and not r.get("clears_bar") for r in mine):
            lead.append(footnotes.some_below(col["bar"]))
    if any(n.key == "sources_disagree" for n in got):
        over = [
            (r.get("source_bracket") or {}).get("disagreement")
            for r in mine
            if (r.get("source_bracket") or {}).get("disagree")
        ]
        out.append(footnotes.disagree_over_places(col["code"], over))
    if any(n.key == "births_off" for n in got):
        out.append(footnotes.births_off_over_places([r.get("births_vs_wpp") for r in mine if r.get("births_off")]))
    return lead + out


#: Words in a scenario's short name that name the baseline every column of a group shares (said once in the caption),
#: or only pad a variant out: dropped from the short label.
_PADDING = (
    re.compile(r"\bblend(?:ed)?\b[^,;()]*", re.I),
    re.compile(r"\b(?:UN\s+)?IGME\b[^,;()]*", re.I),
    re.compile(r"\b(?:IHME\s+)?GBD\b[^,;()]*", re.I),
    re.compile(r"^\s*with\s+", re.I),
    re.compile(r"\s+changes?\s*$", re.I),
    re.compile(r"\bthe\s+model's\s+|\bmodel's\s+", re.I),
)
_SHORTER = ((re.compile(r"\bscaled\s+by\s+place\b", re.I), "by place"), (re.compile(r"\s+risk\s*$", re.I), ""))
#: The longest variant shown in full in a short label; a longer one is cut at a word, with the full name on hover.
VARIANT_MAX = 22


def variant(rest: str, own_choices: list[str]) -> str:
    """The few words that tell one scenario of a programme from another, from its short name with the programme
    already dropped: "with 30 Nov deep-dive changes" -> "30 Nov deep-dive", "model's flat 13% risk" -> "flat 13%",
    "risk scaled by place, blend IGME + GBD" -> "risk by place". A name that says nothing but the shared baseline is
    the programme as published (when it runs under no chosen input of its own)."""
    v = rest
    for pat in _PADDING:
        v = pat.sub("", v)
    for pat, to in _SHORTER:
        v = pat.sub(to, v)
    v = re.sub(r"\s+", " ", v).strip(" ,;:—–-·+")
    if not v:
        return "" if own_choices else "published"
    if len(v) > VARIANT_MAX:
        cut = v[:VARIANT_MAX].rsplit(" ", 1)[0].rstrip(" ,;:—–-·+")
        v = (cut or v[:VARIANT_MAX]) + "…"
    return v


def short_labels(cols: list[dict], shared: list[str] = ()) -> dict[str, str]:
    """Each column's short label, for the narrow places a full heading does not fit (the best column, a tooltip, a
    CSV cell): the programme's code, and where a table has more than one column of a programme (a group's
    alternatives), the variant that tells them apart ("MBW (published)", "KC (flat 13%)")."""
    per: dict[str, int] = {}
    for c in cols:
        per[c["code"]] = per.get(c["code"], 0) + 1
    out = {}
    for c in cols:
        if per[c["code"]] < 2 or not c.get("scenario_short"):
            out[c["key"]] = c["code"] if per[c["code"]] < 2 and c.get("scenario_short") else c["label"]
            continue
        rest = c["label"][len(c["code"]) :].lstrip(" —") if c["label"].startswith(c["code"]) else c["label"]
        v = variant(rest, [p for p in c.get("choices") or [] if p not in shared])
        out[c["key"]] = f"{c['code']} ({v})" if v else c["code"]
    if len(set(out.values())) < len(out):  # two variants read the same: fall back to the headings
        for c in cols:
            if list(out.values()).count(out[c["key"]]) > 1:
                out[c["key"]] = c["label"]
    return out


def alternatives(cols: list[dict]) -> bool:
    """True where the table holds more than one column of a programme: a group's alternative versions of it."""
    codes = [c["code"] for c in cols if not c.get("error")]
    return len(codes) != len(set(codes))


def alternatives_caption(cols: list[dict]) -> str:
    """What a group table with several columns of one programme should be read as: alternatives, so the highest
    multiple picks among them and nothing adds across them."""
    seen: dict[str, int] = {}
    for c in cols:
        if not c.get("error"):
            seen[c["code"]] = seen.get(c["code"], 0) + 1
    twice = [code for code, n in seen.items() if n > 1]
    names = " and ".join(twice) if len(twice) < 3 else ", ".join(twice[:-1]) + " and " + twice[-1]
    return (
        f"Columns of the same programme ({names}) are alternative versions of it, not extra programmes: "
        "“Highest multiple” picks the highest among the columns, it does not add them, and hovering it gives the "
        "highest for each programme."
    )


def build(cols: list[dict], *, additive: bool) -> dict:
    """The table: ``cols`` (each with its sizing ``rows``, ``bar``, ``not_sized`` and ``chosen inputs``) laid out one
    row per country. See the module's docstring."""
    book = Book()
    names: dict[str, str] = {}
    for c in cols:
        for r in c["rows"]:
            names.setdefault(r["iso3"], r.get("country") or r["name"])
    for c in cols:
        for e in c["not_sized"]:
            names.setdefault(e["iso3"], e["name"])

    weak_cache: dict = {}

    def weak(model, iso3, mine):
        # an input the sizing ran on Labs' newest survey is judged on that survey, not the spec's (``labs_inputs``)
        replaced = {
            n["input"]: {"source": n.get("release"), "year": n.get("year"), "basis": "survey", "note": None}
            for r in mine
            for n in r.get("input_notes") or []
            if n.get("kind") == "labs_input" and not n.get("fallback")
        }
        key = (model, iso3, tuple(sorted((k, v["source"], v["year"]) for k, v in replaced.items())))
        if key not in weak_cache:
            got = register.fallbacks(model, iso3, replaced=replaced) if replaced else register.fallbacks(model, iso3)
            weak_cache[key] = footnotes.for_inputs(model, got)
        return weak_cache[key]

    shorts = short_labels(cols, shared_choices(cols))
    code_of = {c["key"]: c["code"] for c in cols}
    alt = not additive and alternatives(cols)

    # the cells and the notes behind each, before anything is numbered
    rows = []
    for iso3, name in names.items():
        cells, notes, row_notes = {}, {}, []
        for c in cols:
            mine = [r for r in c["rows"] if r["iso3"] == iso3]
            if c.get("error"):
                cells[c["key"]], notes[c["key"]] = None, []
                continue
            if not mine:
                entry = next((e for e in c["not_sized"] if e["iso3"] == iso3), None)
                cells[c["key"]] = {"missing": True}
                notes[c["key"]] = [footnotes.not_in(c.get("scenario_short") or "", entry)]
                continue
            cells[c["key"]] = _cell(c, mine)
            got: list[Note] = []
            for r in mine:
                got.extend(footnotes.for_row(c["model"], r, c["bar"]))
            if len(mine) > 1:
                got = _over_places(c, mine, got, cells[c["key"]])
            if cells[c["key"]]["modelled"]:
                got.extend(weak(c["model"], iso3, mine))
            notes[c["key"]] = [n for n in got if n.scope == "cell"]
            row_notes.extend(n for n in got if n.scope == "row")
        valued = [(k, v) for k, v in cells.items() if v and not v.get("missing") and v.get("multiple") is not None]
        best = max(valued, key=lambda kv: kv[1]["multiple"], default=None)
        per_programme = []
        if alt:
            for code in dict.fromkeys(c["code"] for c in cols):
                mine_v = [(k, v) for k, v in valued if code_of[k] == code]
                if mine_v:
                    k, v = max(mine_v, key=lambda kv: kv[1]["multiple"])
                    per_programme.append(
                        {
                            "code": code,
                            "column": k,
                            "short": shorts[k],
                            "multiple": v["multiple"],
                            "clears": v["clears"],
                        }
                    )
        deaths = [v["deaths"] for v in cells.values() if v and v.get("deaths") is not None]
        rows.append(
            {
                "iso3": iso3,
                "country": name,
                "cells": cells,
                "_notes": notes,
                "_row_notes": row_notes,
                "best": (
                    {
                        "column": best[0],
                        "label": next(c["label"] for c in cols if c["key"] == best[0]),
                        "short": shorts[best[0]],
                        "multiple": best[1]["multiple"],
                        "clears": best[1]["clears"],
                    }
                    if best
                    else None
                ),
                "best_per_programme": per_programme,
                "deaths": (sum(deaths) if additive else max(deaths)) if deaths else None,
                "missing": all(v is None or v.get("missing") for v in cells.values()),
            }
        )
    rows.sort(key=lambda r: (-(r["best"]["multiple"] if r["best"] else -1), r["country"]))

    # numbered in reading order: the columns' own notes, then down the table
    table_notes = []
    if any(c.get("planned") for c in cols):
        table_notes.append(
            Note(
                "whole_market",
                "A scenario here has a target or a budget: these are each country's whole market, not the plan.",
                "table",
            )
        )
    shared = shared_choices(cols)
    columns = []
    for c in cols:
        own = footnotes.for_column(c["model"], [p for p in c["choices"] if p not in shared])
        if c.get("error"):
            own.append(footnotes.not_run(c.get("scenario_name") or c["label"], c["error"]))
        c["short"] = shorts[c["key"]]
        columns.append(
            {
                k: c.get(k)
                for k in (
                    "key",
                    "model",
                    "code",
                    "programme",
                    "label",
                    "short",
                    "noun",
                    "bar",
                    "scenario_id",
                    "scenario_name",
                    "scenario_short",
                    "choices",
                    "error",
                )
                if k in c
            }
            | {"notes": book.add(own)}
        )
    table_marks = book.add(table_notes)
    for r in rows:
        for c in cols:
            cell = r["cells"][c["key"]]
            marks = book.add(r["_notes"][c["key"]])
            if cell is not None:
                cell["notes"] = marks
        r["notes"] = book.add(r.pop("_row_notes"))
        del r["_notes"]
    totals = {c["key"]: _totals(c) for c in cols}
    bars = {c["bar"] for c in cols if c["bar"] is not None}
    return {
        "columns": columns,
        "rows": rows,
        "totals": totals,
        "notes": book.entries(),
        "table_notes": table_marks,
        "shared_choices": shared,
        "caption": " ".join(p for p in (caption(shared, cols), alternatives_caption(cols) if alt else "") if p),
        "additive": additive,
        "alternatives": alt,
        "best_heading": "Highest multiple" if alt else "Best",
        "bar": bars.pop() if len(bars) == 1 else None,
        "sorts": [{"key": k, "label": v} for k, v in SORTS],
    }


# ------------------------------------------------------------------------------------------------------- a sheet


def _r(v, digits=0):
    if v is None:
        return ""
    return round(v, digits) if digits else round(v)


def _marks(nums: list[int], notes: list[dict]) -> str:
    by = {n["n"]: n for n in notes}
    return "; ".join(f"[{n}] {by[n]['short']}" for n in nums)


def csv_rows(table: dict, title: str, link: str = "") -> list[list]:
    """The table for a spreadsheet: a heading row, a row per country (each column group's figures and its footnote
    markers as text), the totals and the part that clears the bar, then every footnote in full."""
    cols, notes = table["columns"], table["notes"]
    head = ["country", "iso3"]
    for c in cols:
        p = c["label"]
        head += [
            f"{p}: multiple of benchmark",
            f"{p}: clears the bar",
            f"{p}: {c['noun']} reached",
            f"{p}: cost a year (USD)",
            f"{p}: deaths averted a year",
            f"{p}: notes",
        ]
    alt = table.get("alternatives")
    head += ["highest multiple", "highest per programme"] if alt else ["best"]
    head += ["country notes"]
    out = [[title], head]
    for r in table["rows"]:
        line = [r["country"], r["iso3"]]
        for c in cols:
            cell = r["cells"].get(c["key"])
            if not cell or cell.get("missing"):
                line += ["", "", "", "", "", _marks((cell or {}).get("notes", []), notes)]
                continue
            line += [
                _r(cell["multiple"], 2) if cell["multiple"] is not None else "not valued",
                "yes" if cell["clears"] else "no",
                _r(cell["people"]),
                _r(cell["cost"]),
                _r(cell["deaths"], 1),
                _marks(cell.get("notes", []), notes),
            ]
        line += [
            f"{r['best'].get('short') or r['best']['label']} ({r['best']['multiple']:.1f}x)" if r["best"] else "",
        ]
        if alt:
            line.append("; ".join(f"{b['short']} {b['multiple']:.1f}x" for b in r.get("best_per_programme") or []))
        line += [_marks(r["notes"], notes)]
        out.append(line)
    for label, part in (("total", None), ("of which clears the bar", "clearing")):
        line = [label, ""]
        for c in cols:
            t = table["totals"].get(c["key"])
            if not t:
                line += ["", "", "", "", "", ""]
                continue
            src = t[part] if part else t
            line += [
                "" if part else _r(t["multiple"], 2),
                f"{src['countries']} countries" if part else "",
                _r(src["people"]),
                _r(src["cost"]),
                _r(src["deaths"], 1),
                "a floor" if (t["floor"] and not part) else "",
            ]
        out.append(line + ["", "", ""] if alt else line + ["", ""])
    out.append([])
    if table.get("caption"):
        out.append(["every column", table["caption"]])
    out.append(["column notes"] + [f"{c['label']}: {_marks(c['notes'], notes)}" for c in cols if c["notes"]])
    out.append(["footnote", "kind", "note"])
    for n in notes:
        out.append([n["n"], n["short"], n["text"]])
    if link:
        out.append([])
        out.append(["link", link])
    out.append(
        [
            "about",
            "Modelled, not measured: every figure is Labs' sizing of the Connect models (connect-cea-models) in "
            "these places. A country sized as several territories adds them up; its multiple is blended by spend.",
        ]
    )
    return out
