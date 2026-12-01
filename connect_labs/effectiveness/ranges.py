"""A stated range on every result: the crude ±X% rule the team agreed for outputs (11 Nov 2026).

"We can drop the optimistic / pessimistic scenario ... and instead we'll just use crude +/- X% in our artifacts
outputs" (11 Nov), with the open point "20% -/+ on cost, baseline, and effectiveness". This module is that rule and
nothing else: it does not re-run a model, it moves the three things a result rests on by X% each and reports the two
corners.

The rule, for X = ``pct`` / 100:

* **Cost** per person moves by ±X.
* **Baseline** (the deaths a place would have without the programme) moves by ±X.
* **Effect** (how much of those deaths the programme averts) moves by ±X.

Deaths averted for the same people are baseline × effect, so they move by (1 ± X)². The multiple is benefit per dollar,
so it moves by (1 ± X)² / (1 ∓ X), and cost per death averted by (1 ∓ X) / (1 ± X)². The **low** end is every one of
the three at its adverse end at once and the **high** end every one at its favourable end: the corners, not a
probability interval. At 20% the multiple runs from 0.53 to 1.80 times its point, deaths averted from 0.64 to 1.44
times. Benefit that does not scale with deaths (CHC's deworming income) is moved the same way: the rule is crude by
design and says so.

A model may declare its range one-sided (``SHAPES``): MBW's uncertainty "is mostly downside" (6 Nov 2026), so its high
end is its point. This band is separate from, and additional to, the mortality p05 to p95 a plan carries
(``reliability``) and from a place's own mortality interval (``market._spread``).
"""

from __future__ import annotations

DEFAULT_PCT = 20.0
MAX_PCT = 90.0

#: A model's range shape: "both" (the default) or "downside" (the high end is the point).
SHAPES: dict[str, str] = {"mbw": "downside"}
SHAPE_WHY = {"mbw": 'MBW\'s uncertainty "is mostly downside" (6 Nov 2026): only the low end is shown.'}

RULE = (
    "Crude ±{pct:g}% on cost, baseline and effect at once (agreed 11 Nov 2026): the low end has all three at their "
    "adverse end, the high end all three at their favourable end. Not a probability interval."
)


def shape(model: str) -> str:
    return SHAPES.get(model, "both")


def corners(pct: float, model_shape: str = "both") -> dict:
    """The multipliers on cost and on deaths averted at each corner: ``{"low": (cost, deaths), "high": (...)}``.

    ``low`` is the adverse corner (cost up, deaths down), ``high`` the favourable one; a downside-only model's high
    corner is the point itself."""
    x = pct / 100
    low = (1 + x, (1 - x) ** 2)
    high = (1.0, 1.0) if model_shape == "downside" else (1 - x, (1 + x) ** 2)
    return {"low": low, "high": high}


def factors(pct: float, model_shape: str = "both") -> dict:
    """How far each result moves at each end, as a multiplier on its point."""
    c = corners(pct, model_shape)
    out = {}
    for end, (cost, deaths) in c.items():
        out[end] = {"multiple": deaths / cost, "deaths_averted": deaths, "cost_per_death": cost / deaths}
    return out


def band(value: float | None, what: str, pct: float, model_shape: str = "both") -> dict | None:
    """``{"low", "high"}`` for one result (``multiple``, ``deaths_averted`` or ``cost_per_death``). For cost per death
    the low figure is the better one (cheaper), so it comes from the favourable corner."""
    if value is None:
        return None
    f = factors(pct, model_shape)
    a, b = value * f["low"][what], value * f["high"][what]
    return {"low": min(a, b), "high": max(a, b)}


def combine(parts: list[dict], pct: float) -> dict:
    """The range of several programmes taken together, from each one's own corners.

    ``parts``: ``[{"model", "cost", "deaths", "multiple"}]`` (cost a year, deaths averted a year, the multiple). Each
    programme is moved to its own corner (so a downside-only programme stays at its point at the high end) and the
    whole is added up again as ``sizing.overall`` does: the multiple weighted by what is spent."""
    out = {}
    for end in ("low", "high"):
        cost = deaths = benefit = paid = 0.0
        for p in parts:
            cf, df = corners(pct, shape(p["model"]))[end]
            c = (p["cost"] or 0.0) * cf
            cost += c
            deaths += (p["deaths"] or 0.0) * df
            if p["multiple"] is not None and p["cost"]:
                # benefit is spend times multiple and moves with deaths, not with cost
                benefit += p["cost"] * p["multiple"] * df
                paid += c
        out[end] = {
            "multiple": benefit / paid if paid else None,
            "deaths_averted": deaths,
            "cost_per_death": cost / deaths if deaths else None,
        }
    result = {}
    for k in ("multiple", "deaths_averted", "cost_per_death"):
        a, b = out["low"][k], out["high"][k]
        result[k] = {"low": min(a, b), "high": max(a, b)} if a is not None and b is not None else None
    return result


def describe(pct: float, models: list[str]) -> dict:
    """What the band is, for a page and an agent: the rule in words and each model's shape."""
    return {
        "pct": pct,
        "rule": RULE.format(pct=pct),
        "shapes": {m: shape(m) for m in models},
        "why": {m: SHAPE_WHY[m] for m in models if m in SHAPE_WHY},
        "label": f"±{pct:g}% range",
    }


def _rows_band(rows: list[dict], pct: float, model_shape: str, keys=("multiple", "deaths_averted", "cost_per_death")):
    for r in rows:
        r["range"] = {k: band(r.get(k), k, pct, model_shape) for k in keys}


def attach(payload: dict, pct: float) -> dict:
    """Put the band on every result of ``sizing.market_of``'s answer: each place row, each model's totals and plan,
    and the whole. Mutates and returns ``payload``."""
    parts = []
    for m in payload["models"]:
        s = shape(m["model"])
        _rows_band(m["rows"], pct, s)
        t = m["totals"]
        cpd = (t["market_usd"] / t["deaths_averted"]) if t.get("deaths_averted") else None
        t["range"] = {
            "multiple": band(t.get("multiple"), "multiple", pct, s),
            "deaths_averted": band(t.get("deaths_averted"), "deaths_averted", pct, s),
            "cost_per_death": band(cpd, "cost_per_death", pct, s),
        }
        plan = m.get("plan")
        if plan:
            pt = plan["totals"]
            pt["range"] = {k: band(pt.get(k), k, pct, s) for k in ("multiple", "deaths_averted", "cost_per_death")}
            _rows_band(plan["places"], pct, s, ("multiple", "deaths_averted"))
        pt = plan["totals"] if plan else None
        parts.append(
            {
                "model": m["model"],
                "cost": pt["cost"] if pt else t["market_usd"],
                "deaths": pt["deaths_averted"] if pt else t["deaths_averted"],
                "multiple": pt["multiple"] if pt else t["multiple"],
            }
        )
    payload["overall"]["range"] = combine(parts, pct)
    payload["range"] = describe(pct, [m["model"] for m in payload["models"]])
    return payload
