"""One description of a scenario, in the CEA's own terms: what it runs, where, and then, area by area, how it departs
from the models as published.

A scenario is organised by the CEA's sections (``SECTION_ORDER``): Programmes, Places, then the four questions every
cost-effectiveness answer rests on (``groups``): Baseline (how big the problem is), Counterfactual (what happens
without the programme), Effectiveness (how much the programme changes it) and Cost (what it costs, and what is
delivered), then Other (published and fixed values, and how a figure is read) and the Plan. The Models page lays a
model's inputs out by them, ``Scenario`` holds its inputs by them, and a scenario is described by them here, once, so
the group page, the Workspace, Implementations, the scenarios list and the agent tools all say the same thing in the
same words.

``describe(scenario, payload=None)`` gives:

* ``programmes``: the programme(s) by name;
* ``places``: the countries (or "everywhere with data", or an indicator over a threshold), the grain, and how they were
  chosen (with a sized ``payload``, how many places and countries came back);
* ``areas``: for each area in order, its ``headline`` (the values that matter in that area even when unchanged, e.g.
  Cost "$10.00 per mother and baby pair, all visits") and its ``items``: every setting of the scenario that
  belongs there, each with a plain ``label``, this scenario's ``value``, the ``model_value`` (what an unchanged
  scenario has: the model's own figure, or Labs' default where Labs adds the setting), whether it is ``changed``, its
  ``kind`` and the ``control``: the link key of the control that sets it, so a page can jump to it;
* ``plan``: the plan's limits (target, budget, smallest place, most countries, ceilings): not a CEA area, kept apart;
* ``summary``: one line, and the badge per area that has changes ("Effectiveness ×3").

``SECTION_OF`` places every setting a scenario can carry; most of it is read from where the setting is declared (each
dial's and each listed input's own ``section``), so a new one cannot be left without one. ``test_describe`` fails
when a setting has no section.

Pure: no database.
"""

from __future__ import annotations

import dataclasses
import re
from functools import lru_cache

from connect_labs.effectiveness import choices, engine, explore, groups, ranges, sources, valuation
from connect_labs.effectiveness.place_risk import PLACE_RISK
from connect_labs.effectiveness.scenario import CAPS, DEFAULT_GRAIN, DIALS, KNOBS, Scenario, default_dial

PROGRAMMES = "programmes"
PLACES = "places"
PLAN = "plan"
#: The section of every setting a scenario can carry, by the key a link sets it with (a dial as ``dial.<knob>``). A
#: model's own input (``i.<model>.<input>``) sits in the section the Models page lists it under (``groups.group_of``).
#: The dials and the listed inputs say their own section where they are declared (``scenario.DIALS``,
#: ``choices.CHOICES``); the rest is here.
#:
#: Judged placements:
#: * ``trust`` (how far to believe a place's own figures) is Baseline: the figures it pulls toward the country's or the
#:   model's are the place's burden and risk.
#: * MBW's later children and the breastfeeding gap are Effectiveness: both are inputs the model lists with its effect
#:   (``groups.GROUPS["mbw"]["effectiveness"]``: ``later``, ``gap_on``). Repeat enrolment only feeds Richmond's rule
#: for   later children, so it sits beside it.
#: * The reach and people-counted dials are Cost ("what it costs, and what is delivered"): they bound what is
#:   delivered.
#: * The bar and the stated range are Other: neither changes a figure, they say how a figure is read.
SECTION_OF: dict[str, str] = {
    "models": PROGRAMMES,
    "indicator": PLACES,
    "threshold": PLACES,
    "iso": PLACES,
    "regions": PLACES,
    "grain": PLACES,
    "place_extras": PLACES,
    "trust": "baseline",
    "place_risk": "baseline",
    "cost_basis": "cost",
    "bar": groups.OTHER,
    "target": PLAN,
    "budget": PLAN,
    "min_place": PLAN,
    "max_countries": PLAN,
    "caps": PLAN,
    **{f"dial.{d['key']}": d["section"] for d in DIALS},
    **{k: choices.section_of(k) for k in choices.link_keys()},
}

#: The one input per model that stands for an area in its headline (shown even when unchanged).
HEADLINE_INPUT = {
    "counterfactual": {"chc": "funging", "kc": "funging", "mbw": "funging"},
    "effectiveness": {"chc": "ors_red", "kc": "effect", "mbw": "diarr_red"},
    "cost": {"chc": "cost", "kc": "cost", "mbw": "cost"},
}


#: The sections of a scenario, in order: what runs, where, the CEA's four questions and Other, then the plan. Every
#: page's settings, every description and every tool use them (owner, 2026-12-03 and 04).
SECTION_ORDER = (PROGRAMMES, PLACES, *groups.ORDER, PLAN)
PLAN_HINT = "The limits that make a plan something a team can run"
SECTION_TITLES = {PROGRAMMES: "Programmes", PLACES: "Places", **groups.TITLES, PLAN: "Plan"}
SECTION_HINTS = {
    PROGRAMMES: "Which programmes the scenario runs",
    PLACES: "Where they run, and at what grain",
    **groups.HINTS,
    PLAN: PLAN_HINT,
}


#: The pages that let a person set a scenario, and what each leaves out of it (sections and settings): the rail draws
#: no control for these and the description never names them, so a page shows exactly what it uses. Market size and
#: the Workspace plan where to work; Implementations values deliveries that happened, so it has no places to choose
#: and no plan, counts its people (``dial.counted``, not a place's ``dial.reach``), neither trusts nor prices an
#: estimate (``trust``, ``cost_basis``) and always scales Kangaroo Care's risk to the place a delivery reached.
MARKET = "market"
IMPLEMENTATION = "implementation"
LEAVES_OUT: dict[str, tuple[str, ...]] = {
    MARKET: ("dial.counted",),
    # Implementations value a delivery at its areas' own figures (``baseline.Baselines.for_area``); where its
    # country's coverage inputs come from (``labs_inputs``) is a Market size and country-table setting
    IMPLEMENTATION: (PLACES, PLAN, "trust", "place_risk", "cost_basis", "dial.reach", "inputs_from", "input_rule"),
}


def _setting(item: dict) -> str:
    """The setting a described line is about, as ``SECTION_OF`` names it."""
    if item.get("kind") == "dial":
        return "dial." + item["key"].rsplit(".", 1)[-1]
    return item.get("setting") or item.get("control") or ""


def rail(page: str = MARKET) -> list[dict]:
    """The settings rail (static/effectiveness/rail.js), generated from ``SECTION_OF`` so a control cannot sit in one
    section on the page and be described in another: one per section in ``SECTION_ORDER``, each with its title, hint
    and the settings ``SECTION_OF`` places there (in ``SECTION_OF``'s order); ``inputs`` where the section also lists
    each model's own inputs of that section (``groups.GROUPS``, the Models page's lists).

    ``page`` (``LEAVES_OUT``): the sections and settings that page has no control for are left out; a section left
    with nothing to set is dropped."""
    leave_out = LEAVES_OUT[page]
    out = []
    for key in SECTION_ORDER:
        if key in leave_out:
            continue
        sec = {
            "key": key,
            "title": SECTION_TITLES[key],
            "hint": SECTION_HINTS[key],
            "settings": [k for k, area in SECTION_OF.items() if area == key and k not in leave_out],
            "inputs": key in groups.KEY_GROUPS,
        }
        if sec["settings"] or sec["inputs"]:
            out.append(sec)
    return out


def area_of_override(model: str, key: str) -> str:
    return groups.group_of(model, key)


# ------------------------------------------------------------------------------------------------- formatting


def _num(v: float) -> str:
    return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}".rstrip("0").rstrip(".")


def fmt(v, spec_format: str | None) -> str:
    """A value in its input's spreadsheet format ("0.0%", '"$"#,##0.00', "#,##0.0"): the Models page's own reading."""
    if v is None:
        return "–"
    f = spec_format or ""
    m = re.search(r"\.(0+)", f)
    d = len(m.group(1)) if m else 0
    if "%" in f:
        return f"{v * 100:.{d}f}%"
    s = f"{v:,.{d}f}" if "," in f else f"{v:.{d}f}"
    return ("$" + s) if "$" in f else s


@lru_cache(maxsize=None)
def _inputs(model: str, version: str) -> dict[str, dict]:
    return {i["key"]: i for i in engine.spec(model)["inputs"]}


def _input(model: str, key: str) -> dict:
    return _inputs(model, engine.version()).get(key) or {"key": key, "label": key, "value": None, "format": ""}


@lru_cache(maxsize=None)
def _programme_names() -> dict[str, dict]:
    return explore.models()


def programme(model: str) -> str:
    """A programme's name as a person says it ("Kangaroo Care", not "kc")."""
    return str(_programme_names().get(model, {}).get("label") or model.upper()).removeprefix("Connect ")


def unit(model: str) -> str:
    """What the model prices: "mother and baby pair, all visits"."""
    return str(_programme_names().get(model, {}).get("unit") or "person")


def _with(label: str, model: str, models) -> str:
    """A model's own setting, named for its programme when the scenario runs more than one."""
    return f"{label} ({programme(model)})" if len(models) > 1 else label


#: What a value says when it names the model, which "(model: …)" already says: "The model's own (1.5)" is "1.5",
#: "100% of the model's" is "100%", "As each model has it (CHC 0.93, …)" is "CHC 0.93, …".
_MODEL_WORDS = re.compile(
    r"^(?:the model's own|the model's|model default|model|as each model has it)\b\s*", re.IGNORECASE
)
_OF_THE_MODEL = re.compile(r"\s+of the model's$", re.IGNORECASE)


def model_text(value):
    """A model value as it reads after "model: ", without saying "model" twice ("Model default (2.0)" → "2.0")."""
    if not isinstance(value, str):
        return value
    out = _OF_THE_MODEL.sub("", _MODEL_WORDS.sub("", value.strip())).strip()
    if out.startswith("(") and out.endswith(")") and out.count("(") == 1:
        out = out[1:-1].strip()
    return out or "its own"


def _item(area, kind, key, label, value, model_value, control, changed=None, model=None) -> dict:
    return {
        "key": key,
        "area": area,
        "kind": kind,
        "label": label,
        "value": value,
        "model_value": model_text(model_value),
        "changed": (value != model_value) if changed is None else bool(changed),
        "control": control,
        **({"model": model} if model else {}),
    }


# ---------------------------------------------------------------------------------------------------- places


def _country_name(iso3: str) -> str:
    from connect_labs.effectiveness import people  # the place layer: the curated common names the tables use

    return people.name_for(iso3) or iso3


def _indicator_label(key: str) -> str:
    from connect_labs.effectiveness import people

    return next((c["label"] for c in people.indicator_choices() if c["key"] == key), key)


def places(sc: Scenario, payload: dict | None = None) -> dict:
    names = [_country_name(c) for c in sc.places.iso]
    # regions chosen within a country are named as every page names a place set (``place_set``)
    named = ", ".join(names)
    if sc.places.regions:
        from connect_labs.effectiveness import place_set

        named = place_set.places_summary(sc)["text"]
    sel = (payload or {}).get("selection") or {}
    count = sel.get("countries") if sel else (len(sc.places.countries) or None)
    grain = "territories (states and provinces)" if sc.places.grain != DEFAULT_GRAIN else "whole countries"
    if not sc.places.everywhere:
        how = (
            f"where {_indicator_label(sc.places.indicator)} is at least {_num(sc.places.threshold)}"
            if sc.places.threshold is not None
            else (f"by {_indicator_label(sc.places.indicator)}")
        )
        how = ("in the countries named, " if named else "") + how
    elif named:
        how = "the countries named"
    else:
        how = "every country with data"
    if count:
        where = f"{count} countr{'y' if count == 1 else 'ies'}"
    else:
        where = "Every country with data" if sc.places.everywhere else "Places by indicator"
    n_places = sel.get("places") if sc.places.grain != DEFAULT_GRAIN else None
    text = where + " · " + (f"{n_places} territories" if n_places else grain)
    return {
        "countries": names,
        "count": count,
        "places": n_places,
        "grain": sc.places.grain,
        "grain_text": grain,
        "how": how,
        "text": text,
        "full": text + " · chosen " + how + (": " + named if named else ""),
    }


# ----------------------------------------------------------------------------------------------- the areas


def _effective(sc: Scenario, model: str, key: str) -> tuple[float | None, str]:
    """An input's value in this scenario and who set it: "this scenario" (typed in), "chosen" (a listed input's value
    set it, ``choices``), or "model"."""
    own = sc.inputs.get(model, {})
    if key in own:
        return own[key], "this scenario"
    by_choice = choices.model_overrides(sc.values(), model)
    if key in by_choice and by_choice[key] != _input(model, key)["value"]:
        return by_choice[key], "chosen"
    return _input(model, key)["value"], "model"


def _choice_items(sc: Scenario, area: str) -> list[dict]:
    out = []
    if area == SECTION_OF[choices.PLACE_RISK_KEY] and any(m in sc.models for m in choices.PLACE_RISK.models):
        # Kangaroo Care's risk by place: the Baseline section's switch, said in the words its listed values use
        risk, current = choices.PLACE_RISK, "on" if sc.baseline.place_risk else "off"
        out.append(
            _item(
                area,
                "setting",
                choices.PLACE_RISK_KEY,
                risk.label,
                risk.option(current).label,
                risk.default_option.label,
                choices.PLACE_RISK_KEY,
                changed=current != risk.default,
            )
        )
    for s in choices.CHOICES:
        if s.section != area or not any(m in sc.models for m in s.models):
            continue
        current = choices.choice(sc.values(), s.key)
        out.append(
            _item(
                area,
                "choice",
                s.key,
                s.label,
                s.option(current).label,
                s.default_option.label,
                s.key,
                changed=current != s.default,
            )
        )
        if s.key == "later" and (current == "richmond" or choices.REPEAT_KEY in sc.values()):
            rep = choices.repeat_enrol(sc.values())
            out.append(
                _item(
                    area,
                    "choice",
                    choices.REPEAT_KEY,
                    "Mothers enrolled again for a later baby",
                    f"{rep:.0%}",
                    f"{choices.DEFAULT_REPEAT:.0%}",
                    choices.REPEAT_KEY,
                )
            )
    return out


def _dial_items(sc: Scenario, area: str) -> list[dict]:
    out = []
    for d in DIALS:
        if SECTION_OF["dial." + d["key"]] != area:
            continue
        for m in sc.models:
            v, start = sc.dial(m, d["key"]), default_dial(m, d["key"])
            if d["key"] == "extra":
                show = (
                    lambda x: ("+" if x > 0 else "−" if x < 0 else "") + f"${_num(abs(x))} a person a year"
                )  # noqa: E731
            elif d["key"] == "effect":
                show = lambda x: f"{_num(x)}% of the model's"  # noqa: E731
            elif d["key"] == "counted":
                show = lambda x: f"{_num(x)}% of the people a delivery counted"  # noqa: E731
            else:
                show = lambda x: f"{_num(x)}% of a place's cases"  # noqa: E731
            out.append(
                _item(
                    area,
                    "dial",
                    f"dial.{m}.{d['key']}",
                    _with(d["label"], m, sc.models),
                    show(v),
                    show(start),
                    f"{m}_{d['key']}",
                    changed=v != start,
                    model=m,
                )
            )
    return out


def _override_items(sc: Scenario, area: str) -> list[dict]:
    out = []
    for m in sc.models:
        for k, v in sc.inputs.get(m, {}).items():
            if area_of_override(m, k) != area:
                continue
            i = _input(m, k)
            chosen_v = choices.model_overrides(sc.values(), m).get(k, i["value"])
            out.append(
                _item(
                    area,
                    "override",
                    f"i.{m}.{k}",
                    _with(i["label"], m, sc.models),
                    fmt(v, i.get("format")),
                    fmt(chosen_v, i.get("format")),
                    f"i.{m}.{k}",
                    changed=True,
                    model=m,
                )
            )
    return out


def _baseline(sc: Scenario) -> tuple[list[dict], list[dict]]:
    b = choices.baseline(sc.values())
    items, head = [], []
    # Shown beside a changed baseline: the models' own (the UN estimate), not the page's default method. The page's
    # default (per place, the most recent) and the models' own are both unchanged.
    own = sources.model_label()
    moved = not (sources.is_default(b) or sources.moves_nothing(b))
    items.append(
        _item(
            "baseline",
            "source",
            sources.METHOD_KEY,
            "Mortality estimates",
            sources.label(b),
            own,
            sources.METHOD_KEY,
            changed=moved,
        )
    )
    head.append({"label": "Mortality", "value": sources.label(b), "changed": moved})
    year = sources.year_of(b)
    if year:
        items.append(
            _item(
                "baseline",
                "source",
                sources.YEAR_KEY,
                "Counts projected to",
                str(year),
                "as published",
                sources.YEAR_KEY,
            )
        )
    items += _choice_items(sc, "baseline")
    for m in sc.models:
        r = PLACE_RISK.get(m)
        if r:
            risk, _ = _effective(sc, m, r.input)
            i = _input(m, r.input)
            how = f"scaled to each place's {r.label}" if sc.baseline.place_risk else "the same everywhere"
            head.append(
                {"label": _with("Baseline risk", m, sc.models), "value": f"{fmt(risk, i.get('format'))}, {how}"}
            )
    items.append(
        _item(
            "baseline",
            "setting",
            "trust",
            "Trust in each place's own figures",
            f"{_num(sc.baseline.trust)}%",
            "100%",
            "trust",
        )
    )
    items += _override_items(sc, "baseline")
    return items, head


def _input_headline(sc: Scenario, area: str) -> list[dict]:
    head = []
    for m in sc.models:
        key = HEADLINE_INPUT[area].get(m)
        if not key:
            continue
        i = _input(m, key)
        v, who = _effective(sc, m, key)
        text = fmt(v, i.get("format"))
        if area == "cost":
            text += f" per {unit(m)}"
        label = _with("Cost" if area == "cost" else i["label"], m, sc.models)
        # an unchanged value is plain; a changed one says who changed it
        head.append(
            {"label": label, "value": text if who == "model" else f"{text} ({who})", "changed": who != "model"}
        )
    return head


def _area(sc: Scenario, area: str) -> tuple[list[dict], list[dict]]:
    if area == "baseline":
        return _baseline(sc)
    items: list[dict] = []
    head: list[dict] = []
    if area in HEADLINE_INPUT:
        head = _input_headline(sc, area)
    items += _dial_items(sc, area)
    items += _choice_items(sc, area)
    if area == "effectiveness":
        f = choices.effect_factor(sc.values())
        if f != 1.0:
            head.append({"label": "Delivery confidence", "value": f"× {f:g} on every effect", "changed": True})
        for m in sc.models:
            if sc.dial(m, "effect") != default_dial(m, "effect"):
                head.append(
                    {
                        "label": _with("Effect dial", m, sc.models),
                        "value": f"{_num(sc.dial(m, 'effect'))}%",
                        "changed": True,
                    }
                )
    if area == "cost":
        items.append(
            _item(
                "cost",
                "setting",
                "cost_basis",
                "Price per person",
                "from delivered programmes where there are some" if sc.cost.basis != "model" else "the model's",
                "the model's",
                "cost_basis",
            )
        )
        for m in sc.models:
            head.append(
                {
                    "setting": "dial.reach",
                    "label": _with("Most you can reach", m, sc.models),
                    "value": f"{_num(sc.dial(m, 'reach'))}% of a " "place's cases",
                    "changed": sc.dial(m, "reach") != default_dial(m, "reach"),
                }
            )
    if area == groups.OTHER:
        bar = valuation.bar()
        items.append(
            _item(
                groups.OTHER,
                "setting",
                "bar",
                "Bar a programme must clear",
                f"{_num(sc.resolved_bar(bar))}x GiveWell's benchmark",
                f"{_num(bar)}x GiveWell's benchmark",
                "bar",
            )
        )
        pct = choices.range_pct(sc.values())
        items.append(
            _item(
                groups.OTHER,
                "setting",
                choices.RANGE_KEY,
                "Stated range",
                f"±{pct:g}%",
                f"±{ranges.DEFAULT_PCT:g}%",
                choices.RANGE_KEY,
            )
        )
    items += _override_items(sc, area)
    return items, head


def _plan(sc: Scenario) -> list[dict]:
    items = [
        _item(
            PLAN,
            "limit",
            "target",
            "Target",
            f"{_num(sc.plan.target)} people" if sc.plan.target else "everyone reachable",
            "everyone reachable",
            "target",
        ),
        _item(
            PLAN,
            "limit",
            "budget",
            "Budget",
            f"${_num(sc.plan.budget)} a year" if sc.plan.budget else "none",
            "none",
            "budget",
        ),
        _item(
            PLAN,
            "limit",
            "min_place",
            "Smallest place worth working in",
            f"{_num(sc.plan.min_place)} people" if sc.plan.min_place else "none",
            "none",
            "min_place",
        ),
        _item(
            PLAN,
            "limit",
            "max_countries",
            "Most countries",
            str(sc.plan.max_countries) if sc.plan.max_countries else "none",
            "none",
            "max_countries",
        ),
    ]
    for c in CAPS:
        v = sc.plan.caps.get(c.key)
        u = c.unit if c.unit.startswith("%") else " " + c.unit
        items.append(_item(PLAN, "limit", c.key, c.label, f"{_num(v)}{u}" if v is not None else "none", "none", c.key))
    return items


# ---------------------------------------------------------------------------------------------------- the whole


def describe(sc: Scenario, payload: dict | None = None, page: str = MARKET) -> dict:
    """The scenario in the CEA's own terms (see the module's docstring). ``payload`` (``sizing.market_of``'s answer)
    adds how many places and countries came back; nothing else in it is read. ``page`` leaves out what that page has
    no control for (``LEAVES_OUT``), as its rail does."""
    leave_out = set(LEAVES_OUT[page])
    areas = []
    for key in groups.ORDER:
        items, head = _area(sc, key)
        items = [i for i in items if _setting(i) not in leave_out]
        head = [h for h in head if h.get("setting") not in leave_out]
        for h in head:
            h.setdefault("changed", False)
        changes = [i for i in items if i["changed"]]
        areas.append(
            {
                "key": key,
                "title": groups.TITLES[key],
                "hint": groups.HINTS[key],
                "headline": head,
                "items": items,
                "changes": changes,
                "changed": len(changes),
                # What to read for the area, once: its headline values that did not change, then each change (a
                # changed headline value is said by the change itself).
                "reads": [{**h, "model_value": None} for h in head if not h["changed"]] + changes,
            }
        )
    plan = [] if PLAN in leave_out else _plan(sc)
    plan_set = [i for i in plan if i["changed"]]
    pl = places(sc, payload)
    progs = [{"key": m, "name": programme(m)} for m in sc.models]
    badges = [{"area": a["key"], "title": a["title"], "count": a["changed"]} for a in areas if a["changed"]]
    if plan_set:
        badges.append({"area": PLAN, "title": "Plan", "count": len(plan_set)})
    return {
        "programmes": progs,
        "programmes_text": " + ".join(p["name"] for p in progs),
        "places": pl,
        "areas": areas,
        "plan": {
            "title": "Plan",
            "hint": PLAN_HINT,
            "items": plan,
            "changes": plan_set,
        },
        "summary": {
            # a page with no places to choose (Implementations) values each delivery where it happened
            "text": " · ".join(
                [
                    " + ".join(p["name"] for p in progs),
                    "where each was delivered" if PLACES in leave_out else pl["text"],
                ]
            ),
            "badges": badges,
            "changed": sum(a["changed"] for a in areas),
        },
    }


def changes(desc: dict) -> list[dict]:
    """Every departure from the models as published, area by area, then the plan's limits."""
    return [i for a in desc["areas"] for i in a["changes"]] + list(desc["plan"]["changes"])


def change_text(i: dict, with_model: bool = True) -> str:
    """One change in words: "Effect: 80% of the model's (model: 100%)"."""
    return f"{i['label']}: {i['value']}" + (f" (model: {i['model_value']})" if with_model and i["model_value"] else "")


def lines(desc: dict) -> dict[str, str]:
    """Every setting with what it is set to, the unchanged ones included, keyed "<Area> · <label>" in reading order:
    what two scenarios are compared on, so a setting both share is never a difference."""
    out = {"Programmes": desc["programmes_text"], "Places": desc["places"]["text"].split(" · ", 1)[-1]}
    if desc["places"]["countries"]:
        out["Countries"] = ", ".join(desc["places"]["countries"])
    elif desc["places"]["how"] != "every country with data":
        out["Countries"] = desc["places"]["how"]
    for a in desc["areas"]:
        for i in a["items"]:
            out[f"{a['title']} · {i['label']}"] = i["value"]
    for i in desc["plan"]["items"]:
        out[f"Plan · {i['label']}"] = i["value"]
    return out


def placed_fields() -> set[str]:
    """Every ``Scenario`` field: the programmes, a section each, and the per-programme dials and inputs (for the test
    that the scenario is organised by the sections)."""
    return {f.name for f in dataclasses.fields(Scenario)}


def placed_settings() -> set[str]:
    """Every key a scenario can be set by besides the per-programme model inputs: the dials and every listed input,
    baseline method and range key."""
    return {f"dial.{k}" for k in KNOBS} | set(choices.link_keys())
