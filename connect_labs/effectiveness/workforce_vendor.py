"""Vendor the workforce assumptions from connect-cea-models into ``effectiveness/data/workforce.json``.

The assumptions behind FLWs, LLOs and people over years are Shayoni's, on the "Workforce estimates" tab of "Input
sheet - workforce estimates and Country data". connect-cea-models keeps a snapshot of that tab
(``app/engine/snapshots/workforce.json``: each cell's formula ``f`` and value ``v``) and says which column is which
programme (``app/engine/programs/workforce.json``). This reads both and writes what Labs needs: each assumption with
the Sheet's own label and row, each result row's formula, and the Sheet's own Nigeria results so a test can prove
``effectiveness.delivery`` reproduces them. It never types a number: every value is read from the snapshot.

It also checks the result formulas are still the ones ``delivery`` implements. If Shayoni changes one, vendoring fails
and says which, rather than Labs quietly computing last month's rule.

And it copies how many LLOs the LLO Directory lists per country (``planning/llo_counts.json``): the counts only, never
an organisation's name.

Called from ``manage.py effectiveness_vendor --from <checkout>``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
OUT = DATA / "workforce.json"
MODELS = ("chc", "mbw", "kc")

#: The assumption rows, by the start of the Sheet's own label, and the key Labs calls each by.
ASSUMPTIONS = (
    ("share", "Share of eligible people reached"),
    ("visits_per_flw_month", "Visits per FLW per month"),
    ("visits_per_treatment", "Average FLW visits per treatment"),
    ("enrolled_per_flw_month", "People enrolled per FLW per month"),
    ("flws_per_llo", "FLWs per LLO"),
    ("months_per_round", "Months per round"),
    ("new_share", "% of people treated that are new in steady state"),
    ("treatments_per_year", "Treatments per year per person reached"),
)
#: The result rows (31 to 40 on the tab), the same way.
RESULTS = (
    ("eligible", "Eligible now"),
    ("reached", "People reached"),
    ("treatments", "Treatments a year"),
    ("months_worked", "Months worked per FLW a year"),
    ("flws", "FLWs (CHC: working in a round)"),
    ("flws_all", "FLWs across all rounds"),
    ("llos", "LLOs needed"),
    ("flw_months", "FLW-months a year"),
    ("people_5y", "Different people reached over 5"),
    ("people_10y", "Different people reached over 10"),
)
#: The formulas ``delivery`` implements, per result, in the Sheet's spelling (``{c}`` the column, ``{<key>}`` a row).
#: Where a row has two allowed forms the second is a programme-specific variant ``delivery`` also handles.
FORMULAS = {
    "enrolled_per_flw_month": ("={c}{visits_per_flw_month}/{c}{visits_per_treatment}",),
    "reached": ("=ROUND({c}{eligible}*{c}{share},0)",),
    "treatments": ("={c}{reached}*{c}{treatments_per_year}",),
    "flws": ("=ROUNDUP({c}{treatments}/({c}{enrolled_per_flw_month}*{c}{months_worked}),0)",),
    "flws_all": ("={c}{flws}*{c}{treatments_per_year}", "={c}{flws}"),
    "llos": ("=ROUNDUP({c}{flws}/{c}{flws_per_llo},0)",),
    "flw_months": ("={c}{flws}*{c}{months_worked}",),
    "people_5y": ("={c}{reached}*(1+4*{c}{new_share})",),
    "people_10y": ("={c}{reached}*(1+9*{c}{new_share})",),
}
#: Months worked per FLW: CHC's is months per round x rounds, the others' a number typed in the Sheet.
MONTHS_PER_ROUND = "={c}{months_per_round}*{c}{treatments_per_year}"


class VendorError(Exception):
    pass


def _row_of(grid: list[list], prefix: str) -> int:
    hits = [i + 1 for i, r in enumerate(grid) if r and str(r[0]).startswith(prefix)]
    if len(hits) != 1:
        raise VendorError(f'Workforce row "{prefix}" matched {len(hits)} rows')
    return hits[0]


def _cell(grid: list[list], row: int, col: str):
    r = grid[row - 1] if row - 1 < len(grid) else []
    i = ord(col) - ord("A")
    return r[i] if i < len(r) else ""


def _blank(v) -> bool:
    return v is None or v == ""


def build(root: Path, spec_inputs: dict[str, dict[str, str]] | None = None) -> dict:
    """The vendored file's content, from a connect-cea-models checkout at ``root``.

    ``spec_inputs`` is ``{model: {input label: input key}}`` for Labs' vendored specs, to name the model input that
    sets a programme's treatments per year (CHC: ``campaigns``) from the upstream program config's ``roundsInput``.
    """
    cfg = json.loads((root / "app/engine/programs/workforce.json").read_text(encoding="utf-8"))
    snap = json.loads((root / "app/engine/snapshots/workforce.json").read_text(encoding="utf-8"))
    tab = snap["tabs"][cfg["tab"]]
    f, v = tab["f"], tab["v"]
    rows = {k: _row_of(f, p) for k, p in ASSUMPTIONS + RESULTS}
    programs = {}
    for m in MODELS:
        c = cfg["columns"][m]
        assumptions = {}
        for key, _ in ASSUMPTIONS:
            raw = _cell(f, rows[key], c)
            assumptions[key] = {
                "label": str(_cell(f, rows[key], "A")),
                "row": rows[key],
                "cell": f"{c}{rows[key]}",
                "value": None if _blank(raw) else _cell(v, rows[key], c),
                **({"formula": raw} if isinstance(raw, str) and raw.startswith("=") else {}),
            }
        results = {}
        for key, _ in RESULTS:
            raw = _cell(f, rows[key], c)
            results[key] = {
                "label": str(_cell(f, rows[key], "A")),
                "row": rows[key],
                "formula": raw if isinstance(raw, str) and raw.startswith("=") else None,
                "value": _cell(v, rows[key], c),
            }
        fmt = {"c": c, **{k: r for k, r in rows.items()}}
        for key, allowed in FORMULAS.items():
            got = (assumptions.get(key) or results.get(key) or {}).get("formula")
            want = [a.format(**fmt) for a in allowed]
            if got not in want:
                raise VendorError(
                    f"{m} {key}: the Sheet's formula is {got!r}, Labs implements {' or '.join(want)}. "
                    "Change effectiveness.delivery to the new rule before vendoring."
                )
        mw = results["months_worked"]
        if mw["formula"] is not None and mw["formula"] != MONTHS_PER_ROUND.format(**fmt):
            raise VendorError(
                f"{m} months worked: the Sheet's formula is {mw['formula']!r}, Labs implements it as "
                f"{MONTHS_PER_ROUND.format(**fmt)!r} or a number."
            )
        upstream = json.loads((root / f"app/engine/programs/{m}.json").read_text(encoding="utf-8"))
        rounds_label = upstream.get("roundsInput")
        rounds_input = None
        if rounds_label:
            by_label = (spec_inputs or {}).get(m, {})
            rounds_input = next((k for lab, k in by_label.items() if lab.startswith(rounds_label)), None)
            if rounds_input is None:
                raise VendorError(f"{m}: no model input labelled {rounds_label!r} to set treatments per year")
        programs[m] = {
            "column": c,
            "who": str(_cell(f, rows["share"] - 1, c)),
            "assumptions": assumptions,
            # How the rules differ by programme, read from the formulas checked above.
            "months_worked": {"per_round": True} if mw["formula"] else {"value": mw["value"]},
            "flws_all_by_rounds": results["flws_all"]["formula"] == FORMULAS["flws_all"][0].format(**fmt),
            # The model input that sets treatments per year in Labs (CHC: campaigns a year); None = the Sheet's own.
            "treatments_input": rounds_input,
            # The Sheet's own results for its country (``country``), to check delivery reproduces them.
            "sheet_results": {k: r["value"] for k, r in results.items()},
            "result_labels": {k: r["label"] for k, r in results.items()},
        }
    commit = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True)
    out = {
        "_doc": "Written by effectiveness.workforce_vendor from connect-cea-models; do not edit by hand.",
        "source": {
            "repo": "dimagi-internal/connect-cea-models",
            "commit": commit.stdout.strip(),
            "file": "app/engine/snapshots/workforce.json",
            "sheet_id": snap["id"],
            "sheet_title": snap["title"],
            "sheet_url": f"https://docs.google.com/spreadsheets/d/{snap['id']}",
            "tab": cfg["tab"],
            "sheet_modified": snap.get("modified"),
            "snapshot_taken": snap.get("taken"),
            # the country the Sheet's results are for (its country cell, e.g. B4)
            "country": str(_cell(v, int(cfg["countryCell"][1:]), cfg["countryCell"][0])),
        },
        "programs": programs,
    }
    llo = root / "planning" / "llo_counts.json"
    if llo.exists():
        d = json.loads(llo.read_text(encoding="utf-8"))
        out["llo_directory"] = {
            "source": d.get("source"),
            "read": d.get("read"),
            "file": "planning/llo_counts.json",
            # counts only: the directory's organisations are never copied
            "counts": {iso: {"listed": c.get("all"), "used": c.get("used")} for iso, c in sorted(d["counts"].items())},
        }
    return out


def vendor(root: Path) -> Path:
    """Write ``data/workforce.json`` from the checkout at ``root``; returns the path written."""
    from connect_labs.effectiveness import engine

    spec_inputs = {m: {i["label"]: i["key"] for i in engine.spec(m)["inputs"]} for m in engine.MODELS}
    OUT.write_text(json.dumps(build(Path(root), spec_inputs), indent=1) + "\n", encoding="utf-8")
    return OUT
