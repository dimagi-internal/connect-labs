"""One opportunity end to end: where, baseline, model, cost and result, every step shown."""

from __future__ import annotations

from connect_labs.effectiveness.implementation.build import ranking
from connect_labs.effectiveness.implementation.catalog import STATUS_COST_POOLED, STATUS_MODELLED, iso3_for, models
from connect_labs.effectiveness.implementation.pageview import reprice_row, view_from
from connect_labs.effectiveness.implementation.reach import opportunity_areas
from connect_labs.effectiveness.scenario import Scenario


def opportunity_detail(opp_id: int, scenario: Scenario | None = None, params=None) -> dict | None:
    """One opportunity end to end: where, baseline, model, cost and result, every step shown.

    Valued under ``scenario`` exactly as the Implementations page values it (its stances, baseline method and the
    person's own inputs in ``result.evaluate``, its dials and the page's ``price`` from ``params`` in
    ``pageview.reprice_row``), so the page a row opens shows that row's figures. Ranked among the opportunities it
    shares a programme and partner with, so invoice pooling is the same as on the ranking page. ``None`` if it is not
    a real (non-test) opportunity.
    """
    from dataclasses import replace

    from connect_labs.effectiveness import describe, places, result
    from connect_labs.pulse.models import PulseOpportunity

    o = PulseOpportunity.objects.filter(opportunity_id=opp_id, is_test=False).first()
    if o is None:
        return None
    peers = PulseOpportunity.objects.filter(is_test=False, opportunity_id=opp_id)
    if o.program_id is not None and o.org_slug:
        peers = PulseOpportunity.objects.filter(is_test=False, program_id=o.program_id, org_slug=o.org_slug)
    scenario = scenario or Scenario()
    shown = view_from(params or {})
    data = ranking(peers, scenario=scenario)
    bar = scenario.resolved_bar(data["bar_x"])
    row = next(r for r in data["rows"] if r["id"] == opp_id)
    if row.get("model"):
        row = reprice_row(row, scenario.dials_for(row["model"]), shown["price"], bar)
    out = {
        "row": row,
        "bar_x": bar,
        "bar_note": data["bar_note"],
        "placed_at": data["placed_at"],
        "result": None,
        "placement": None,
        "stances": data.get("stances"),
        # every setting that differs from the models as published, for this opportunity's programme, in the words the
        # settings rail and every scenario description use
        "valued_under": (
            [
                describe.change_text(i, with_model=False)
                for i in describe.changes(
                    describe.describe(replace(scenario, models=(row["model"],)), page=describe.IMPLEMENTATION)
                )
            ]
            if row.get("model")
            else []
        ),
        "price": shown["price"],
        "by_source": [],
    }
    if shown["price"] == "model":
        out["valued_under"].append("its people priced at the model's own price, not what was paid")
    key, iso3 = row["model"], iso3_for(row["country"])
    if key is None or iso3 is None:
        return out
    placement = places.opportunity_places([opp_id]).get(opp_id)
    out["placement"] = (
        {"visits": placement.visits, "unplaced": placement.unplaced, "areas": len(placement.areas)}
        if placement
        else {"visits": 0, "unplaced": 0, "areas": 0}
    )
    areas = opportunity_areas([o], {}).get(opp_id)
    if not areas:
        from connect_labs.effectiveness import baseline, place_risk

        areas = [
            {
                "name": row["country_name"],
                "level": "country",
                "share": 1.0,
                "inputs": baseline.Baselines([], countries=[iso3] if key in place_risk.PLACE_RISK else ()).for_area(
                    key, iso3, None
                ),
            }
        ]
    total = 0.0 if row["status"] == STATUS_COST_POOLED else row["total_usd"]
    reached = next(r for r in data["rows"] if r["id"] == opp_id)["reached"]  # every person, before the counted dial
    out["result"] = result.evaluate(
        key, iso3, areas, reached, total, bar, detail=True,
        judgement=scenario.judgement, own_inputs=scenario.overrides_for(key),
    )  # fmt: skip
    # the dials and the price act after the model, as on the ranking: the headline is the row's
    for k in ("x", "deaths_averted", "cost_per_death", "clears_bar", "cost_per_person"):
        if k in row:
            out["result"][k] = row[k]
    out["by_source"] = by_source(key, iso3, areas, reached, total, bar, scenario, shown["price"])
    out["model_meta"] = models()["models"][key]
    out["explore"] = explore_links(key, row, out["result"], scenario)
    return out


def by_source(
    key: str, iso3: str, areas: list, reached: int, total: float, bar_x: float, scenario: Scenario, price: str
) -> list[dict]:
    """The opportunity's multiple on each published source Labs holds for its country ("9.9x on the UN estimate, 4.8x
    on GBD 2023"), each run as the ``latest`` method on that one source family with everything else as chosen (the
    other stances, the person's own inputs, the dials and the price), so a reader sees how much the answer rests on
    which source. Empty when Labs holds only one."""
    from connect_labs.effectiveness import result, sources

    held = [f for f in sources.held(key, iso3) if not sources.families().get(f["family"], {}).get("shown_only")]
    if len({f["family"] for f in held}) < 2:
        return []
    keep = {k: v for k, v in scenario.judgement.items() if k not in (sources.METHOD_KEY, sources.SOURCES_KEY)}
    dials = scenario.dials_for(key)
    out = []
    for fam in dict.fromkeys(f["family"] for f in held):
        st = {**keep, sources.METHOD_KEY: "latest", sources.SOURCES_KEY: fam}
        r = result.evaluate(
            key, iso3, areas, reached, total, bar_x, judgement=st, own_inputs=scenario.overrides_for(key)
        )
        r = reprice_row({**r, "status": STATUS_MODELLED, "reached": reached, "total_usd": total}, dials, price, bar_x)
        out.append(
            {
                "source": fam,
                "short": sources.families()[fam]["short"],
                "x": r["x"],
                "model_x": r["model_x"],
                "deaths_averted": r["deaths_averted"],
            }
        )
    return out


def explore_links(key: str, row: dict, result: dict, scenario: Scenario | None = None) -> list[dict]:
    """Links into the Models explorer with this opportunity's place and its actual cost already set, under the
    scenario it was valued under (its judgement calls, and the person's own inputs beneath the delivery's place
    and cost; ``explore.link``).

    One per area its visits fell in (a delivery across several states is valued state by state), so a
    reader can test how sensitive the answer is for a real opportunity, on the same evaluator. Pooled and
    unvalued rows have no cost of their own to carry, so they get none.
    """
    from connect_labs.effectiveness import explore
    from connect_labs.effectiveness.views.models import link

    scenario = scenario or Scenario()

    if row["status"] != STATUS_MODELLED or not result.get("cost_per_person"):
        return []
    links = []
    for a in result["areas"]:
        overrides = explore.delivery_overrides(
            key, {k: v["value"] for k, v in a["inputs"].items()}, result["cost_per_person"]
        )
        links.append(
            {
                "area": a["name"],
                "level": a["level"],
                "share": a["share"],
                "path": link(key, {**scenario.overrides_for(key), **overrides}, scenario.judgement),
            }
        )
    return links
