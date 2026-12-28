"""Inputs a scenario sets by choosing one of a listed set of values, each in its CEA section.

A scenario's inputs are organised by the CEA's sections (``describe.SECTIONS``: Programmes, Places, Baseline,
Counterfactual, Effectiveness, Cost, Other, Plan). Most are numbers (a dial, a model input typed in). The ones here
are chosen from a list instead, because each value stands for a position someone took in the CEA notes: a ``Choice``
is a key, its section, a plain label, its listed values (each sets some of the models' own inputs, or is a factor on
the effect), its default, who raised it and who decided it. "Home-based trials, 12.6%" is one value of the
Effectiveness input "MBW effect size", no different in kind from typing 12.6% into the model's ``diarr_red``.

**Every default is the model's own value, at whichever version is vendored**, so a scenario that changes none gives
the published result. A default value sets nothing; where its label shows a value (``own``), the value is read from the
spec being shown, never typed, because connect-cea-models changes the models over time (MBW 1.1 took 12.6% and 1.5 as
its own, where 1.0 had 16% and 2.0). The other values are fixed alternatives, each with its value in its label; one the
model has since adopted changes nothing, and ``describe`` says so (``same_as_model``).

In the link each is its own key (``confidence=0.8``, ``mbw_trials=home``; an older link's ``st.<key>`` is still read),
beside the Baseline section's baseline method (``baseline_method=``, ``sources=``, ``baseline_year=``: which published
figures a place's mortality inputs rest on, ``sources``; an old link's ``source=`` is read as one) and the Other
section's stated range (``range=``, the ±X% shown around a result; it changes no figure, ``ranges``).
``Scenario.values()`` gathers them from the scenario's sections, only where they differ from the default, and every
function here reads that mapping.

How a value acts:

* one that sets model inputs (MBW's evidence set, later children, the breastfeeding gap, funging) sets them beneath
  anything the person types in (``i.<model>.<input>`` still wins);
* later children by Richmond's rule is per place: it needs the place's fertility (``tfr``, Labs' indicator) and falls
  back to the model's own value, saying so, where Labs holds none;
* Dimagi delivery confidence is a factor on every model's effect (``effect_factor``), separate from GiveWell's
  external validity ``ev`` in each model;
* Kangaroo Care's risk by place is the Baseline section's ``place_risk`` switch; ``PLACE_RISK`` only words it as a
  listed input so the pages show it the same way.

Pure: no Django.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from connect_labs.effectiveness import engine, groups, labs_inputs, ranges, sources

#: An older link spelled each input here ``st.<key>``; it is read, never written.
LEGACY_PREFIX = "st."
#: An old link's data-source key, read as a baseline method (``sources.LEGACY``); never written.
SOURCE_KEY = sources.LEGACY_KEY
BASELINE_KEYS = (sources.METHOD_KEY, sources.SOURCES_KEY, sources.YEAR_KEY, labs_inputs.KEY, labs_inputs.RULE_KEY)
RANGE_KEY = "range"
REPEAT_KEY = "repeat_enrol"
DEFAULT_REPEAT = 0.5

#: Richmond's rule for later children (30 Nov 2026), as implemented (see ``later_richmond``).
LATER_WEIGHT = 0.75  # a later baby counts at 75%
LATER_CAP = 2.0


@dataclass(frozen=True)
class Option:
    key: str
    #: The label, with ``{own}`` where the model's own value goes (``own``).
    text: str
    #: The models' own inputs this option sets: ``{model: {input: value}}``.
    sets: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    #: A factor on every model's effect, applied after the model.
    factor: float = 1.0
    #: A rule worked out per place (``PER_PLACE``), instead of one value everywhere.
    per_place: str | None = None
    note: str = ""
    #: The model's own value, as the label says it, read from the spec at the version being shown. Set on the default
    #: value of a listed input about a model's inputs: that value sets nothing, so it is whatever the vendored model
    #: uses.
    own: Callable[[], str] | None = None

    @property
    def label(self) -> str:
        return self.text.format(own=self.own()) if self.own else self.text

    def same_as_model(self) -> bool:
        """Whether this option sets only values the vendored model already uses (so choosing it changes nothing)."""
        return bool(self.sets) and all(
            engine.defaults(m).get(k) == v for m, values in self.sets.items() for k, v in values.items()
        )


def _own(model: str, key: str, fmt: Callable[[float], str]) -> Callable[[], str]:
    """The model's own value of one input, formatted for a label, at the version being read."""
    return lambda: fmt(engine.defaults(model)[key])


def _funging_as_models() -> str:
    by = {m: engine.defaults(m).get("funging") for m in ("chc", "mbw", "kc")}
    return ", ".join(f"{m.upper()} {v:g}" for m, v in by.items() if v is not None)


@dataclass(frozen=True)
class Choice:
    """An input chosen from listed values (see the module's docstring)."""

    key: str
    label: str
    what: str
    options: tuple[Option, ...]
    default: str
    models: tuple[str, ...]
    raised: str
    decided: str
    #: The CEA section it belongs to (``describe.SECTIONS``).
    section: str = "effectiveness"

    def option(self, key: str | None) -> Option:
        return next((o for o in self.options if o.key == key), self.default_option)

    @property
    def default_option(self) -> Option:
        return next(o for o in self.options if o.key == self.default)


CHOICES: tuple[Choice, ...] = (
    Choice(
        "confidence",
        "Dimagi delivery confidence",
        "A factor on every model's effect for how sure we are of our own programme quality. Separate from GiveWell's "
        "external validity (ev), which each model keeps.",
        (
            Option("off", "Off (1.0)", note="The models as published."),
            Option("0.8", "0.8", factor=0.8, note="Shayoni's 80%, temporary while confidence in delivery is lower."),
        ),
        "off",
        ("chc", "kc", "mbw"),
        "Shayoni, 30 Nov 2026 (MBW deep dive: multiply by 0.8, a Dimagi validity)",
        'Neal, 30 Nov 2026: "might need both. The Dimagi validity is temporary". Not yet the default: off until '
        "Jon decides (review decision 3).",
    ),
    Choice(
        # not "mbw_effect": that is MBW's effect dial (``<model>_<dial>``); an older link's st.mbw_effect is this
        "mbw_trials",
        "MBW effect size: which trials",
        "How much less diarrhoea babies get when their mothers receive breastfeeding support (MBW's diarr_red).",
        (
            Option(
                "model",
                "The model's own ({own})",
                note="Whatever the vendored MBW model uses (MBW 1.0: 16%, all 6 trials; MBW 1.1: 12.6%, home-based).",
                own=_own("mbw", "diarr_red", lambda v: f"{v:.1%}"),
            ),
            Option("all6", "All 6 trials, 16%", {"mbw": {"diarr_red": 0.16}}, note="GiveWell's MBW model (Nov 2024)."),
            Option(
                "home",
                "Home-based trials, 12.6%",
                {"mbw": {"diarr_red": 0.126}},
                note="The home-based trials in GiveWell's pooled set (Richmond).",
            ),
        ),
        "model",
        ("mbw",),
        "Richmond, 30 Nov 2026: use 12.6% from the home-based trials directly",
        "Neal, 30 Nov 2026: switch to 12.6% if we think it is more accurate, not to meet the confidence need. Open.",
    ),
    Choice(
        "later",
        "MBW later children",
        "Children who benefit per mother and baby pair, counting her later children (MBW's later).",
        (
            Option(
                "model",
                "The model's own ({own})",
                note="Whatever the vendored MBW model uses (MBW 1.0: 2.0, GiveWell's guess; MBW 1.1: 1.5).",
                own=_own("mbw", "later", lambda v: f"{v:.1f}"),
            ),
            Option("2", "2 (GiveWell's guess)", {"mbw": {"later": 2.0}}, note="GiveWell's MBW model (Nov 2024)."),
            Option("1.5", "1.5 everywhere", {"mbw": {"later": 1.5}}, note="Neal leans to 1.5 for all scenarios."),
            Option("1", "1 (this baby only)", {"mbw": {"later": 1.0}}, note="Neal's scenario 2 for Nigeria."),
            Option(
                "richmond",
                "Per country (Richmond's rule)",
                per_place="later_richmond",
                note="1 + (births per woman / 2 - 1) x 0.75 x (1 - repeat enrolment), at most 2: the MBW model's own "
                "formula, calculated with each place's fertility.",
            ),
        ),
        "model",
        ("mbw",),
        "Shayoni (1.5 or 1, from the Pakistan study) and Richmond (per country), 30 Nov 2026",
        "Shayoni and Neal, 30 Nov 2026: use Richmond's rule. Whether non-base scenarios use 1.5: open.",
    ),
    Choice(
        "gap",
        "MBW breastfeeding gap",
        "Whether MBW's benefit shrinks where most babies are already exclusively breastfed (MBW's gap_on).",
        (
            Option(
                "model",
                "The model's own ({own})",
                own=_own("mbw", "gap_on", lambda v: "scaled by the gap" if v else "full benefit everywhere"),
            ),
            Option("off", "Full benefit everywhere (0)", {"mbw": {"gap_on": 0}}, note="As GiveWell."),
            Option("on", "Scale by the gap (1)", {"mbw": {"gap_on": 1}}),
        ),
        "model",
        ("mbw",),
        "Jon/Beth/Neal tab (Nov 2026): MBW gives full benefit even where most babies are already breastfed",
        "Not decided.",
    ),
    Choice(
        "funging",
        "Funging",
        "GiveWell's adjustment for money that would have come from elsewhere (each model's funging).",
        (
            Option("as_model", "As each model has it ({own})", own=_funging_as_models),
            Option("all_1", "Harmonised at 1.0", {m: {"funging": 1.0} for m in ("chc", "kc", "mbw")}),
            Option("all_093", "Harmonised at 0.93", {m: {"funging": 0.93} for m in ("chc", "kc", "mbw")}),
        ),
        "as_model",
        ("chc", "kc", "mbw"),
        "Jon/Beth/Neal tab (Nov 2026): CHC uses 0.93, MBW and KC 1.00",
        "Not decided.",
        section="counterfactual",
    ),
    Choice(
        # Labs' newest survey figures for the country coverage inputs, or the spec's copy (``labs_inputs``). The one
        # listed input whose default is not the model's own figures (it sets no model input everywhere; it moves a
        # country's coverage inputs per place, ``sizing_hooks.prepare_values``): the owner's decision of 18 Dec 2026.
        labs_inputs.KEY,
        "Inputs",
        "Where a country's coverage inputs come from (CHC ORS, vitamin A and deworming coverage; MBW exclusive "
        "breastfeeding): Labs' newest national survey figure for each, or the figures the published model was run "
        "at. Mortality follows the data source above either way.",
        (
            Option(
                labs_inputs.LABS,
                "Labs' newest data",
                note="The newest DHS national survey Labs holds for each country (the spec's figure where Labs has "
                "none, or where the spec's survey is newer), with its survey and year.",
            ),
            Option(
                labs_inputs.MODEL,
                "The published model's figures",
                note="The country figures connect-cea-models vendored: what reproduces the published, "
                "GiveWell-comparable results.",
            ),
        ),
        labs_inputs.DEFAULT,
        ("chc", "mbw"),
        "Jon, 18 Dec 2026: apply the models to the best and newest data Labs holds",
        'Jon, 18 Dec 2026: "The CEA system in labs should be applying the models to the best data inputs and dials '
        'we are [using]". The published figures stay one choice away.',
        section="baseline",
    ),
    Choice(
        # How a survey input is chosen when Labs holds several national surveys for it (``labs_inputs.choose``).
        labs_inputs.RULE_KEY,
        "Survey rule",
        "How a country's survey inputs (CHC ORS, vitamin A and deworming coverage; MBW exclusive breastfeeding) are "
        "chosen when Labs holds several national surveys for one: the newest, the most confident recent one, or a "
        "blend of the recent ones. Applies under Labs' data only; mortality follows the baseline method.",
        (
            Option(
                labs_inputs.NEWEST,
                labs_inputs.RULE_LABELS[labs_inputs.NEWEST],
                note="The newest DHS or MICS for each country (the DHS Program's own at a tie): a programme starts "
                "from today's coverage, and a newer survey is the best evidence of it.",
            ),
            Option(
                labs_inputs.CONFIDENT,
                labs_inputs.RULE_LABELS[labs_inputs.CONFIDENT],
                note=f"Of the surveys within {labs_inputs.CONFIDENT_WITHIN} years of the newest, the one with the "
                "smallest standard error (its published interval, else its sample size).",
            ),
            Option(
                labs_inputs.BLEND,
                labs_inputs.RULE_LABELS[labs_inputs.BLEND],
                note=f"The surveys within {labs_inputs.BLEND_WITHIN} years of the newest, weighted by the inverse "
                "of their variance (equally when one does not say how sure it is), each survey counted once.",
            ),
        ),
        labs_inputs.DEFAULT_RULE,
        ("chc", "mbw"),
        "Jon, 18 Dec 2026: \"there will not be one rule of 'newest' but a variety of rules that includes the "
        'latest data we have access to, confidence, blending"',
        "Default newest (Labs' rule since 18 Dec 2026, which keeps today's figures); confident and blend one choice "
        "away. The default is Jon's to change.",
        section="baseline",
    ),
)
BY_KEY = {s.key: s for s in CHOICES}

#: Kangaroo Care's risk by place is the Baseline section's ``place_risk`` switch (``Scenario.baseline.place_risk``),
#: one input with one link key. This only words it as a listed input, so a page and a scenario's summary show it the
#: same way as the others (``describe``, ``phrases``).
PLACE_RISK_KEY = "place_risk"
PLACE_RISK = Choice(
    "kc_place_risk",
    "Kangaroo Care risk by place",
    "KC's baseline risk by place: the published model's own figure where it sets the country (Uganda 9.6%), "
    "otherwise 4 times the place's newborn mortality; or the model's one 13% figure everywhere. The scenario's "
    "place_risk switch.",
    (
        Option("on", "The model's own figure, otherwise 4 x newborn mortality"),
        Option("off", "The model's 13% everywhere"),
    ),
    "on",
    ("kc",),
    "The model's own country scenario (Uganda); 4 x newborn mortality elsewhere",
    "Owner, 9 Dec 2026: the model's own figure where it sets the country, otherwise 4 x newborn mortality. "
    "15 Dec 2026: Nigeria and Liberia follow the 4 x rule, as KC 1.1 no longer sets them.",
    section="baseline",
)


# ---------------------------------------------------------------------------------------------------- the link


def _number(v, lo: float, hi: float) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if lo <= x <= hi else None


#: Keys an older link spelled differently behind ``st.``: MBW's effect size was ``st.mbw_effect``, which without the
#: prefix would be MBW's effect dial (``<model>_<dial>``), so it is ``mbw_trials`` now.
LEGACY_KEYS = {"mbw_trials": "mbw_effect"}


def _given(params: Mapping[str, str], key: str):
    """A key's value in a link, in today's spelling or an older link's ``st.<key>``."""
    v = params.get(key)
    return params.get(LEGACY_PREFIX + LEGACY_KEYS.get(key, key)) if v in (None, "") else v


def from_params(params: Mapping[str, str]) -> dict[str, str]:
    """The listed inputs, the baseline method and the range a link sets, keyed as the link spells them, only where
    they differ from the default. Anything unrecognised is dropped, as the rest of a scenario's link degrades to the
    default."""
    out: dict[str, str] = {}
    for s in CHOICES:
        v = str(_given(params, s.key) or "").strip()
        if v and v != s.default and any(o.key == v for o in s.options):
            out[s.key] = v
    rep = _number(_given(params, REPEAT_KEY), 0.0, 1.0)
    if rep is not None and rep != DEFAULT_REPEAT:
        out[REPEAT_KEY] = _fmt(rep)
    out.update(sources.from_params(params))
    pct = _number(params.get(RANGE_KEY), 0.0, ranges.MAX_PCT)
    if pct is not None and pct != ranges.DEFAULT_PCT:
        out[RANGE_KEY] = _fmt(pct)
    return out


def to_params(values: Mapping[str, str]) -> dict[str, str]:
    """The link keys for these values (``from_params``' output): each is its own key."""
    keys = set(link_keys())
    return {k: v for k, v in values.items() if k in keys}


def link_keys() -> list[str]:
    """Every link key this module reads, for a page, a tool or an agent to name."""
    keys = []
    for s in CHOICES:
        keys.append(s.key)
        if s.key == "later":
            keys.append(REPEAT_KEY)  # Richmond's rule's repeat-enrolment share, beside later children
    return list(dict.fromkeys([*keys, *BASELINE_KEYS, RANGE_KEY]))


def section_of(key: str) -> str:
    """The CEA section a link key here belongs to."""
    if key in BY_KEY:
        return BY_KEY[key].section
    if key == REPEAT_KEY:
        return BY_KEY["later"].section  # Richmond's rule's repeat-enrolment share, beside later children
    if key in BASELINE_KEYS:
        return "baseline"
    if key == RANGE_KEY:
        return "other"
    raise KeyError(key)


def _fmt(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def choice(values: Mapping[str, str], key: str) -> str:
    return values.get(key, BY_KEY[key].default)


def repeat_enrol(values: Mapping[str, str]) -> float:
    return float(values.get(REPEAT_KEY, DEFAULT_REPEAT))


def baseline(values: Mapping[str, str]) -> dict[str, str]:
    """The Baseline section's baseline method in a scenario's values (none at the default)."""
    return {k: values[k] for k in BASELINE_KEYS if k in values}


def range_pct(values: Mapping[str, str]) -> float:
    return float(values.get(RANGE_KEY, ranges.DEFAULT_PCT))


# ---------------------------------------------------------------------------------------------------- applying


def later_richmond(births_per_woman: float, repeat: float = DEFAULT_REPEAT) -> float:
    """Children who benefit per pair by Richmond's rule, worked out per place with the MBW model's own formula
    (MBW 1.1, the "later" input's own note):

        later = 1 + (births per woman / 2 - 1) x 0.75 x (1 - repeat enrolment), at least 1, at most 2

    The enrolled baby counts in full (the 1); the births after her are births per woman / 2 less the enrolled one;
    each counts at 75%, and the share of mothers Connect would enrol again for a later pregnancy is taken out (those
    babies count at their own enrolment), 50% until there is data. MBW 1.1 works this out once, with Nigeria's UN WPP
    fertility, and uses the result (1.5) everywhere; this listed value works it out with each place's own fertility.
    (Until Dec 2026 Labs used 1 + 0.75 x (births per woman - 1) x 0.5 x (1 - repeat), which gave Nigeria 1.68, above
    the model's own; the model's formula is the one that counts.)"""
    raw = 1 + max(0.0, births_per_woman / 2 - 1) * LATER_WEIGHT * (1 - repeat)
    return min(LATER_CAP, raw)


def effect_factor(values: Mapping[str, str]) -> float:
    """The factor applied after every model (Dimagi delivery confidence)."""
    f = 1.0
    for s in CHOICES:
        f *= s.option(choice(values, s.key)).factor
    return f


def model_overrides(values: Mapping[str, str], model: str) -> dict[str, float]:
    """The model's own inputs the listed values set everywhere (not per place). Defaults set the models' own values, so
    nothing moves."""
    out: dict[str, float] = {}
    for s in CHOICES:
        if model not in s.models or s.key not in values:
            continue
        out.update(s.option(values[s.key]).sets.get(model, {}))
    return out


def place_adjuster(
    values: Mapping[str, str],
    model: str,
    overrides: Mapping[str, float] | None = None,
) -> Callable[..., tuple[dict, list]] | None:
    """What ``market.size`` calls for each place to put the per-place listed values and the baseline method on its
    inputs: ``adjust(place, inputs, ran) -> (inputs, notes)``. None when nothing here is per place for this model. KC's
    baseline method acts on its risk by place, not its inputs (``risk_source``). ``overrides`` (the person's own
    inputs) are what the conservative method's per-place lowest result is judged at. ``ran``: the
    Labs figures the inputs handed over already run on (``sources.ran_on``); without it, the published model's."""
    later = model == "mbw" and choice(values, "later") == "richmond"
    by_source = model != "kc" and not sources.moves_nothing(baseline(values)) and bool(sources.inputs_for(model))
    if not (later or by_source):
        return None
    rep = repeat_enrol(values)
    base = baseline(values)

    def adjust(place: dict, inputs: dict, ran: Mapping | None = None) -> tuple[dict, list]:
        notes = []
        out = dict(inputs)
        if by_source:
            full = {**engine.defaults(model), **out}

            def result_of(values, _full=full):
                from connect_labs.effectiveness import result

                own = sources._own(model, place["iso3"], ran)
                moved = {k: _full[k] * v / own[k] if own.get(k) else v for k, v in values.items()}
                return result.OUTPUTS[model](engine.run(model, {**_full, **moved, **(overrides or {})}))[0]

            moved, used = sources.apply(
                base,
                model,
                place["iso3"],
                full,
                result_of,
                place_name=place.get("adm1") or place.get("name"),
                ran=ran,
            )
            for u in used:
                out[u["input"]] = moved[u["input"]]
                notes.append(u)
        if later:
            tfr = (place.get("measures") or {}).get("tfr")
            if tfr:
                out["later"] = later_richmond(tfr, rep)
                notes.append(
                    {
                        "kind": "later",
                        "value": out["later"],
                        "births_per_woman": tfr,
                        "how": (place.get("measures_how") or {}).get("tfr"),
                        "fallback": False,
                    }
                )
            else:
                notes.append(
                    {
                        "kind": "later",
                        "value": engine.defaults(model)["later"],
                        "births_per_woman": None,
                        "fallback": True,
                        "how": "Labs holds no fertility figure for this place: the model's own "
                        f"{engine.defaults(model)['later']:.1f} is used.",
                    }
                )
        return out, notes

    return adjust


# ---------------------------------------------------------------------------------------------------- describing


def _headline(model: str, overrides: dict, factor: float = 1.0) -> float:
    from connect_labs.effectiveness import result

    return result.OUTPUTS[model](engine.run(model, overrides))[0] * factor


def effects(choice: Choice) -> dict[str, list[dict]]:
    """Each option's effect on each model it touches: the model's own headline multiple (its own inputs, before any
    place) under that option, against the default."""
    out = {}
    for m in choice.models:
        base = _headline(m, choice.default_option.sets.get(m, {}), choice.default_option.factor)
        rows = []
        for o in choice.options:
            if o.per_place or choice is PLACE_RISK:
                rows.append({"option": o.key, "multiple": None, "per_place": True})
                continue
            x = _headline(m, o.sets.get(m, {}), o.factor)
            rows.append({"option": o.key, "multiple": x, "change_pct": (x / base - 1) * 100 if base else None})
        out[m] = rows
    return out


def describe(values: Mapping[str, str], models=None, place_risk: bool = True) -> dict:
    """Everything a page, an MCP answer or an agent needs: each listed input, in its section, with its values, the
    current and default choices, who raised and decided it, and its effect on each model; then the source policy and
    the range."""
    shown = []
    for s in (*CHOICES, PLACE_RISK):
        current = ("on" if place_risk else "off") if s is PLACE_RISK else choice(values, s.key)
        shown.append(
            {
                "key": s.key,
                "link_key": PLACE_RISK_KEY if s is PLACE_RISK else s.key,
                "section": s.section,
                "label": s.label,
                "what": s.what,
                "models": list(s.models),
                "in_play": models is None or any(m in models for m in s.models),
                "options": [
                    {
                        "key": o.key,
                        "label": o.label,
                        "note": o.note,
                        "factor": o.factor,
                        "per_place": bool(o.per_place),
                        # a fixed alternative the vendored model has since adopted: choosing it changes nothing
                        "same_as_model": o.same_as_model(),
                    }
                    for o in s.options
                ],
                "default": s.default,
                "current": current,
                "changed": current != s.default,
                "current_label": s.option(current).label,
                "raised": s.raised,
                "decided": s.decided,
                "effects": effects(s),
            }
        )
    return {
        "choices": shown,
        # the CEA sections in order, for a page that lists the inputs by section
        "sections": [{"key": k, "title": groups.TITLES[k]} for k in groups.ORDER],
        "repeat_enrol": {"link_key": REPEAT_KEY, "value": repeat_enrol(values), "default": DEFAULT_REPEAT},
        "baseline": sources.describe(baseline(values)),
        "range": {"link_key": RANGE_KEY, "pct": range_pct(values), "default": ranges.DEFAULT_PCT},
        "used": phrases(values, place_risk, models),
    }


def phrases(values: Mapping[str, str], place_risk: bool = True, models=None) -> list[str]:
    """The listed inputs a scenario changes, where they differ from the default, as short phrases ("MBW later children:
    1.5 everywhere"): what a scenario's summary says it used."""
    out = []
    for s in (*CHOICES, PLACE_RISK):
        if models is not None and not any(m in models for m in s.models):
            continue
        current = ("on" if place_risk else "off") if s is PLACE_RISK else choice(values, s.key)
        if current != s.default:
            label = s.option(current).label
            if s.key == "later" and current == "richmond":
                label += f", repeat enrolment {repeat_enrol(values):.0%}"
            out.append(f"{s.label}: {label}")
    b = baseline(values)
    if not sources.is_default(b):
        out.append(f"Baseline: {sources.label(b)}")
    elif sources.year_of(b):
        out.append(f"Baseline: counts projected to {sources.year_of(b)}")
    if range_pct(values) != ranges.DEFAULT_PCT:
        out.append(f"Stated range: ±{range_pct(values):g}%")
    return out
