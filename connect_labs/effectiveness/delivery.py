"""Delivery outputs: the FLWs, LLOs, FLW-months, people over 1, 5 and 10 years and dollars a market or plan needs.

The rules are Shayoni's "Workforce estimates" tab (rows 31 to 40 of "Input sheet - workforce estimates and Country
data"), vendored with its assumptions into ``data/workforce.json`` by ``workforce_vendor``, which also checks the
Sheet's formulas are still these:

* treatments a year = people reached x treatments per person a year (CHC: campaigns a year; MBW and KC: 1);
* months worked per FLW a year = months per round x rounds (CHC) or 12 (MBW, KC);
* FLWs = treatments / (people enrolled per FLW a month x months worked), rounded up (people enrolled = visits per FLW
  a month / visits per treatment): FLWs are counted by treatments, not people (4 Nov);
* FLWs across all rounds = FLWs x rounds (CHC: the same FLWs work every round, so FLW-months double, not the count);
* LLOs = FLWs / FLWs per LLO, rounded up;
* FLW-months a year = FLWs x months worked;
* different people over 5 and 10 years = reached x (1 + 4 or 9 x the share who are new in steady state);
* dollars a year are the market's own (people x the model's cost per person a year, with the scenario's dials), and
  over 5 and 10 years that times 5 or 10.

Where Labs and the Sheet differ, Labs says so: **who is reached** is the market's people at the scenario's reach (the
"Most you can reach" dial), not the Sheet's 50% "share of eligible people reached"; and CHC's treatments a year follow
the scenario's CHC ``campaigns`` input. The Sheet rounds per country; across places Labs adds each place's rounded
figures (as ``app/engine/market.js`` totals do), so a plan's FLWs are the sum of whole teams per place.

Pure: no Django, no database.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).with_name("data") / "workforce.json"
YEARS = (1, 5, 10)

#: How a place's figures add up across places: every one is summed, the rounded ones as rounded per place.
SUMMED = (
    "reached",
    "treatments",
    "flws",
    "flws_all",
    "llos",
    "flw_months",
    "people_5y",
    "people_10y",
    "usd_year",
    "usd_5y",
    "usd_10y",
)

#: Plain-English names, for a page, a CSV and the agent.
LABELS = {
    "reached": "People reached a year",
    "treatments": "Treatments a year",
    "flws": "FLWs (CHC: working in a round)",
    "flws_all": "FLWs across all rounds in a year",
    "llos": "LLOs needed",
    "flw_months": "FLW-months a year",
    "people_5y": "Different people reached over 5 years",
    "people_10y": "Different people reached over 10 years",
    "usd_year": "Dollars a year",
    "usd_5y": "Dollars over 5 years",
    "usd_10y": "Dollars over 10 years",
}


@lru_cache(maxsize=1)
def data() -> dict:
    return json.loads(FILE.read_text(encoding="utf-8"))


def source() -> dict:
    """Where the assumptions came from: the Sheet, its tab, when it was snapshotted, the connect-cea-models commit."""
    return data()["source"]


@dataclass(frozen=True)
class Assumptions:
    """One programme's workforce assumptions, the Sheet's values unless the scenario changes treatments a year."""

    share: float
    visits_per_flw_month: float
    visits_per_treatment: float
    flws_per_llo: float
    months_per_round: float | None
    new_share: float
    treatments_per_year: float
    #: Months worked per FLW a year when it is not months per round x rounds (MBW, KC: 12).
    months_fixed: float | None
    #: Whether FLWs across all rounds is FLWs x rounds (CHC) or FLWs (MBW, KC).
    all_rounds: bool

    @property
    def enrolled_per_flw_month(self) -> float:
        return self.visits_per_flw_month / self.visits_per_treatment

    @property
    def months_worked(self) -> float:
        if self.months_per_round is not None and self.months_fixed is None:
            return self.months_per_round * self.treatments_per_year
        return self.months_fixed


def assumptions(model: str, overrides: dict | None = None) -> Assumptions:
    """A programme's assumptions in a scenario: the Sheet's, with treatments a year set by the model input the vendored
    file names (CHC's ``campaigns``, from ``overrides`` or else the model's own value)."""
    from connect_labs.effectiveness import engine

    p = data()["programs"][model]
    a = {k: v["value"] for k, v in p["assumptions"].items()}
    tpy = a["treatments_per_year"]
    if p.get("treatments_input"):
        key = p["treatments_input"]
        tpy = (overrides or {}).get(key, engine.defaults(model)[key])
    return Assumptions(
        share=a["share"],
        visits_per_flw_month=a["visits_per_flw_month"],
        visits_per_treatment=a["visits_per_treatment"],
        flws_per_llo=a["flws_per_llo"],
        months_per_round=a["months_per_round"],
        new_share=a["new_share"],
        treatments_per_year=float(tpy),
        months_fixed=None if p["months_worked"].get("per_round") else p["months_worked"]["value"],
        all_rounds=bool(p["flws_all_by_rounds"]),
    )


def sheet_assumptions(model: str) -> Assumptions:
    """The Sheet's own, exactly as snapshotted (CHC at the Sheet's treatments a year, not the model's campaigns)."""
    p = data()["programs"][model]
    a = {k: v["value"] for k, v in p["assumptions"].items()}
    return Assumptions(
        share=a["share"],
        visits_per_flw_month=a["visits_per_flw_month"],
        visits_per_treatment=a["visits_per_treatment"],
        flws_per_llo=a["flws_per_llo"],
        months_per_round=a["months_per_round"],
        new_share=a["new_share"],
        treatments_per_year=float(a["treatments_per_year"]),
        months_fixed=None if p["months_worked"].get("per_round") else p["months_worked"]["value"],
        all_rounds=bool(p["flws_all_by_rounds"]),
    )


def _round(x: float) -> int:
    """The Sheet's ROUND(x, 0): halves away from zero (Python's ``round`` rounds halves to even)."""
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def _roundup(x: float) -> int:
    """The Sheet's ROUNDUP(x, 0) for a count; a hair over a whole number from floating point stays that number."""
    return int(math.ceil(x - 1e-9)) if x > 0 else 0


def reached_from_eligible(eligible: float, a: Assumptions) -> int:
    """The Sheet's row 32: eligible x the share reached, rounded."""
    return _round(eligible * a.share)


def outputs(reached: float, a: Assumptions, usd_year: float | None = None) -> dict:
    """The Sheet's rows 33 to 40 for ``reached`` people (CHC: children in a round), and the dollars."""
    reached = _round(reached)
    treatments = reached * a.treatments_per_year
    months = a.months_worked
    flws = _roundup(treatments / (a.enrolled_per_flw_month * months)) if treatments and months else 0
    out = {
        "reached": reached,
        "treatments": treatments,
        "months_worked": months,
        "flws": flws,
        "flws_all": flws * a.treatments_per_year if a.all_rounds else flws,
        "llos": _roundup(flws / a.flws_per_llo) if flws else 0,
        "flw_months": flws * months,
        "people_5y": reached * (1 + 4 * a.new_share),
        "people_10y": reached * (1 + 9 * a.new_share),
    }
    if usd_year is not None:
        out.update({"usd_year": usd_year, "usd_5y": usd_year * 5, "usd_10y": usd_year * 10})
    return out


def add(parts: list[dict]) -> dict:
    """Places added up: each figure summed, the rounded ones (FLWs, LLOs) as rounded per place."""
    have = [p for p in parts if p]
    out = {k: sum(p.get(k) or 0 for p in have) for k in SUMMED}
    out["places"] = len(have)
    return out


def llo_directory(iso3: str | None) -> dict | None:
    """How many LLOs the LLO Directory lists in a country, and how many have used Connect (counts only)."""
    d = data().get("llo_directory") or {}
    c = (d.get("counts") or {}).get(iso3 or "")
    return {"listed": c["listed"], "used": c["used"]} if c else None


def about(model: str, a: Assumptions) -> dict:
    """The assumptions behind a programme's figures, each with the Sheet's own label, for a page or the agent."""
    p = data()["programs"][model]
    labelled = {k: v["label"] for k, v in p["assumptions"].items()}
    used = {
        "visits_per_flw_month": a.visits_per_flw_month,
        "visits_per_treatment": a.visits_per_treatment,
        "enrolled_per_flw_month": a.enrolled_per_flw_month,
        "flws_per_llo": a.flws_per_llo,
        "months_per_round": a.months_per_round,
        "new_share": a.new_share,
        "treatments_per_year": a.treatments_per_year,
    }
    return {
        "who": p["who"],
        "assumptions": [{"key": k, "label": labelled[k], "value": v} for k, v in used.items() if v is not None],
        "months_worked": a.months_worked,
        "treatments_from": p.get("treatments_input"),
    }


NOTE = (
    "FLWs, LLOs and people over years follow the Workforce estimates tab of Shayoni's Input sheet. People reached are "
    "the market's own at the scenario's reach, not the Sheet's 50% share; CHC's treatments a year follow its "
    "campaigns "
    "input. FLWs and LLOs are rounded up per place and the places added. Dollars over 5 and 10 years are a year's "
    "spend times 5 and 10."
)


def attach(sized: dict, model: str, overrides: dict | None) -> dict:
    """Add delivery figures to one model's ``market.size`` result: each row (``delivery``), the market's total
    (``sized["delivery"]``) and, with a plan, each planned place, each country (with the LLO Directory's counts) and
    the plan's total. Returns ``sized``."""
    a = assumptions(model, overrides)
    for r in sized["rows"]:
        r["delivery"] = outputs(r["units"], a, r["market_usd"]) if r["units"] is not None else None
        r["llo_directory"] = llo_directory(r["iso3"])
    sized["delivery"] = {
        **add([r["delivery"] for r in sized["rows"]]),
        "about": about(model, a),
        "source": source(),
        "note": NOTE,
    }
    if sized.get("plan"):
        attach_plan(sized["plan"], sized["rows"], a)
    return sized


def attach_plan(plan: dict, rows: list[dict], a: Assumptions) -> dict:
    iso = {r["key"]: r["iso3"] for r in rows}
    for p in plan["places"]:
        p["delivery"] = outputs(p["reached"], a, p["cost"])
        p["iso3"] = iso.get(p["key"])
    plan["delivery"] = add([p["delivery"] for p in plan["places"]])
    for c in plan.get("countries") or []:
        mine = [p for p in plan["places"] if p["country"] == c["country"]]
        c["delivery"] = add([p["delivery"] for p in mine])
        c["iso3"] = next((p["iso3"] for p in mine if p.get("iso3")), None)
        c["llo_directory"] = llo_directory(c["iso3"])
    return plan


def overall(sized: list[dict]) -> dict:
    """The programmes taken together, each at its plan if it has one, else at everything it can reach (as
    ``sizing.overall`` counts people and dollars)."""
    parts = [(m["plan"].get("delivery") if m.get("plan") else m.get("delivery")) for m in sized]
    out = add([p for p in parts if p])
    out["note"] = NOTE
    return out


#: The plan CSV's delivery columns, in order.
CSV_COLUMNS = ("flws", "flws_all", "llos", "flw_months", "people_5y", "people_10y", "usd_5y", "usd_10y")


def csv_head() -> list[str]:
    return [LABELS[k] for k in CSV_COLUMNS]


def csv_cells(d: dict | None) -> list:
    return [round(d[k]) if d and d.get(k) is not None else "" for k in CSV_COLUMNS]
