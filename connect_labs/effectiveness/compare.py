"""Putting scenarios side by side: what each one sets, what it gave, and how they differ.

Pure. A scenario's *settings* are what a person chose (``settings``); its *headline* is the few numbers that decide
between scenarios (``headline``, read from the answer ``sizing.market_of`` gives); ``compare`` lines a set of them up
against a reference, marks the best of each result, and says in words what differs. The attributes that matter are
declared once (``RESULTS``), so the group page, the agent tool and the snapshot all show the same columns.
"""

from __future__ import annotations

from dataclasses import dataclass

from connect_labs.effectiveness import describe
from connect_labs.effectiveness.scenario import Scenario

#: A change in a headline smaller than this (relative) is not a change worth saying.
DRIFT = 0.005


def programme(model: str) -> str:
    """A programme's name as a person says it ("Kangaroo Care", not "kc")."""
    return describe.programme(model)


def programmes(models) -> str:
    """The programmes a scenario runs, by name: "Kangaroo Care", or "Child Health Campaign + Mother Baby Wellness"."""
    return " + ".join(programme(m) for m in models)


@dataclass(frozen=True)
class Result:
    """A number that decides between scenarios, how to show it, and which way is better (None: just information)."""

    key: str
    label: str
    unit: str  # "people", "usd", "count", "multiple", "share"
    better: str | None = None  # "high" | "low" | None
    #: Whether this is one of the few that belong in a one-line summary.
    headline: bool = False


RESULTS: tuple[Result, ...] = (
    Result("deaths", "Deaths averted a year", "count", "high", True),
    Result("cost", "Cost a year", "usd", None, True),
    Result("cost_per_death", "Cost per death averted", "usd", "low", True),
    Result("multiple", "Multiple of GiveWell's benchmark", "multiple", "high", True),
    Result("people", "People reached", "people"),
    Result("places", "Places", "count"),
    Result("countries", "Countries", "count"),
    Result("deaths_p05", "Deaths averted, low (5th percentile)", "count", "high"),
    Result("deaths_p95", "Deaths averted, high (95th percentile)", "count", "high"),
    Result("overlap", "Steadiness: share of the plan in the best plan on a redraw", "share", "high"),
    Result("regional_proxy_people", "People counted from a regional low-birthweight rate", "people", "low"),
    Result("births_off_people", "People in countries whose births are far from the UN's", "people", "low"),
)
RESULT_KEYS = tuple(r.key for r in RESULTS)


def headline(payload: dict) -> dict:
    """The decisive numbers from ``sizing.market_of``'s answer. Several programmes add up (``overall``); the plan's own
    reliability, proxy and births notes are taken from the first programme that has a plan."""
    overall = payload["overall"]
    plan = next((m["plan"] for m in payload["models"] if m.get("plan")), None)
    rel = (plan or {}).get("reliability") or {}
    out = {
        "deaths": overall["deaths_averted"],
        "cost": overall["cost"],
        "cost_per_death": overall["cost_per_death"],
        "multiple": overall["multiple"],
        "people": overall["people"],
        "places": plan["totals"]["places"] if plan else overall["places"],
        "countries": (
            plan["totals"]["countries"] if plan else len({r["country"] for m in payload["models"] for r in m["rows"]})
        ),
        "deaths_p05": (rel.get("deaths") or {}).get("p05"),
        "deaths_p95": (rel.get("deaths") or {}).get("p95"),
        "overlap": rel.get("overlap"),
        "regional_proxy_people": ((plan or {}).get("regional_proxy") or {}).get("people"),
        "births_off_people": ((plan or {}).get("births_off") or {}).get("people"),
        "feasible": overall["feasible"],
        "left_out": {
            **{k: v["left_out"] for k, v in ((plan or {}).get("limits") or {}).get("caps", {}).items()},
            **(
                {"min_place": plan["limits"]["left_out_small"]}
                if plan and plan["limits"].get("left_out_small")
                else {}
            ),
        },
    }
    return out


#: What may divide a shared start of scenario names from the rest.
SEPARATORS = (" · ", " — ", " - ", ": ")


def shortened(names: list[str], ids: list[int]) -> dict[int, str]:
    """The scenarios' names without what they all start with ("KC 1M · ", "Scoping 12 — "), so a chart label or a
    column heading says what differs. Cut only at a separator (``SEPARATORS``), never inside a word."""
    prefix = ""
    if len(names) > 1:
        first, last = min(names), max(names)
        i = 0
        while i < min(len(first), len(last)) and first[i] == last[i]:
            i += 1
        prefix = first[:i]
        cut = max((prefix.rfind(sep) + len(sep) for sep in SEPARATORS if sep in prefix), default=0)
        prefix = prefix[:cut]
    return {i: (n[len(prefix) :] if prefix else n) for i, n in zip(ids, names, strict=True)}


# ----------------------------------------------------------------------------------------------------- settings
# What a scenario sets is said once, by ``describe`` (area by area, in the CEA's own terms); these read it.


def settings(sc: Scenario) -> dict[str, str]:
    """Every setting of a scenario with what it is set to, the unchanged ones included, keyed "<Area> · <label>" in
    reading order (``describe.lines``): the rows of the side-by-side table."""
    return describe.lines(describe.describe(sc))


def sets(sc: Scenario) -> list[str]:
    """Only what differs from the models as published, area by area, as a phrase each: what to read before the
    numbers."""
    return [describe.change_text(i) for i in describe.changes(describe.describe(sc))]


def differences(a: Scenario, b: Scenario, who: str = "the reference") -> list[str]:
    """What ``b`` changes from ``a`` (``who``), in words: "Plan · Most people beyond two hours' walk of care: 40% of a
    place's people (the reference has none)". Only what differs is said; a setting the two share never is."""
    x, y = settings(a), settings(b)
    out = []
    for k in dict.fromkeys([*x, *y]):
        was, now = x.get(k, "–"), y.get(k, "–")
        if was != now:
            out.append(f"{k}: {now} ({who} has {was})")
    return out


def same_programmes(a: Scenario, b: Scenario) -> bool:
    """Whether two scenarios run the same programme(s): only then are their numbers compared."""
    return set(a.models) == set(b.models)


# ----------------------------------------------------------------------------------------------------- comparing


def moved(was: dict | None, now: dict) -> dict[str, tuple[float, float]]:
    """The headline numbers that changed by more than ``DRIFT`` since ``was``: ``{key: (was, now)}``."""
    out = {}
    for r in RESULTS:
        a, b = (was or {}).get(r.key), now.get(r.key)
        if a is None or b is None:
            continue
        if abs(b - a) > DRIFT * max(abs(a), 1e-9):
            out[r.key] = (a, b)
    return out


def compare(items: list[dict], reference: int | None = None) -> dict:
    """``items``: ``[{"id", "name", "scenario": Scenario, "headline": dict, "snapshot": dict, ...}]`` in the group's
    order. Returns the same items with ``settings``, ``sets``, ``delta`` (change in each result against the
    reference, in %), ``differs`` (in words, from the scenario it was made from when that is
    listed, else the reference), ``drift`` (what moved since its snapshot) and
    ``best`` (the results on which it is best), plus the attributes. The reference is the one asked for, else the
    first."""
    if not items:
        return {"attributes": [vars(r) for r in RESULTS], "reference": None, "scenarios": []}
    ref = next((i for i in items if i["id"] == reference), items[0])
    # Numbers are compared only between scenarios of the same programme(s) as the reference: "best" and "vs the
    # reference" across Kangaroo Care and a child health campaign would compare unlike things.
    alike = [i for i in items if same_programmes(i["scenario"], ref["scenario"])]
    best: dict[str, float] = {}
    for r in RESULTS:
        vals = [i["headline"][r.key] for i in alike if i.get("headline") and i["headline"].get(r.key) is not None]
        if r.better and len(vals) > 1:  # alone in its programme, a scenario is nobody's best
            # a "best" means something only when ONE scenario is ahead on it: a tie for the top is nobody's win
            top = max(vals) if r.better == "high" else min(vals)
            if sum(1 for v in vals if abs(v - top) < 1e-9 * max(abs(top), 1)) == 1:
                best[r.key] = top
    by_id = {i["id"]: i for i in items}
    desc = {i["id"]: describe.describe(i["scenario"]) for i in items}
    out = []
    for i in items:
        h = i.get("headline") or {}
        # what a scenario changes is read against the one it was made from (when that is here), else the reference
        parent = by_id.get(i.get("derived_from")) or ref
        if parent is i or (parent and not same_programmes(parent["scenario"], i["scenario"])):
            parent = None
        comparable = same_programmes(i["scenario"], ref["scenario"])
        delta = {}
        for r in RESULTS:
            a, b = (ref.get("headline") or {}).get(r.key), h.get(r.key)
            if a and b is not None and i is not ref and comparable:
                delta[r.key] = (b - a) / abs(a) * 100
        who = "the reference" if parent is ref else f"“{parent['name']}”" if parent else ""
        out.append(
            {
                **{k: v for k, v in i.items() if k != "scenario"},
                "models": list(i["scenario"].models),
                "programmes": programmes(i["scenario"].models),
                "grain": i["scenario"].places.grain,
                "iso": list(i["scenario"].places.iso),
                "comparable": comparable,
                "settings": describe.lines(desc[i["id"]]),
                "sets": [describe.change_text(c) for c in describe.changes(desc[i["id"]])],
                "description": desc[i["id"]],
                "differs": differences(parent["scenario"], i["scenario"], who) if parent else [],
                "differs_from": {"id": parent["id"], "name": parent["name"]} if parent else None,
                "delta": delta,
                "drift": moved(i.get("snapshot"), h) if i.get("snapshot") else None,
                "best": (
                    [k for k, v in best.items() if h.get(k) is not None and abs(h[k] - v) < 1e-9 * max(abs(v), 1)]
                    if comparable
                    else []
                ),
            }
        )
    return {"attributes": [vars(r) for r in RESULTS], "reference": ref["id"], "scenarios": out}
