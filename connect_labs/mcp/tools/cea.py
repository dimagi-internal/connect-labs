"""The cost-effectiveness explorer, for an agent: the same engine the Models page calls.

``cea_model_run`` runs one of Connect's models (CHC, MBW, KC) at inputs the caller sets and returns what
the Models page shows: the headline, the chain row by row, sensitivity, and the model's own scenarios and
country figures on request. It calls ``effectiveness.explore``, so an answer here is the answer on the page for
the same inputs, and it hands back the page's link with those inputs set, so the person asking can open
exactly what the agent computed.

Public inputs and arithmetic on vendored models: nothing here is specific to the caller, so it sits in the
``targeting:read`` scope with the targeting tools.

``cea_scenarios`` and ``cea_scenario_save`` keep a scenario (places, programmes, dials, assumptions, the bar) under a
name, as the scenario panel on Market size does, under the same rules (``effectiveness.saved``): a
scenario is private until shared, and a saved name is replaced only when asked.

``cea_investigations`` returns the investigation tracker (``effectiveness.investigations``): every intervention the
team is investigating, with each Labs model's range worked out now and other organisations' published figures for the
linked models, read-only. Same scope as ``cea_model_run``.

``cea_opportunities`` is the other half: the same models applied to what Connect actually delivered, read
from ``effectiveness.implementation`` (the Implementations page's figures, one function for every roll-up). It
carries what each opportunity cost and how many people it reached, so it is for full tokens only, not the
no-visit-data ones.
"""

from __future__ import annotations

from urllib.parse import urlencode

from connect_labs.effectiveness.scenario import CAP_KEYS, CAPS, KNOBS  # pure: the plan's ceilings, the dials

from ..tool_registry import MCPToolError, register
from .indicators import _selection

INCLUDE = ("sensitivity", "scenarios", "places", "inputs")

#: Every tool that runs a model takes the model version to read (``effectiveness.versions``): live unless named.
_MODEL_VERSION = {
    "model_version": {
        "type": "string",
        "description": (
            "Which model version to run: blank or `live` is what Labs serves; a draft's name (see cea_model_versions) "
            "reads that draft's specs instead. Say which version a number came from whenever it is not live."
        ),
    }
}


def _with_version(query: dict) -> dict:
    """A page link's query with the model version in it when that is not live, so the page shows what the tool did."""
    from connect_labs.effectiveness import engine

    return query if engine.version() == engine.LIVE else {**query, "model_version": engine.version()}


def _at_version(name):
    """Enter the model version a tool call names, or raise a BAD_REQUEST naming the versions there are."""
    from connect_labs.effectiveness import engine

    try:
        return engine.using(engine.resolve(name))
    except engine.UnknownVersion as exc:
        raise MCPToolError("BAD_REQUEST", exc.message) from None


def _section_schema(section: str, what: str) -> dict:
    """A tool argument for one CEA section's inputs chosen from listed values (``choices.CHOICES``): each key with its
    values, from the one declaration the pages use."""
    from connect_labs.effectiveness import choices

    keys = [c for c in choices.CHOICES if c.section == section]
    listed = "; ".join(f"{c.key} ({' | '.join(o.key for o in c.options)}: {c.label})" for c in keys)
    extra = (
        f"; {choices.REPEAT_KEY} (0-1, default {choices.DEFAULT_REPEAT:g}: mothers enrolled again, for later=richmond)"
        if section == choices.BY_KEY["later"].section
        else ""
    )
    return {
        "type": "object",
        "additionalProperties": {"type": ["string", "number"]},
        "description": f"{what}: inputs chosen from a list, by key, each set to one of its values; leave one out for "
        f"the models' own. {listed}{extra}. Each `model` default is whatever the vendored model version uses; the "
        "answer says the value. The answer's `choices` lists each with what it does and its effect.",
    }


# The scenario's inputs a tool may set beside the dials and typed model inputs, by CEA section: the Effectiveness and
# Counterfactual sections' listed inputs, the Baseline section's baseline method, and the Other section's stated
# range. The same link keys the pages write (``effectiveness.choices``), so a saved scenario keeps them.
_INPUT_PROPERTIES = {
    "effectiveness": _section_schema("effectiveness", "With `model` (and when saving): the Effectiveness section"),
    "counterfactual": _section_schema("counterfactual", "With `model` (and when saving): the Counterfactual section"),
    "baseline_method": {
        "type": "string",
        "enum": ["newest", "latest", "average", "conservative", "projected"],
        "description": (
            "With `model`: how a place's mortality inputs (CHC under-five diarrhoea deaths, MBW newborn and infant "
            "mortality as a pair, KC's risk by place with its reference re-derived on the same source) are taken "
            "from the published `sources`: newest (default: per place the most recent estimate, UN IGME 2024 for a "
            "country and GBD 2023 for a state GBD estimates), latest (the first source holding the place, one pinned "
            "release everywhere; `latest` with sources [igme] is the models' own figures), average (geometric mean, "
            "one vote per source family, latest release, matched sets kept), "
            "conservative (per place the source giving the lowest result) or projected (the latest "
            "figure carried to `baseline_year` on the same source's own trend, capped at 5% a year and 5 years; "
            "coverage is never projected). Cause shares stay the models' own. Every row with other published "
            "figures carries `source_spread` and `source_bracket` (its result under each source, and the line "
            "'9.9x using the UN estimate; other published estimates give 4.8x to 9.3x'); `baseline_inputs` lists "
            "every location input a place ran at, with source, release and method."
        ),
    },
    "sources": {
        "type": "string",
        "description": (
            "With `model`: comma list of source families, in order: igme (UN IGME / CA CODE 2024, the models' own), "
            "gbd (IHME GBD 2023), givewell (GiveWell's own published figure: Nigeria's diarrhoea deaths, GBD 2019 as "
            "GiveWell used it; the UN estimate elsewhere), survey (DHS/MICS: Labs holds no survey mortality yet, so "
            "the UN estimate stands). Default igme; igme,gbd for average and conservative."
        ),
    },
    "baseline_year": {
        "type": "integer",
        "minimum": 2000,
        "maximum": 2050,
        "description": (
            "With `model`: the year `projected` carries rates to; under any method it also projects the place "
            "counts to that year (unless target_year is set)."
        ),
    },
    "source": {
        "type": "string",
        "enum": ["default", "givewell", "ihme", "average"],
        "description": (
            "Deprecated alias, still read: default = latest&sources=igme, ihme = latest&sources=gbd, givewell = "
            "latest&sources=givewell, average = average&sources=igme,gbd (now the geometric blend, not the old "
            "arithmetic mean of every figure held). Use baseline_method and sources."
        ),
    },
    "inputs_from": {
        "type": "string",
        "enum": ["labs", "model"],
        "description": (
            "With `model`: where a country's coverage inputs come from (CHC ors, vas, dw_cov; MBW ebf). `labs` "
            "(default): Labs' newest national survey figure for each (DHS Program, newest survey per country), the "
            "published model's own where Labs holds none or its survey is newer; each row's `input_notes` "
            "(kind `labs_input`) and `baseline_inputs` say which survey and year. `model`: the published model's "
            "figures, as connect-cea-models vendored them (GiveWell-comparable). Mortality follows `baseline_method`."
        ),
    },
    "input_rule": {
        "type": "string",
        "enum": ["newest", "confident", "blend"],
        "description": (
            "With `model`, under `inputs_from=labs`: how a survey input (CHC ors, vas, dw_cov; MBW ebf) is chosen "
            "when Labs holds several national surveys for it. `newest` (default): the newest survey. `confident`: of "
            "the surveys within 5 years of the newest, the one with the smallest standard error (published interval, "
            "else sample size). `blend`: the surveys within 3 years of the newest, inverse-variance weighted. Each "
            "value's note (`input_notes`, `cea_country_inputs`) carries `rule` and every candidate survey."
        ),
    },
    "range_pct": {
        "type": "number",
        "minimum": 0,
        "maximum": 90,
        "description": (
            "With `model`: X of the stated range on every result (default 20): cost, baseline and effect each ±X%, "
            "the low end all adverse and the high end all favourable (agreed 11 Nov 2026). MBW's is downside-only. "
            "Every result carries `range: {low, high}`."
        ),
    },
}


@register(
    name="cea_model_run",
    description=(
        "Run one of Connect's cost-effectiveness models (chc = Child Health Campaign: ORS and zinc, vitamin A, "
        "deworming; mbw = Mother Baby Wellness; kc = Kangaroo Care) at inputs you set, and read the answer as a "
        "multiple of GiveWell's benchmark, with the price per person, deaths averted per 100,000 and whether it "
        "clears the bar. These are the models' own formulas, the same ones behind the live Sheets, the "
        "delivered-opportunity ranking and the cost-effectiveness explorer's Models page, so a figure here is the "
        'figure there. `overrides` maps an input key to a number; call with `include: ["inputs"]` to see every '
        "input's key, unit, low and high case, meaning and source, and its evidence card from connect-cea-models "
        "(`evidence`: research, why the model needs it, whether it holds everywhere and why, sources, and "
        "`to_confirm`: claims nobody has checked yet, `checked: false` when there are any; quote those as not yet "
        "checked) and its `history` (each change of its value: version, date, from, to, reason, sources; "
        "`unexplained` when it moved and nobody recorded why). Which components count for CHC are inputs: "
        "`va_on` and `dw_on` are 1/0 switches for vitamin A and deworming (ORS and zinc are always in). "
        "`include` adds: `sensitivity` (default; each input with a low and high case alone, then everything switched "
        "on together worst and best, per group: baseline, counterfactual, effectiveness, cost), `scenarios` (the "
        "cases the model's builders wrote, each run), `places` (the model at each country's own published figures; "
        "each place's `input_sources` says, per input, its value, source, data year and basis: survey, admin, "
        "modelled, median or default), "
        "`inputs`. `grid` runs two inputs against each other. The chain lists every row of the model. Returns "
        "`explorer_path`: the explorer page with these inputs set, to give the person asking. Modelled, not "
        "measured; quote the input values you set. `model_version` runs a draft instead of live; `spec` in the answer "
        "says which version and commit it is."
    ),
    input_schema={
        "type": "object",
        "properties": {
            **_MODEL_VERSION,
            "model": {"type": "string", "enum": ["chc", "mbw", "kc"], "default": "chc"},
            "overrides": {
                "type": "object",
                "additionalProperties": {"type": "number"},
                "description": 'Input key to value, e.g. {"cost": 2.5, "ors": 0.4, "va_on": 0}. Shares are 0-1.',
            },
            "include": {
                "type": "array",
                "items": {"type": "string", "enum": list(INCLUDE)},
                "default": ["sensitivity"],
            },
            "sensitivity_inputs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Input keys in the sensitivity; default every input with a low and a high case.",
            },
            "grid": {
                "type": "object",
                "properties": {
                    "x": {"type": "string", "description": "Input key across."},
                    "xs": {"type": "array", "items": {"type": "number"}},
                    "y": {"type": "string", "description": "Input key down."},
                    "ys": {"type": "array", "items": {"type": "number"}},
                },
                "required": ["x", "xs", "y", "ys"],
                "additionalProperties": False,
            },
            "effectiveness": {
                **_INPUT_PROPERTIES["effectiveness"],
                "description": _INPUT_PROPERTIES["effectiveness"]["description"]
                + " Their model inputs go beneath `overrides`, and delivery confidence scales the headline. "
                "later=richmond needs a place, so it is refused here: use cea_market_size.",
            },
            "counterfactual": _INPUT_PROPERTIES["counterfactual"],
            "range_pct": _INPUT_PROPERTIES["range_pct"],
            **{
                k: {
                    **_INPUT_PROPERTIES[k],
                    "description": _INPUT_PROPERTIES[k]["description"]
                    + " Here it acts on `places` (include it): each country carries `baseline`, its result under the "
                    "method, every source's result and the bracket line.",
                }
                for k in ("baseline_method", "sources", "baseline_year", "source", "inputs_from", "input_rule")
            },
        },
        "additionalProperties": False,
    },
)
def cea_model_run(
    user,
    *,
    model="chc",
    overrides=None,
    include=None,
    grid=None,
    sensitivity_inputs=None,
    effectiveness=None,
    counterfactual=None,
    range_pct=None,
    model_version=None,
    baseline_method=None,
    sources=None,
    baseline_year=None,
    source=None,
    inputs_from=None,
    input_rule=None,
):
    baseline = {
        "baseline_method": baseline_method,
        "sources": sources,
        "baseline_year": baseline_year,
        "source": source,
        "inputs_from": inputs_from,
        "input_rule": input_rule,
    }
    with _at_version(model_version):
        sections = {"effectiveness": effectiveness, "counterfactual": counterfactual}
        return _model_run(model, overrides, include, grid, sensitivity_inputs, sections, range_pct, baseline)


def _model_run(model, overrides, include, grid, sensitivity_inputs, sections=None, range_pct=None, baseline=None):
    from connect_labs.effectiveness import engine, explore

    include = ["sensitivity"] if include is None else list(include)
    unknown = [i for i in include if i not in INCLUDE]
    if unknown:
        raise MCPToolError("BAD_REQUEST", f"Unknown include {unknown}. Choose from {', '.join(INCLUDE)}.")
    from connect_labs.effectiveness import choices as choices_mod
    from connect_labs.effectiveness import ranges
    from connect_labs.effectiveness import sources as sources_mod

    link = _input_params({**(sections or {}), "range_pct": range_pct, **(baseline or {})})
    chosen = choices_mod.from_params(link)
    if choices_mod.choice(chosen, "later") == "richmond":
        raise MCPToolError("BAD_REQUEST", "later=richmond is worked out per place: use cea_market_size.")
    try:
        clean = explore.clean_overrides(model, overrides)
        # the explorer applies the chosen inputs (``explore.inputs_under``, ``effect_factor``), as the Models page does
        out = {"model": model, "run": explore.run(model, clean, chosen)}
        chosen_inputs = {k: v for k, v in choices_mod.model_overrides(chosen, model).items() if k not in clean}
        factor = choices_mod.effect_factor(chosen)
        head = out["run"]["headline"]
        multiple = head["multiple"]
        pct = choices_mod.range_pct(chosen)
        out["choices"] = {
            "used": choices_mod.phrases(chosen, True, [model]),
            "inputs_set": chosen_inputs,
            "effect_factor": factor,
            "multiple_after_factor": multiple,
            "deaths_per_100k_after_factor": head["deaths_per_100k"],
        }
        out["range"] = {
            **ranges.describe(pct, [model]),
            "multiple": ranges.band(multiple, "multiple", pct, ranges.shape(model)),
            "deaths_per_100k": ranges.band(head["deaths_per_100k"], "deaths_averted", pct, ranges.shape(model)),
        }
        if "sensitivity" in include:
            out["sensitivity"] = explore.sensitivity(model, clean, sensitivity_inputs, chosen)
        if "scenarios" in include:
            out["scenarios"] = explore.scenarios(model)
        if "places" in include:
            from connect_labs.effectiveness import sizing
            from connect_labs.effectiveness.views import results as results_view

            # the one per-country table Results by country, Rank, Compare and Market size read (KC included), at these
            # inputs and this baseline method: each place's figures and its ``baseline`` row are the same row
            rows = sizing.country_market(model, choices_mod.baseline(chosen), clean)
            out["places"] = [
                {
                    **{k: v for k, v in results_view.place_of(model, r).items() if k != "inputs"},
                    "baseline": {k: v for k, v in r.items() if k != "inputs_run"},
                }
                for r in rows
            ]
            out["baseline"] = sources_mod.describe(choices_mod.baseline(chosen))
        if "inputs" in include:
            out["inputs"] = explore.inputs(model)
        if grid:
            out["grid"] = explore.grid(model, grid["x"], grid["xs"], grid["y"], grid["ys"], clean, chosen)
    except explore.ExploreError as exc:
        raise MCPToolError("BAD_REQUEST", exc.message) from None
    from connect_labs.effectiveness.views.models import link

    out["explorer_path"] = link(model, clean, chosen)
    out["spec"] = {"version": engine.spec(model).get("version"), **engine.source()}
    out["model_version"] = engine.describe()
    return out


ROW_FIELDS = (
    "id",
    "name",
    "org_slug",
    "program_id",
    "service_name",
    "country_name",
    "country_basis",
    "active",
    "status",
    "status_text",
    "rank",
    "total_usd",
    "reached",
    "reach_basis",
    "cost_per_person",
    "model_cost_per_person",
    "model_x",
    "x",
    "clears_bar",
    "deaths_averted",
    "cost_per_death",
    "baseline_level",
    "areas_n",
    "iso3",
    "country_path",
    "notes",
)


@register(
    name="cea_opportunities",
    description=(
        "What Connect's delivered opportunities achieved, valued with Connect's cost-effectiveness models at "
        "what each actually cost: the Implementation tab's figures. Each opportunity is valued where its visits "
        "happened (district, else state, else the model's country figure; `baseline_level` says which), at its "
        "real cost per person reached, so `x` is the multiple of GiveWell's benchmark at actual cost and "
        "`model_x` is what the model gives at its own price. Select with `opportunity_ids`, `program_id`, "
        "`org_slug`, `country` (name or alpha-2), `model` (chc, mbw or kc), `active_only`; the answer carries "
        "`rollup` for exactly that selection (spend, people, deaths averted, cost per death and the "
        "spend-weighted multiple, each dollar counted once), and `programmes` splits it by Connect programme. "
        "With one opportunity and `detail: true` it adds every step: the areas, each place input with its "
        "level and source, the model's chain, and `explore` links to open it in the model explorer with its "
        "place and cost set. Rows are ranked by multiple; `limit` caps how many come back (the roll-up always "
        "covers the whole selection). Modelled, not measured; cost includes invoices paid through a "
        "programme's cost-only opportunities. It reads the same scenario as the Implementations page and "
        "Market size, spelled the same way: per-model `dials` ({model: {extra, effect, counted}}), the person's own "
        "model `overrides` ({model: {input: value}}), `bar`, `range_pct`, `price` (actual: what was paid plus "
        "extra; model: the model's own price), and the inputs chosen from a list, by section: "
        "`baseline_method` (latest, average, conservative, projected), `sources` (source families: igme, gbd, "
        "givewell, survey), `baseline_year`, `effectiveness` and `counterfactual` ({key: value}, e.g. "
        '{"confidence": "0.8"}); omit them for the models as published. The answer\'s `choices` says what was used, '
        "and `detail` adds "
        "`by_source`: the opportunity's multiple on each published source Labs holds for its country. Each row's "
        "`notes` are footnote markers into the answer's `notes` (below the bar, a model input of its country that "
        "is a fallback, published estimates that differ by more than 2x, the chosen inputs applied: quote a figure "
        "with them), and `country_path` opens its country's inputs under the same settings."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_ids": {"type": "array", "items": {"type": "integer"}},
            "program_id": {"type": "integer"},
            "org_slug": {"type": "string"},
            "country": {"type": "string", "description": "Country name or ISO alpha-2, e.g. 'Nigeria' or 'NG'."},
            "model": {"type": "string", "enum": ["chc", "mbw", "kc"]},
            "active_only": {"type": "boolean", "default": False},
            "modelled_only": {"type": "boolean", "default": True},
            "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 300},
            "detail": {"type": "boolean", "default": False},
            "baseline_method": {
                "type": "string",
                "enum": ["newest", "latest", "average", "conservative", "projected"],
            },
            "sources": {"type": "array", "items": {"type": "string", "enum": ["igme", "gbd", "givewell", "survey"]}},
            "baseline_year": {"type": "integer", "minimum": 2000, "maximum": 2050},
            "effectiveness": _INPUT_PROPERTIES["effectiveness"],
            "counterfactual": _INPUT_PROPERTIES["counterfactual"],
            "range_pct": {"type": "number", "minimum": 0},
            "dials": {
                "type": "object",
                "description": "Per model, as cea_scenario_save takes them: {model: {extra, effect, counted}}. "
                "`counted` is the share of a delivery's people believed (100 = all); `reach` is a market's.",
                "additionalProperties": {
                    "type": "object",
                    "properties": {k: {"type": "number"} for k in KNOBS},
                    "additionalProperties": False,
                },
            },
            "overrides": {
                "type": "object",
                "description": "The person's own model inputs, {model: {input: value}}, as cea_scenario_save takes "
                "them (the Models page lists each model's inputs).",
                "additionalProperties": {"type": "object", "additionalProperties": {"type": "number"}},
            },
            "bar": {"type": "number", "exclusiveMinimum": 0},
            "price": {"type": "string", "enum": ["actual", "model"], "default": "actual"},
        },
        "additionalProperties": False,
    },
)
def cea_opportunities(
    user,
    *,
    opportunity_ids=None,
    program_id=None,
    org_slug=None,
    country=None,
    model=None,
    active_only=False,
    modelled_only=True,
    limit=25,
    detail=False,
    baseline_method=None,
    sources=None,
    baseline_year=None,
    effectiveness=None,
    counterfactual=None,
    range_pct=None,
    dials=None,
    overrides=None,
    bar=None,
    price="actual",
):
    from connect_labs.effectiveness import explore
    from connect_labs.effectiveness import implementation as cea

    # the same link the Implementations page writes, read the same way (``implementation.scenario_of``, ``view``)
    params = _input_params(
        {
            "effectiveness": effectiveness,
            "counterfactual": counterfactual,
            "baseline_method": baseline_method,
            "sources": sources,
            "baseline_year": baseline_year,
            "range_pct": range_pct,
        }
    )
    params.update(_per_model_params(dials, overrides))
    if bar is not None:
        params["bar"] = bar
    params["price"] = price
    try:
        scenario = cea.scenario_of(params)
    except explore.ExploreError as exc:
        raise MCPToolError("BAD_REQUEST", exc.message) from None
    data = cea.cached_ranking(scenario)
    every = cea.view(scenario, params, data)["rows"]
    from connect_labs.effectiveness.implementation.page import footnote as footnote_rows

    wanted = set(opportunity_ids or [])
    want_country = (country or "").strip().lower()
    rows = [
        r
        for r in every
        if (not wanted or r["id"] in wanted)
        and (program_id is None or r["program_id"] == program_id)
        and (not org_slug or r["org_slug"] == org_slug)
        and (not want_country or want_country in (r["country"].lower(), r["country_name"].lower()))
        and (model is None or r.get("model") == model)
        and (not active_only or r["active"])
    ]
    if modelled_only and not wanted:
        rows = [r for r in rows if r["status"] == cea.STATUS_MODELLED]
    if wanted and len(wanted - {r["id"] for r in data["rows"]}) == len(wanted):
        raise MCPToolError("NOT_FOUND", f"None of opportunities {sorted(wanted)} is a real (non-test) opportunity.")
    shown = [dict(r) for r in rows[:limit]]  # in the page's order (``pageview.rank_rows``)
    # the Implementations page's footnotes for these rows: each row's `notes` are markers into `notes`
    bar_x = scenario.resolved_bar(data["bar_x"])
    notes = footnote_rows(shown, scenario.values(), bar_x)
    out = {
        "count": len(rows),
        "shown": len(shown),
        "bar_x": bar_x,
        "rollup": cea.rollup(rows),
        "programmes": cea.programmes(rows),
        "rows": [{k: r.get(k) for k in ROW_FIELDS} for r in shown],
        "notes": notes,
        "spec": {"generated": data["generated"], "source": data["source"]},
        "choices": {k: (data.get("choices") or {}).get(k) for k in ("used", "baseline")},
    }
    if detail:
        if len(rows) != 1:
            raise MCPToolError(
                "BAD_REQUEST", f"`detail` needs exactly one opportunity; this selection has {len(rows)}."
            )
        d = cea.opportunity_detail(rows[0]["id"], scenario, params)
        r = (d or {}).get("result") or {}
        out["detail"] = {
            "placement": d.get("placement") if d else None,
            "areas": r.get("areas"),
            "other_inputs": r.get("other_inputs"),
            "explore": (d or {}).get("explore") or [],
            "by_source": (d or {}).get("by_source") or [],
        }
    return out


# The place-and-plan choices a scenario can carry (grain, target, limits, ceilings, price basis, trust, place-scaled
# risk), shared by the sizing tool and the save tool so one scenario means the same thing to both.
_PLAN_PROPERTIES = {
    "regions": {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Regions to narrow a country to, each `ISO3:<region>`: the region's name (`NGA:Kano`) or its "
            "geoBoundaries id. A country with regions named is sized from just those regions (its other regions are "
            "left out); a country in `iso_codes` stays whole. With only regions, only those regions are sized. The "
            'answer\'s `places_asked` names what was asked for (`text`, e.g. "Nigeria: Kano, Kaduna").'
        ),
    },
    "grain": {
        "type": "string",
        "enum": ["country", "territory"],
        "default": "country",
        "description": (
            "With `model`: size countries, or each state or province (`territory`), where the best places to "
            "work show."
        ),
    },
    "target": {
        "type": "number",
        "description": (
            "With `model`: how many people to reach (the model's own unit: low-birthweight newborns for kc). "
            "Returns `plan`: the best places first, each up to the most that can be reached there (`dials."
            "reach`), with deaths averted, cost per death averted, the blended multiple and the gain over "
            "spreading the same target evenly."
        ),
    },
    "budget": {
        "type": "number",
        "description": (
            "With `model`: dollars a year to spend (e.g. 100000000 for $100M). Returns `plan` for that spend: the "
            "best places first, in the same order and under the same limits as a `target` plan, until the spend "
            "reaches the budget; `plan.budget` says what was spent and what stopped it (`budget`, `target` when a "
            "people target came first, or `capacity` when the places ran out). With several programmes each gets "
            "the budget. Every answer carries `delivery` (FLWs, LLOs, FLW-months, people over 1, 5 and 10 years, "
            "dollars a year and over 5 and 10 years) on the market, each row, the plan, each planned place and "
            "country (with the LLO Directory's counts); see `market.delivery.about` and `.source`."
        ),
    },
    "min_place": {
        "type": "number",
        "description": (
            "With `model` and `target`: leave out any place that can give fewer people than this (too small "
            "to be worth a team)."
        ),
    },
    "max_countries": {
        "type": "integer",
        "minimum": 1,
        "description": (
            "With `model` and `target`: keep to this many countries, the ones that matter most to the best "
            "plan; `plan.countries_needed` says how many it takes to reach the target at all."
        ),
    },
    # one ceiling per scenario.CAPS entry (max_conflict, max_remote, ...): a plan leaves out a place above it
    **{
        c.key: {
            "type": "number",
            "description": (
                f"With `model` and `target`: {c.label.lower()} ({c.unit}). {c.hint} " "It never changes a multiple."
            ),
        }
        for c in CAPS
    },
    "cost_basis": {
        "type": "string",
        "enum": ["model", "observed"],
        "description": (
            "With `model`: `model` (default) prices a person at the model's own figure everywhere; "
            "`observed` moves the price toward what delivered opportunities cost in that country, by how "
            "much delivery stands behind it (rows carry `price_model`, `price_observed` and how many "
            "opportunities). Observed costs come from small early programmes: read them as evidence."
        ),
    },
    "trust": {
        "type": "number",
        "minimum": 0,
        "maximum": 100,
        "default": 100,
        "description": (
            "With `model`: how far to believe each place's own figures, in %. 100 uses them fully; lower "
            "pulls "
            "a territory toward its country's and a country toward the model's, to see whether a plan "
            "survives "
            "noisy data. A plan also carries `check`: how it holds up at 50."
        ),
    },
    "place_risk": {
        "type": "boolean",
        "default": True,
        "description": (
            "With `model`: kc's baseline risk is one number for the world in the model itself, but cost-"
            "effectiveness is proportional to it, so by default it is scaled to each place's newborn "
            "mortality "
            "(the agreed rule: the published model's own figure for Uganda, 4 x newborn "
            "mortality elsewhere). False "
            "gives the model's flat figures."
        ),
    },
}

_PLAN_PROPERTIES.update(_INPUT_PROPERTIES)


def _plan_params(
    grain="country",
    target=None,
    min_place=None,
    max_countries=None,
    cost_basis=None,
    trust=100,
    place_risk=True,
    caps=None,
) -> dict:
    """The link keys for those choices; only what differs from the default is returned."""
    out = {}
    if grain and grain != "country":
        out["grain"] = grain
    if (caps or {}).get("regions"):
        from connect_labs.effectiveness import place_set

        try:
            out["regions"] = ",".join(place_set.resolve_refs(caps["regions"]))
        except place_set.PlaceError as exc:
            raise MCPToolError("BAD_REQUEST", exc.message) from None
    for key, value in (
        ("target", target),
        ("budget", (caps or {}).get("budget")),  # dollars a year; arrives with the ceilings as a keyword
        ("min_place", min_place),
        ("max_countries", max_countries),
        *[(k, v) for k, v in (caps or {}).items() if k in CAP_KEYS],
        ("cost_basis", None if cost_basis in (None, "model") else cost_basis),
        ("trust", None if trust == 100 else trust),
        ("place_risk", "0" if _is_off(place_risk) else None),
    ):
        if value is not None:
            out[key] = value
    out.update(_input_params(caps or {}))
    return out


def _per_model_params(dials: dict | None, overrides: dict | None) -> dict:
    """The link keys for per-model dials (``{model: {dial: value}}`` -> ``<model>_<dial>``) and the person's own model
    inputs (``{model: {input: value}}`` -> ``i.<model>.<input>``), as every scenario page spells them; a model or dial
    that does not exist is refused in words (an input is checked by ``Scenario.from_params``)."""
    from connect_labs.effectiveness import engine

    out = {}
    for kind, per_model in (("dials", dials), ("overrides", overrides)):
        for model, changes in (per_model or {}).items():
            if model not in engine.MODELS:
                raise MCPToolError(
                    "BAD_REQUEST", f"`{kind}` names {model!r}, which is not a model: {', '.join(engine.MODELS)}."
                )
            for key, value in changes.items():
                if kind == "dials":
                    if key not in KNOBS:
                        raise MCPToolError("BAD_REQUEST", f"{key!r} is not a dial: {', '.join(KNOBS)}.")
                    out[f"{model}_{key}"] = value
                else:
                    out[f"i.{model}.{key}"] = value
    return out


def _input_params(given: dict) -> dict:
    """The link keys for the inputs a tool was given by section (``effectiveness``, ``counterfactual``: listed inputs;
    the Baseline section's baseline method; the Other section's ``range_pct``); anything unknown, or given in the
    wrong section, is refused with what it could be, so an agent never believes an input was applied when it was not.
    """
    from connect_labs.effectiveness import choices, ranges, sources

    out = {}
    for section in ("effectiveness", "counterfactual"):
        for key, value in (given.get(section) or {}).items():
            known = [c.key for c in choices.CHOICES if c.section == section]
            if section == choices.BY_KEY["later"].section:
                known.append(choices.REPEAT_KEY)
            if key not in known:
                raise MCPToolError(
                    "BAD_REQUEST",
                    f"{key!r} is not one of the {section} section's inputs chosen from a list: {', '.join(known)}"
                    " (place_risk is its own argument; Baseline's are baseline_method, sources and baseline_year).",
                )
            if key == choices.REPEAT_KEY:
                if not 0 <= float(value) <= 1:
                    raise MCPToolError("BAD_REQUEST", "repeat_enrol is a share, 0 to 1.")
                out[key] = value
                continue
            options = [o.key for o in choices.BY_KEY[key].options]
            if str(value) not in options:
                raise MCPToolError("BAD_REQUEST", f"{key} is one of {', '.join(options)}, not {value!r}.")
            out[key] = str(value)
    legacy = given.get("source")
    if legacy is not None and legacy not in sources.LEGACY:
        raise MCPToolError("BAD_REQUEST", f"source is one of {', '.join(sources.LEGACY)}, not {legacy!r}.")
    asked = {k: given.get(k) for k in choices.BASELINE_KEYS if given.get(k) not in (None, "")}
    if legacy and not asked.get(sources.METHOD_KEY) and not asked.get(sources.SOURCES_KEY):
        asked = {**sources.LEGACY[legacy], **asked}
    if asked.get(sources.METHOD_KEY) and asked[sources.METHOD_KEY] not in sources.METHODS:
        raise MCPToolError(
            "BAD_REQUEST",
            f"baseline_method is one of {', '.join(sources.METHODS)}, not {asked[sources.METHOD_KEY]!r}.",
        )
    from connect_labs.effectiveness import labs_inputs

    if asked.get(labs_inputs.KEY) is not None and str(asked[labs_inputs.KEY]) not in labs_inputs.OPTIONS:
        raise MCPToolError(
            "BAD_REQUEST", f"inputs_from is one of {', '.join(labs_inputs.OPTIONS)}, not {asked[labs_inputs.KEY]!r}."
        )
    if asked.get(labs_inputs.RULE_KEY) is not None and str(asked[labs_inputs.RULE_KEY]) not in labs_inputs.RULES:
        raise MCPToolError(
            "BAD_REQUEST",
            f"input_rule is one of {', '.join(labs_inputs.RULES)}, not {asked[labs_inputs.RULE_KEY]!r}.",
        )
    if asked.get(sources.SOURCES_KEY) is not None:
        raw = asked[sources.SOURCES_KEY]
        items = raw if isinstance(raw, list) else str(raw).split(",")
        bad = [x for x in items if str(x).strip().lower() not in (*sources.FAMILIES, "ihme")]
        if bad:
            raise MCPToolError("BAD_REQUEST", f"sources are {', '.join(sources.FAMILIES)}; not {bad}.")
        asked[sources.SOURCES_KEY] = ",".join(str(x).strip() for x in items)
    out.update(choices.to_params(sources.from_params(asked)))
    if given.get("range_pct") is not None:
        if not 0 <= float(given["range_pct"]) <= ranges.MAX_PCT:
            raise MCPToolError("BAD_REQUEST", f"range_pct is 0 to {ranges.MAX_PCT:g}.")
        out[choices.RANGE_KEY] = given["range_pct"]
    return out


def _is_off(switch) -> bool:
    """A true/false argument that is false, whether it arrived as a boolean or as the text of one."""
    return switch is False or str(switch).strip().lower() in ("0", "false", "off", "no")


@register(
    name="cea_market_size",
    description=(
        "Size a market: what it would cost to reach everyone a selection of places holds. With `model` (chc, mbw "
        "or kc) it prices them at that Connect model's own cost per person per year, runs the model at each "
        "country's published figures and says where it clears GiveWell's bar: the Market size page's answer, with "
        "a link to it. Without `model` it takes a unit cost you set: a NON-MODEL ESTIMATE (spend = units x your "
        "price), with no multiple, no deaths averted and none of the models' figures behind it; the answer says so "
        "in `estimate`. Use `model` for any figure a CEA page shows. For the unit-cost mode two things must be "
        "fixed and neither can be inferred from the "
        "data: what one unit costs, and what a unit IS — a birth, a child under 5, a "
        "person, a household, or a case of disease. Which applies is a property of the "
        "programme (KMC is priced per LOW-BIRTHWEIGHT newborn -- 'lbw_birth' -- a bednet per "
        "child, a water connection per household), so it is chosen, not guessed. Returns "
        "the absorbable spend, the unit count behind it, and any caveat -- including how "
        "many units rest on a regional rather than national rate ('regional_proxy_units'). "
        "Where an indicator implies no case count the 'case' basis is declined rather "
        "than approximated."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "indicator": {"type": "string"},
            "threshold": {"type": "number"},
            "basis": {
                "type": "string",
                # 'case_year' was implemented and reachable in Python but missing from
                # this enum, so no MCP caller could select it. That is not a cosmetic
                # gap: 'case' is a survey recall window (a fortnight) and 'case_year' is
                # a year of the same episodes, and for ORS across Africa they are
                # 10.8M against 215.1M. Costing a year of supply on the fortnight figure
                # under-prices it roughly twentyfold, and the enum offered only the
                # fortnight.
                "enum": ["birth", "lbw_birth", "under_5", "person", "household", "case", "case_year"],
                "description": (
                    "What one unit of cost buys. 'lbw_birth' counts births under 2,500 g "
                    "(births x the UNICEF-WHO national low-birthweight rate) -- the KMC "
                    "denominator, roughly a seventh of 'birth'; it includes small-for-"
                    "gestational-age term babies and most preterm babies but not preterm "
                    "babies of 2,500 g or more. 'case' counts a survey recall window "
                    "(a fortnight); 'case_year' counts a year of the same episodes -- "
                    "pick deliberately, they differ by more than an order of magnitude."
                ),
            },
            "unit_cost": {"type": "number", "description": "USD per unit."},
            "model": {
                "type": "string",
                "enum": ["chc", "mbw", "kc"],
                "description": (
                    "Size the market at this Connect model's own cost per person per year instead of `basis` and "
                    "`unit_cost`: the same answer as the Market size page for the same places and inputs, run at each "
                    "country's published figures, with the part where the model clears the bar. Returns "
                    "`explorer_path`, the page with these inputs set."
                ),
            },
            "overrides": {
                "type": "object",
                "additionalProperties": {"type": "number"},
                "description": "With `model`: input key to value, as for cea_model_run.",
            },
            "bar": {"type": "number", "description": "With `model`: GiveWell's bar in multiples of the benchmark."},
            "resolution": {"type": "string", "enum": ["national", "subnational"], "default": "subnational"},
            "method": {"type": "string"},
            "iso_codes": {"type": "array", "items": {"type": "string"}},
            "reach": {
                "type": "number",
                "description": (
                    "Share of the units present that a campaign actually reaches, 0-1. Default 1.0, "
                    "which prices a programme nobody has run: independent post-round surveys of "
                    "door-to-door campaigns measure 70-92%. The response returns both 'units_present' "
                    "and the reached 'units' the cost is built on, so the assumption stays visible."
                ),
            },
            "target_year": {
                "type": "integer",
                "description": "Carry counts to the delivery year before costing. See indicators_select.",
            },
            **_PLAN_PROPERTIES,
            **_MODEL_VERSION,
            "dials": {
                "type": "object",
                "properties": {k: {"type": "number"} for k in KNOBS},
                "additionalProperties": False,
                "description": (
                    "With `model`: `extra` dollars a person a year the model does not count (below zero when delivery "
                    "is cheaper), `effect` as % of the model's, `reach` as the most % of a place's cases that can be "
                    "reached (kc starts at 50, the others at 100)."
                ),
            },
            "models": {
                "type": "array",
                "items": {"type": "string", "enum": ["chc", "mbw", "kc"]},
                "minItems": 1,
                "description": (
                    "Several programmes at once (instead of `model`), for `by_country`. `dials` then apply to each; "
                    "`overrides` need a single model."
                ),
            },
            "by_country": {
                "type": "boolean",
                "default": False,
                "description": (
                    "With `model` or `models`: the answer one row per country, a column group per programme "
                    "(multiple and whether it clears the bar, people, cost a year, deaths averted), the best "
                    "programme per country, totals with the part that clears the bar, and every footnote numbered "
                    "once (`notes`: below the bar, sized at country level, regional low-birthweight rate, sources "
                    "disagree, births far from the UN's, not valued, partial counts, KC's single risk figure, a model "
                    "input that is a fallback, inputs applied). The table the Market size page "
                    "shows under 'By country', with `csv_path` for the same as a spreadsheet; each row's `path` opens "
                    "the country's inputs (`cea_country_inputs`)."
                ),
            },
        },
        "required": ["indicator"],
        "additionalProperties": False,
    },
)
def cea_market_size(
    user,
    *,
    indicator,
    basis=None,
    unit_cost=None,
    model=None,
    overrides=None,
    bar=None,
    threshold=None,
    resolution="subnational",
    method=None,
    iso_codes=None,
    reach=1.0,
    target_year=None,
    grain="country",
    target=None,
    dials=None,
    place_risk=True,
    min_place=None,
    max_countries=None,
    cost_basis=None,
    trust=100,
    model_version=None,
    models=None,
    by_country=False,
    **caps,
):
    if models and not model:
        model = models[0]
    if caps.get("regions") and not model:
        raise MCPToolError("BAD_REQUEST", "`regions` size a model's market: give `model` (chc, mbw or kc) with them.")
    with _at_version(model_version):
        out = _market_size(
            indicator=indicator,
            basis=basis,
            unit_cost=unit_cost,
            model=model,
            overrides=overrides,
            bar=bar,
            threshold=threshold,
            resolution=resolution,
            method=method,
            iso_codes=iso_codes,
            reach=reach,
            target_year=target_year,
            grain=grain,
            target=target,
            dials=dials,
            place_risk=place_risk,
            min_place=min_place,
            max_countries=max_countries,
            cost_basis=cost_basis,
            trust=trust,
            models=models,
            by_country=by_country,
            **caps,
        )
        if model and isinstance(out, dict):
            from connect_labs.effectiveness import engine

            out["model_version"] = engine.describe()
        return out


#: Said on every unit-cost answer (``basis`` + ``unit_cost``), so no one quotes it as a model's figure.
NON_MODEL_NOTE = (
    "A non-model estimate: the units counted times the unit cost you gave. No CEA model ran, so there is no multiple, "
    "no deaths averted and nothing that says whether it clears the bar; it can differ from Market size for the same "
    "places (Market size prices each programme at its model's own cost and counts its own people). Use `model` for a "
    "figure to share."
)


def _market_size(
    *,
    indicator,
    basis,
    unit_cost,
    model,
    overrides,
    bar,
    threshold,
    resolution,
    method,
    iso_codes,
    reach,
    target_year,
    grain,
    target,
    dials,
    place_risk,
    min_place,
    max_countries,
    cost_basis,
    trust,
    models=None,
    by_country=False,
    **caps,
):
    if model:
        return _market_size_by_model(
            models=models,
            by_country=by_country,
            model=model,
            overrides=overrides,
            bar=bar,
            indicator=indicator,
            threshold=threshold,
            resolution=resolution,
            method=method,
            iso_codes=iso_codes,
            target_year=target_year,
            grain=grain,
            target=target,
            dials=dials,
            place_risk=place_risk,
            min_place=min_place,
            max_countries=max_countries,
            cost_basis=cost_basis,
            trust=trust,
            caps=caps,
        )
    if basis is None or unit_cost is None:
        raise MCPToolError(
            "BAD_REQUEST",
            "Give `model` (chc, mbw or kc) to size a market at that model's price, "
            "or `basis` and `unit_cost` to size it at your own.",
        )
    from connect_labs.effectiveness import interventions as interventions_mod

    legal = [b.value for b in interventions_mod.UnitBasis]
    # The count fields every indicators tool speaks -- rows and totals carry
    # 'pop_u5'/'births'/'pop_total', and indicators_compare_criteria's `count` takes
    # them verbatim -- while a basis is named for the unit rather than the column.
    # Reusing the field you just read off a selection is the obvious move and it used
    # to fail. Derived from measure_for() so it cannot drift from the real mapping.
    aliases = {}
    for b in interventions_mod.UnitBasis:
        if b in (interventions_mod.UnitBasis.DISEASE_CASE, interventions_mod.UnitBasis.CASE_YEAR):
            continue  # these resolve against the indicator, so they have no fixed column
        column = interventions_mod.measure_for(b)
        if column:
            aliases[column] = b.value

    requested = basis
    if basis in aliases:
        basis = aliases[basis]
    try:
        unit_basis = interventions_mod.UnitBasis(basis)
    except ValueError:
        raise MCPToolError(
            "BAD_REQUEST",
            f"Unknown basis {requested!r}. Choose one of: {', '.join(legal)}. "
            f"(Count-field names are accepted too: {', '.join(sorted(aliases))}.)",
        ) from None

    cases_measure = interventions_mod.measure_for(unit_basis, indicator)
    if cases_measure is None:
        alternatives = [b for b in legal if b not in ("case", "case_year")]
        raise MCPToolError(
            "BAD_REQUEST",
            f"A {basis!r} basis has no count for {indicator!r} — that indicator implies no "
            "case count, so pricing per case would be an approximation dressed as a figure. "
            f"Choose one of: {', '.join(alternatives)}.",
        )

    if not 0 < reach <= 1:
        raise MCPToolError("BAD_REQUEST", f"reach must be between 0 and 1, got {reach!r}")

    selection, measure, chosen = _selection(
        indicator,
        threshold,
        resolution,
        method,
        iso_codes,
        extra_counts=(cases_measure,),
        target_year=target_year,
    )
    present = selection.totals.get(cases_measure)
    # Present and reached are different numbers, and a programme is costed on
    # the second. Door-to-door campaigns measure 70-92% in post-round surveys;
    # costing at 100% prices a programme nobody has run.
    units = None if present is None else present * reach
    got, of = selection.coverage.get(cases_measure, (0, 0))
    proxied = selection.regional_proxy_units.get(cases_measure, 0)
    caveats = []
    if of and got < of:
        caveats.append(
            f"{of - got} of {of} selected units carry no {cases_measure} figure and contribute "
            "nothing, so this is a floor rather than a total."
        )
    if proxied:
        caveats.append(
            f"{proxied} of {of} selected units' {cases_measure} rest on a REGIONAL aggregate rate: "
            "their country publishes no national estimate, so its UN subregion's figure is applied. "
            "Included in the total, not a national measurement."
        )
    if selection.births_implausible_units:
        caveats.append(
            f"{selection.births_implausible_units} selected units carry a births figure outside the "
            "plausible range for their under-five population; any births-based count here is suspect "
            "until they are explained."
        )
    return {
        # the unit-cost mode is arithmetic on a price you set, not a cost-effectiveness model's answer
        "estimate": "non_model",
        "estimate_note": NON_MODEL_NOTE,
        "indicator": indicator,
        "threshold": selection.threshold,
        "method": chosen,
        "basis": basis,
        "counts_measure": cases_measure,
        "units_present": round(present) if present is not None else None,
        "reach": reach,
        "projected_to": selection.projected_to,
        "units": round(units) if units is not None else None,
        "unit_cost": unit_cost,
        "absorbable_usd": round(units * unit_cost) if units is not None else None,
        "coverage": {"units_with_a_figure": got, "of_units_selected": of},
        "is_floor": bool(of and got < of),
        "regional_proxy_units": proxied,
        "births_implausible_units": selection.births_implausible_units,
        "caveat": " ".join(caveats) or None,
    }


def _market_size_by_model(
    *,
    model,
    overrides,
    bar,
    indicator,
    threshold,
    resolution,
    method,
    iso_codes,
    target_year,
    grain="country",
    target=None,
    dials=None,
    place_risk=True,
    min_place=None,
    max_countries=None,
    cost_basis=None,
    trust=100,
    caps=None,
    models=None,
    by_country=False,
):
    """``cea_market_size`` with a model: the same ``effectiveness.sizing`` the Market size page calls,
    so an agent's answer is the page's for the same scenario. The tool only turns its arguments into a scenario."""
    from urllib.parse import urlencode

    from django.urls import reverse

    from connect_labs.effectiveness import engine, explore, sizing
    from connect_labs.effectiveness.scenario import EVERYWHERE, KNOBS, Scenario

    from .indicators import _imports, _resolve_method

    chosen_models = list(dict.fromkeys(models or [model]))
    for m in chosen_models:
        if m not in engine.MODELS:
            raise MCPToolError("BAD_REQUEST", f"Unknown model {m!r}. Choose one of: {', '.join(engine.MODELS)}.")
    if len(chosen_models) > 1 and not by_country:
        raise MCPToolError(
            "BAD_REQUEST", "Several `models` are answered one row per country: add `by_country: true`, or give one."
        )
    if len(chosen_models) > 1 and overrides:
        raise MCPToolError("BAD_REQUEST", "`overrides` are one model's inputs: give a single model with them.")
    availability_mod, _, _, measures_mod, methods_mod, _, _ = _imports()
    params = {"models": ",".join(chosen_models), "indicator": indicator}
    if indicator != EVERYWHERE:
        if indicator not in measures_mod.MEASURES:
            raise MCPToolError("BAD_REQUEST", f"Unknown indicator {indicator!r}. Call indicators_list to list them.")
        params["method"] = _resolve_method(availability_mod, methods_mod, indicator, resolution, method)
    for key, value in (
        ("threshold", threshold),
        ("iso", ",".join(iso_codes) if iso_codes else None),
        ("target_year", target_year),
        ("bar", bar),
    ):
        if value is not None:
            params[key] = value
    params.update(_plan_params(grain, target, min_place, max_countries, cost_basis, trust, place_risk, caps))
    for key, value in (dials or {}).items():
        if key not in KNOBS:
            raise MCPToolError("BAD_REQUEST", f"{key!r} is not a dial: {', '.join(KNOBS)}.")
        for m in chosen_models:
            params[f"{m}_{key}"] = value
    params.update({f"i.{model}.{k}": v for k, v in (overrides or {}).items()})
    try:
        scenario = Scenario.from_params({k: str(v) for k, v in params.items()})
        payload = sizing.market_of(scenario)
    except explore.ExploreError as exc:
        raise MCPToolError("BAD_REQUEST", exc.message) from None
    sel, sized = payload["selection"], payload["models"][0]
    # The page's own link: Market size has the map, the plan and the country table.
    page = "cea:market"
    if by_country:
        return by_country_answer(payload, page)
    out = {
        "indicator": indicator,
        "threshold": sel["threshold"],
        "method": sel["method"],
        "bar": payload["bar"],
        "overrides": scenario.inputs_for(model),
        "dials": scenario.dials_for(model),
        "grain": scenario.places.grain,
        "countries": sel["countries"],
        "places": sel["places"],
        # the places asked for, as every page names them: whole countries and the regions chosen in a country
        "places_asked": sel.get("places_asked"),
        # names, as ever; ``not_sized`` is every requested country left out, each with why (connect-labs#3371)
        "countries_with_no_data": sel["unsupported"],
        "not_sized": sel.get("not_sized", []),
        "sized_nationally": sel.get("sized_nationally", []),
        "without_survey": sel.get("without_survey", []),
        "market": sized,
        # the chosen inputs this answer took, what each does, and the stated range rule behind every `range`
        "choices": payload["choices"],
        "range": {**payload["range"], "overall": payload["overall"]["range"]},
        "explorer_path": f"{reverse(page)}?{urlencode(_with_version(payload['link']))}",
        "caveat": (
            "A year of cost to reach the people a programme can reach in these places, at the model's price. A place "
            "with no published model figures counts in the market and never in the part that clears the bar; a place "
            "with no count makes the total a floor. With indicator 'all', a country no survey can place is sized whole"
            " from its own counts (`sized_nationally`, its rows `sized_at: country`); every requested country left "
            "out is in `not_sized` with why. `without_survey` names the countries whose survey has no figure for some "
            "regions: with indicator 'all' their people are counted at the country's figures (rows `sized_at: "
            "unsurveyed_region`, or `unsurveyed` on a country's row), and any in `uncounted` are missing, so say that "
            "country's total is too low. At the territory grain, regions of a country named in `iso_codes` "
            "that the threshold left out are in `market.below_threshold`, valued the same way but in no total or "
            "plan: name them when ranking a country's regions. Kangaroo Care's risk is scaled to each place's "
            "newborn mortality "
            "by "
            "the agreed rule (the model's own figure where it sets the country, otherwise 4 x newborn mortality): "
            "`market.place_risk` says whether, and "
            "`place_risk: false` gives the model's flat figures. Cost per place is the model's, not measured. "
            "`delivery` (on the market, its rows and the plan): FLWs, LLOs and people over years by the Workforce "
            "estimates tab of Shayoni's Input sheet, at this scenario's reach; FLWs and LLOs rounded up per place. "
            "Quote a result with its `range` (the crude ±X% rule in `range.rule`) and say which `choices.used` it "
            "rests on."
        ),
    }
    if sized.get("plan"):
        out["plan"] = sized["plan"]
    return out


def by_country_answer(payload: dict, page: str = "cea:market") -> dict:
    """A sized scenario one row per country with its footnotes (``bycountry.of_scenario``): what Market size
    shows under "By country", with each country's page and the CSV."""
    from django.urls import reverse

    from connect_labs.effectiveness import bycountry

    query = urlencode(_with_version(payload["link"]))
    table = bycountry.of_scenario(payload)
    for r in table["rows"]:
        r["path"] = f"{reverse('cea:country', args=[r['iso3']])}?{query}"
    return {
        "by_country": table,
        "bar": payload["bar"],
        "choices": payload["choices"]["used"],
        "baseline": payload["choices"]["baseline"]["label"],
        "not_sized": payload["selection"].get("not_sized", []),
        "sized_nationally": payload["selection"].get("sized_nationally", []),
        "without_survey": payload["selection"].get("without_survey", []),
        "places_asked": payload["selection"].get("places_asked"),
        "explorer_path": f"{reverse(page)}?{query}",
        "csv_path": f"{reverse('cea:market_by_country_csv')}?{query}",
        "range": payload["range"],
        "caveat": (
            "Every figure is the sizing's: a row adds up a country's territories (its multiple blended by spend). "
            "Quote a figure with the notes its markers point to (`notes`, numbered once per table); "
            "`cea_country_inputs` gives every input behind a country."
        ),
    }


_SAVED_STATUS = {403: "PERMISSION_DENIED", 404: "NOT_FOUND", 409: "CONFLICT"}


def _saved_error(exc) -> MCPToolError:
    return MCPToolError(_SAVED_STATUS.get(exc.status, "BAD_REQUEST"), exc.message)


@register(
    name="cea_scenarios",
    description=(
        "Saved cost-effectiveness scenarios: the places, programmes, dials, assumptions and bar someone chose on "
        "Market size, kept under a name. With no `id`, lists the caller's own scenarios and the "
        "ones others have shared (`mine`, `shared`), each with its `params` (the page link as a dict), `note`, "
        "`models_changed` (the programmes whose model has moved since it was saved, so its numbers may differ), "
        "`description` (the scenario in the CEA's own terms: its programmes and places, then for each area, Baseline, "
        "Counterfactual, Effectiveness, Cost and Other, the values that matter there and every way it departs from "
        "the models as published, each with its value, the model's value and the link key of its control; the plan's "
        "limits apart) and `open_path`, where it opens on Market size. With an `id`, returns that one; add "
        "`run: true` to size its "
        "market now, with the models as they are today (the answer `cea_market_size` gives for the same scenario), "
        "or under a draft with `model_version`. `frozen` is set on a scenario submitted to a funder: when, `note`, "
        "`link`, the model version and commit, the `headline` it gave then, its `baseline` method and the `inputs` "
        "behind it. Quote a frozen scenario's frozen numbers as what was submitted; with an `id`, when its models "
        "have moved since (`models_moved`), `now` is today's headline beside them and `moves` what changed."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "run": {"type": "boolean", "default": False},
            "by_country": {
                "type": "boolean",
                "default": False,
                "description": (
                    "With `id` and `run`: return its market one row per country with footnotes (as "
                    "`cea_market_size` `by_country`) instead of the full answer."
                ),
            },
            **_MODEL_VERSION,
        },
        "additionalProperties": False,
    },
)
def cea_scenarios(user, *, id=None, run=False, model_version=None, by_country=False):
    from connect_labs.effectiveness import engine, explore, frozen, saved, sizing

    try:
        if id is None:
            return _for_canopy(saved.listing(user))
        record = saved.get(user, id)
        out = _for_canopy({**saved.as_dict(record, user), "frozen": frozen.view(record, current=True)})
        if run:
            with _at_version(model_version):
                try:
                    market = sizing.market_of(saved.scenario_of(record))
                    if by_country:
                        out.update(by_country_answer(market, "cea:market"))
                    else:
                        out["market"] = market
                except explore.ExploreError as exc:
                    raise MCPToolError("BAD_REQUEST", f"That scenario can no longer be run: {exc.message}") from None
                out["model_version"] = engine.describe()
        return out
    except saved.SavedError as exc:
        raise _saved_error(exc) from None


def _for_canopy(out: dict) -> dict:
    """Add how to use the scenario pages' own actions, for a caller that is canopy's panel (the only one with them)."""
    from connect_labs.effectiveness import agent_guidance

    from .labsdata import _from_canopy

    return (
        {**out, "page_actions": agent_guidance.PAGE_ACTIONS, "reading_figures": agent_guidance.READING_FIGURES}
        if _from_canopy()
        else out
    )


@register(
    name="cea_scenario_save",
    is_write=True,
    description=(
        "Save a cost-effectiveness scenario under a name, for the caller. Private unless `shared` is true (then every "
        "signed-in Labs user can read and copy it; only the caller can replace or delete it). Saving a name the "
        "caller already has is refused unless `overwrite` is true. Give the scenario as the pages do: `models` "
        "(chc, kc, "
        "mbw), `indicator` (a burden indicator such as u5mr, or `all` for everywhere with data) and its `threshold`, "
        "`iso_codes` (blank for all Africa), `bar`, `dials` per model (`extra` dollars a person a year, `effect` and "
        "`reach` as percent of the model's and of the people in the places) and `overrides` per model "
        "(input key to number; `cea_model_run` with include `inputs` lists the keys). Anything left out is the models "
        "as published. Also `grain` (country or territory), `target` (people to reach), the plan limits (`min_place`, "
        "`max_countries` and the ceilings `max_conflict`, `max_remote`), `cost_basis`, `trust` and `place_risk`, "
        "`budget` (dollars a year), as for cea_market_size. Returns the saved scenario and `open_path`."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "name": {"type": "string", "maxLength": 200},
            "note": {"type": "string"},
            "shared": {"type": "boolean", "default": False},
            "overwrite": {"type": "boolean", "default": False},
            "models": {"type": "array", "items": {"type": "string", "enum": ["chc", "kc", "mbw"]}, "minItems": 1},
            "indicator": {"type": "string", "default": "all"},
            "threshold": {"type": "number"},
            "iso_codes": {"type": "array", "items": {"type": "string"}},
            "bar": {"type": "number"},
            "dials": {
                "type": "object",
                "additionalProperties": {
                    "type": "object",
                    "properties": {k: {"type": "number"} for k in KNOBS},
                    "additionalProperties": False,
                },
            },
            "overrides": {
                "type": "object",
                "additionalProperties": {"type": "object", "additionalProperties": {"type": "number"}},
            },
            "group": {
                "type": "integer",
                "description": (
                    "Put the scenario in this scenario group (an id from cea_scenario_groups; one the caller made), "
                    "last in its order, so it can be walked through and compared with the others."
                ),
            },
            "derived_from": {
                "type": "integer",
                "description": "The scenario this one was made from by changing something (its id): a branch.",
            },
            **_PLAN_PROPERTIES,
        },
        "required": ["name", "models"],
        "additionalProperties": False,
    },
)
def cea_scenario_save(
    user,
    *,
    name,
    models,
    note="",
    shared=False,
    overwrite=False,
    indicator="all",
    threshold=None,
    iso_codes=None,
    bar=None,
    dials=None,
    overrides=None,
    grain="country",
    target=None,
    min_place=None,
    max_countries=None,
    cost_basis=None,
    trust=100,
    place_risk=True,
    group=None,
    derived_from=None,
    **caps,
):
    from connect_labs.effectiveness import saved

    params = {"models": ",".join(models), "indicator": indicator}
    if threshold is not None:
        params["threshold"] = threshold
    if iso_codes:
        params["iso"] = ",".join(iso_codes)
    if bar is not None:
        params["bar"] = bar
    params.update(_plan_params(grain, target, min_place, max_countries, cost_basis, trust, place_risk, caps))
    params.update(_per_model_params(dials, overrides))
    try:
        record, created = saved.save(
            user, name, params, note=note, shared=shared, overwrite=overwrite, group=group, derived_from=derived_from
        )
    except saved.SavedError as exc:
        raise _saved_error(exc) from None
    return {**saved.as_dict(record, user), "created": created}


@register(
    name="cea_scenario_groups",
    description=(
        "Scenario groups: scenarios that are all about one question, kept together. With no `id`, lists the "
        "caller's own groups and the shared ones, each with its `question`, its `summary` (the page's Notes: what "
        "the scenarios showed, what was decided, what is open: read it before continuing the work) and its scenarios "
        "in order. "
        "With an `id`, returns that group and, with `compare` (default true), its scenarios side by side: what "
        "each sets, what each gave (deaths averted with its range, cost, cost per death, the multiple, people, "
        "places, countries, steadiness, the people resting on a regional rate), the change against the reference "
        "scenario (`reference`, default the first compared), the best of each result, what differs in words, each "
        "scenario's `description` (its programmes, places and, area by area of the CEA, what it changes from the "
        "models as published, as `cea_scenarios` gives it), and "
        "what has moved since each scenario was last baselined (`drift`). Much smaller than `cea_market_size` for "
        "the same scenarios. `rebaseline: true` (the group's owner) makes what each gives now the figure later runs "
        "are compared with. `model_version` compares the group under a draft instead of live (re-baselining is live "
        "only); cea_model_versions says what a draft moves against live."
    ),
    input_schema={
        "type": "object",
        "properties": {
            **_MODEL_VERSION,
            "id": {"type": "integer"},
            "compare": {"type": "boolean", "default": True},
            "reference": {
                "type": "integer",
                "description": "A scenario id in the group to compare the others against.",
            },
            "rebaseline": {"type": "boolean", "default": False},
            "scenario_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "description": (
                    "With an `id`: compare only these of the group's scenarios (the page's 'Compare selected', "
                    "`?sel=`), for the side by side and for `by_country`. `reference` must be one of them, else the "
                    "first is. Changes are only measured between scenarios of the same programme(s). Omit for all."
                ),
            },
            "by_country": {
                "type": "boolean",
                "default": False,
                "description": (
                    "With an `id`: the group's scenarios one row per country instead of side by side: a column group "
                    "per scenario and programme (headed e.g. 'MBW — with 30 Nov deep-dive changes'), each with the "
                    "multiple and whether it clears the bar, people, cost a year and deaths averted; the best column "
                    "per country; totals per scenario with the part that clears the bar; and every footnote numbered "
                    "once (`notes`; a country a scenario does not size shows no figures there, with a note saying "
                    "why). The group page's 'By country across these scenarios', with `csv_path`; each row's `path` "
                    "opens the country's inputs under every scenario (`cea_country_inputs` with `group_id`)."
                ),
            },
        },
        "additionalProperties": False,
    },
)
def cea_scenario_groups(
    user,
    *,
    id=None,
    compare=True,
    reference=None,
    rebaseline=False,
    model_version=None,
    by_country=False,
    scenario_ids=None,
):
    with _at_version(model_version):
        return _scenario_groups(user, id, compare, reference, rebaseline, by_country, scenario_ids)


def _scenario_groups(user, id, compare, reference, rebaseline, by_country=False, scenario_ids=None):
    from django.urls import reverse

    from connect_labs.effectiveness import saved, scenario_groups
    from connect_labs.effectiveness.views.groups import _jsonable, with_paths

    try:
        if id is None:
            return _for_canopy({"groups": scenario_groups.listing(user)})
        group = scenario_groups.get(user, id)
        if by_country:
            table = with_paths(scenario_groups.by_country(user, group, scenario_ids), f"group={id}")
            csv = reverse("cea:group_by_country_csv", args=[id])
            if table["selected"]:
                csv += "?sel=" + ",".join(map(str, table["selected"]))
            return _for_canopy({**table, "csv_path": csv})
        if not compare:
            return _for_canopy(scenario_groups.as_dict(group, user))
        data = scenario_groups.compare_group(
            user, group, reference=reference, rebaseline=rebaseline, selected=scenario_ids
        )
        return _for_canopy(_jsonable(data))
    except saved.SavedError as exc:
        raise _saved_error(exc) from None


@register(
    name="cea_country_inputs",
    description=(
        "One country's input register: for each programme of a scenario, every model input with the model's own "
        "value for the country, the value the scenario ran at (after Labs' baseline method, the chosen inputs and the "
        "scenario's own changes), its source, year and basis (survey, admin, modelled, median, default, regional), "
        "whether Labs changed it and how, and which inputs rest on a fallback (a median, admin data, a survey ten or "
        "more years old, an older survey because the newer one is not published); then the counts of people and "
        "where they come from, the country's results and their footnotes. The country page's answer. Give the "
        "scenario as `scenario_id` (a saved one), `group_id` (every scenario of a group, one register each), or "
        '`params` (a page link\'s keys, e.g. {"models": "chc,mbw", "later": "1.5"}); none is the '
        "models as published, everywhere."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "iso3": {"type": "string", "pattern": "^[A-Za-z]{3}$"},
            "scenario_id": {"type": "integer"},
            "group_id": {"type": "integer"},
            "params": {"type": "object", "additionalProperties": {"type": ["string", "number"]}},
            **_MODEL_VERSION,
        },
        "required": ["iso3"],
        "additionalProperties": False,
    },
)
def cea_country_inputs(user, *, iso3, scenario_id=None, group_id=None, params=None, model_version=None):
    from django.urls import reverse

    from connect_labs.effectiveness import explore, register, saved, scenario_groups
    from connect_labs.effectiveness.scenario import Scenario

    iso3 = iso3.upper()
    with _at_version(model_version):
        try:
            if group_id is not None:
                group = scenario_groups.get(user, group_id)
                targets = [(r.name, r) for r in scenario_groups.members(user, group)]
            elif scenario_id is not None:
                record = saved.get(user, scenario_id)
                targets = [(record.name, record)]
            else:
                targets = [(None, None)]
            out = []
            for name, record in targets:
                try:
                    given = {k: str(v) for k, v in (params or {}).items()}
                    scenario = Scenario.from_params({**(record.params if record is not None else {}), **given})
                    reg = register.country(scenario, iso3, label=name)
                    if record is not None:
                        reg["scenario_id"] = record.pk
                    out.append(reg)
                except explore.ExploreError as exc:
                    out.append({"iso3": iso3, "scenario": name, "error": exc.message})
        except saved.SavedError as exc:
            raise _saved_error(exc) from None
    query = urlencode(
        {
            **({"group": group_id} if group_id is not None else {}),
            **({"scenario": scenario_id} if scenario_id is not None else {}),
            **(params or {}),
        }
    )
    return {
        "iso3": iso3,
        "registers": out,
        "page_path": f"{reverse('cea:country', args=[iso3])}" + (f"?{query}" if query else ""),
    }


@register(
    name="cea_scenario_delete",
    is_write=True,
    description=(
        "Delete one of the caller's saved scenarios (`scenario_id`), or one of their scenario groups (`group_id`; its "
        "scenarios are kept, ungrouped). Give exactly one. Deleting cannot be undone, so say which you are deleting."
    ),
    input_schema={
        "type": "object",
        "properties": {"scenario_id": {"type": "integer"}, "group_id": {"type": "integer"}},
        "additionalProperties": False,
    },
)
def cea_scenario_delete(user, *, scenario_id=None, group_id=None):
    from connect_labs.effectiveness import saved, scenario_groups

    if (scenario_id is None) == (group_id is None):
        raise MCPToolError("BAD_REQUEST", "Give exactly one of `scenario_id` or `group_id`.")
    try:
        if scenario_id is not None:
            saved.delete(user, scenario_id)
            return {"deleted": "scenario", "id": scenario_id}
        scenario_groups.delete(user, group_id)
        return {"deleted": "group", "id": group_id}
    except saved.SavedError as exc:
        raise _saved_error(exc) from None


@register(
    name="cea_scenario_group_save",
    is_write=True,
    description=(
        "Make a scenario group, or change one of the caller's (`overwrite`). `name` is the group; `question` is what "
        "we are trying to think about; `summary` (the page's Notes) is the living account of what the scenarios "
        "showed, what was decided and what is still open, written to be read cold by whoever continues (replace it "
        "as the work moves). "
        "`scenario_ids` puts the caller's own scenarios in the group in that order (any it already had and you do not "
        "list are taken out). Private unless `shared`. Returns the group with its scenarios."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "name": {"type": "string", "maxLength": 200},
            "question": {"type": "string"},
            "summary": {"type": "string"},
            "shared": {"type": "boolean"},
            "overwrite": {"type": "boolean", "default": False},
            "scenario_ids": {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["name"],
        "additionalProperties": False,
    },
)
def cea_scenario_group_save(
    user, *, name, question=None, summary=None, shared=None, overwrite=False, scenario_ids=None
):
    from connect_labs.effectiveness import saved, scenario_groups

    try:
        group, created = scenario_groups.save(
            user,
            name,
            question=question,
            summary=summary,
            shared=shared,
            overwrite=overwrite,
            scenario_ids=scenario_ids,
        )
    except saved.SavedError as exc:
        raise _saved_error(exc) from None
    return {**scenario_groups.as_dict(group, user), "created": created}


@register(
    name="cea_investigations",
    description=(
        "The CEA investigation tracker: every intervention the CEA team is investigating, in tiers (`above_bar`: "
        "Dimagi's own models, which Labs computes; `pipeline`; `exploratory`; `linked`: another organisation's "
        "published model we use instead of building our own; `not_modelling`: not seeking a model for now). Each "
        "entry has the intervention, a plain description, Dimagi's status, the owner named in the team's notes, the "
        "external model's link and publisher where one was opened and confirmed (`external`, null means a link is "
        "still to add), the publisher's own figure quoted with its page and units (`published`), and the note it "
        "rests on (`source_note`). For a Labs model (`labs_model`), `range` is worked out now from the model's own "
        "formulas: `base` at its current inputs, `low`..`high` across those and the spec's own scenarios. A linked "
        "model's figure is read-only: Labs does not compute it, cannot run it with `cea_model_run`, and its units "
        "(e.g. multiples of cash transfers) may differ from Labs' multiples of GiveWell's benchmark, so quote it with "
        "its unit and label. Optional `tier` filters to one tier. Returns `page_path`, the tracker page (public)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "tier": {
                "type": "string",
                "enum": ["above_bar", "pipeline", "exploratory", "linked", "not_modelling"],
            },
        },
        "additionalProperties": False,
    },
)
def cea_investigations(user, *, tier=None):
    from django.urls import reverse

    from connect_labs.effectiveness import investigations

    out = investigations.tracker()
    if tier:
        out["tiers"] = [t for t in out["tiers"] if t["key"] == tier]
    out["linked_figures"] = investigations.linked_figures()
    out["page_path"] = reverse("cea:investigations")
    return out


@register(
    name="cea_model_versions",
    description=(
        "Live and draft versions of the cost-effectiveness models. Live is what Labs serves; a draft is the models "
        "vendored from another connect-cea-models branch or commit, for review before it replaces live (promotion is "
        "vendoring that ref as live in a pull request, never a call here). With no `draft`, lists the versions (name, "
        "commit, ref). With `draft`, re-runs the caller's own saved scenarios (or a scenario group's, `group`) under "
        "live and under the draft and returns: `spec_changes` (per model, the inputs whose default moved, inputs and "
        "rows added or gone, formulas changed) and, per scenario, its `live` and `draft` headline and `moves` (each "
        "headline result that moves by more than 0.5%, with both values and the change in %). Read `spec_changes` "
        "first: it is why the numbers move."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "draft": {"type": "string", "description": "A draft's name from the listing."},
            "group": {"type": "integer", "description": "Compare this scenario group's scenarios, not all of yours."},
        },
        "additionalProperties": False,
    },
)
def cea_model_versions(user, *, draft=None, group=None):
    from connect_labs.effectiveness import engine, saved, versions
    from connect_labs.effectiveness.views.versions import records_for

    out = {"versions": versions.listing()}
    if not draft:
        return out
    try:
        out["compare"] = versions.compare_scenarios(records_for(user, group), draft)
    except engine.UnknownVersion as exc:
        raise MCPToolError("BAD_REQUEST", exc.message) from None
    except saved.SavedError as exc:
        raise _saved_error(exc) from None
    return out


@register(
    name="cea_scenario_freeze",
    is_write=True,
    description=(
        "Freeze one of the caller's saved scenarios as submitted to a funder, or unfreeze it (`unfreeze: true`). "
        "Freezing keeps what the scenario gives now under the live models (deaths averted with its range, cost, cost "
        "per death, the multiple, people, places, countries), the model version and commit, the `note` (what it was "
        "submitted for: required) and a `link` (the proposal), the baseline method it ran under (`frozen.baseline`) "
        "and every location input each place ran at with its value, source, release and method (`frozen.inputs`, "
        "and `frozen.inputs_table` for reading), so the numbers can be reproduced. A frozen scenario keeps showing "
        "those numbers as submitted, with today's beside them when the models move; its link cannot be replaced "
        "until it is unfrozen. Freezing takes the time a market sizing takes. Say what you are freezing before you "
        "do it."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "note": {"type": "string"},
            "link": {"type": "string", "description": "Where it went: an https:// address."},
            "unfreeze": {"type": "boolean", "default": False},
        },
        "required": ["id"],
        "additionalProperties": False,
    },
)
def cea_scenario_freeze(user, *, id, note="", link="", unfreeze=False):
    from connect_labs.effectiveness import frozen, saved

    try:
        record = frozen.unfreeze(user, id) if unfreeze else frozen.freeze(user, id, note=note, link=link)
    except saved.SavedError as exc:
        raise _saved_error(exc) from None
    return {**saved.as_dict(record, user), "frozen": frozen.view(record, current=True)}
