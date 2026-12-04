"""Stances: the judgement calls that apply across models, named, with their options, who raised them and their effect.

"The MBW vs. KC result rests on two GiveWell judgment calls. Decide one stance and apply it to both models" (the
Jon/Beth/Neal tab), and the 30 Nov 2026 notes add more of the same kind. Each was a fixed number inside one model; here
each is a ``Stance``: a key, a plain label, its options (each option sets some of the models' own inputs, or is a
factor applied after the model), its default, who raised and who decided it, and when.

**Every default is the model's own value, at whichever version is vendored**, so a scenario that names no stance
gives the published result. A default option sets nothing; where its label shows a value (``own``), the value is read
from the spec being shown, never typed, because connect-cea-models changes the models over time (MBW 1.1 took 12.6%
and 1.5 as its own, where 1.0 had 16% and 2.0). The other options are fixed alternatives, each with its value in its
label; an option whose value the model has since adopted changes nothing, and ``describe`` says so (``same_as_model``).

A scenario carries its stances in the link (``st.<key>=<option>``), so a saved scenario keeps them, along with two
settings of the same kind that are not about one model's inputs: the baseline method (``baseline_method=``,
``sources=``, ``baseline_year=``: which published figures a place's mortality inputs rest on and how several are
combined, ``sources``; an old link's ``source=`` is read as one of them) and ``range=`` (the ±X% of the stated range,
``ranges``). ``Scenario.judgement`` holds them all, only where they differ from the default.

Where a stance acts:

* an input stance (MBW's evidence set, later children, the breastfeeding gap, funging) sets the model's own inputs,
  beneath anything the person sets by hand (``i.<model>.<input>`` still wins);
* later children by Richmond's rule is per place: it needs the place's fertility (``tfr``, Labs' indicator) and falls
  back to the model's own value, saying so, where Labs holds none;
* Dimagi delivery confidence is a factor on every model's effect, applied in one place (``sizing``, through the effect
  dial's arithmetic, ``result.scale_multiple``), separate from GiveWell's external validity ``ev`` in each model;
* Kangaroo Care's risk by place is the scenario's existing ``place_risk`` switch, registered here so it is listed with
  the rest; its link key and default are unchanged.

Pure: no Django.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from connect_labs.effectiveness import engine, ranges, sources

PREFIX = "st."
#: An old link's data-source key, read as a baseline method (``sources.LEGACY``); never written.
SOURCE_KEY = sources.LEGACY_KEY
BASELINE_KEYS = (sources.METHOD_KEY, sources.SOURCES_KEY, sources.YEAR_KEY)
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
    #: option of a stance about a model's inputs: that option sets nothing, so it is whatever the vendored model uses.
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
class Stance:
    key: str
    label: str
    what: str
    options: tuple[Option, ...]
    default: str
    models: tuple[str, ...]
    raised: str
    decided: str

    def option(self, key: str | None) -> Option:
        return next((o for o in self.options if o.key == key), self.default_option)

    @property
    def default_option(self) -> Option:
        return next(o for o in self.options if o.key == self.default)


STANCES: tuple[Stance, ...] = (
    Stance(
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
    Stance(
        "mbw_effect",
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
    Stance(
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
                "formula, worked out with each place's fertility.",
            ),
        ),
        "model",
        ("mbw",),
        "Shayoni (1.5 or 1, from the Pakistan study) and Richmond (per country), 30 Nov 2026",
        "Shayoni and Neal, 30 Nov 2026: use Richmond's rule. Whether non-base scenarios use 1.5: open.",
    ),
    Stance(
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
    Stance(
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
    ),
)
BY_KEY = {s.key: s for s in STANCES}

#: Kangaroo Care's risk by place is the scenario's own ``place_risk`` switch (``Scenario.place_risk``), one setting
#: with one link key, not a stance. The Stances panel and a scenario's summary list it beside the stances, as this
#: says it (``place_risk_entry``, ``phrases``).
PLACE_RISK_KEY = "place_risk"
PLACE_RISK = Stance(
    "kc_place_risk",
    "Kangaroo Care risk by place",
    "Scale KC's 13% baseline risk by each place's newborn mortality (a Labs reading) or use the model's one "
    "figure everywhere. The scenario's place_risk switch.",
    (
        Option("on", "Scaled to the place (Labs)"),
        Option("off", "The model's 13% everywhere"),
    ),
    "on",
    ("kc",),
    "Labs (calibrated on the model's own Nigeria, Liberia and Uganda scenarios)",
    "Shayoni, 30 Oct 2026: KC is not scaled by place in the model. Labs' default stays on until the spec settles.",
)


# ---------------------------------------------------------------------------------------------------- the link


def _number(v, lo: float, hi: float) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if lo <= x <= hi else None


def from_params(params: Mapping[str, str]) -> dict[str, str]:
    """The stances, source policy and range a link sets, only where they differ from the default. Anything
    unrecognised is dropped, as the rest of a scenario's link degrades to the default."""
    out: dict[str, str] = {}
    for s in STANCES:
        v = str(params.get(PREFIX + s.key, "")).strip()
        if v and v != s.default and any(o.key == v for o in s.options):
            out[s.key] = v
    rep = _number(params.get(PREFIX + REPEAT_KEY), 0.0, 1.0)
    if rep is not None and rep != DEFAULT_REPEAT:
        out[REPEAT_KEY] = _fmt(rep)
    out.update(sources.from_params(params))
    pct = _number(params.get(RANGE_KEY), 0.0, ranges.MAX_PCT)
    if pct is not None and pct != ranges.DEFAULT_PCT:
        out[RANGE_KEY] = _fmt(pct)
    return out


def to_params(settings: Mapping[str, str]) -> dict[str, str]:
    out = {}
    for k, v in settings.items():
        if k in (*BASELINE_KEYS, RANGE_KEY):
            out[k] = v
        else:
            out[PREFIX + k] = v
    return out


def link_keys() -> list[str]:
    """Every link key this module reads, for a tool or an agent to name."""
    return [PREFIX + s.key for s in STANCES] + [PREFIX + REPEAT_KEY, *BASELINE_KEYS, RANGE_KEY]


def _fmt(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def choice(settings: Mapping[str, str], key: str) -> str:
    return settings.get(key, BY_KEY[key].default)


def repeat_enrol(settings: Mapping[str, str]) -> float:
    return float(settings.get(REPEAT_KEY, DEFAULT_REPEAT))


def baseline(settings: Mapping[str, str]) -> dict[str, str]:
    """The baseline-method settings in a scenario's stances (none at the default)."""
    return {k: settings[k] for k in BASELINE_KEYS if k in settings}


def range_pct(settings: Mapping[str, str]) -> float:
    return float(settings.get(RANGE_KEY, ranges.DEFAULT_PCT))


# ---------------------------------------------------------------------------------------------------- applying


def later_richmond(births_per_woman: float, repeat: float = DEFAULT_REPEAT) -> float:
    """Children who benefit per pair by Richmond's rule, worked out per place with the MBW model's own formula
    (MBW 1.1, the "later" input's own note):

        later = 1 + (births per woman / 2 - 1) x 0.75 x (1 - repeat enrolment), at least 1, at most 2

    The enrolled baby counts in full (the 1); the births after her are births per woman / 2 less the enrolled one;
    each counts at 75%, and the share of mothers Connect would enrol again for a later pregnancy is taken out (those
    babies count at their own enrolment), 50% until there is data. MBW 1.1 works this out once, with Nigeria's UN WPP
    fertility, and uses the result (1.5) everywhere; this stance works it out with each place's own fertility. (Until
    Dec 2026 Labs used 1 + 0.75 x (births per woman - 1) x 0.5 x (1 - repeat), which gave Nigeria 1.68, above the
    model's own; the model's formula is the one that counts.)"""
    raw = 1 + max(0.0, births_per_woman / 2 - 1) * LATER_WEIGHT * (1 - repeat)
    return min(LATER_CAP, raw)


def effect_factor(settings: Mapping[str, str]) -> float:
    """The factor applied after every model (Dimagi delivery confidence)."""
    f = 1.0
    for s in STANCES:
        f *= s.option(choice(settings, s.key)).factor
    return f


def model_overrides(settings: Mapping[str, str], model: str) -> dict[str, float]:
    """The model's own inputs the stances set everywhere (not per place). Defaults set the models' own values, so
    nothing moves."""
    out: dict[str, float] = {}
    for s in STANCES:
        if model not in s.models or s.key not in settings:
            continue
        out.update(s.option(settings[s.key]).sets.get(model, {}))
    return out


def place_adjuster(
    settings: Mapping[str, str], model: str, overrides: Mapping[str, float] | None = None
) -> Callable[[dict, dict], tuple[dict, list]] | None:
    """What ``market.size`` calls for each place to put the per-place stances and the baseline method on its inputs:
    ``adjust(place, inputs) -> (inputs, notes)``. None when nothing here is per place for this model. KC's baseline
    method acts on its risk by place, not its inputs (``risk_source``). ``overrides`` (the person's own inputs) are
    what the conservative method's per-place lowest result is judged at."""
    later = model == "mbw" and choice(settings, "later") == "richmond"
    by_source = model != "kc" and not sources.moves_nothing(baseline(settings)) and bool(sources.inputs_for(model))
    if not (later or by_source):
        return None
    rep = repeat_enrol(settings)
    base = baseline(settings)

    def adjust(place: dict, inputs: dict) -> tuple[dict, list]:
        notes = []
        out = dict(inputs)
        if by_source:
            full = {**engine.defaults(model), **out}

            def result_of(values, _full=full):
                from connect_labs.effectiveness import result

                own = sources._own(model, place["iso3"])
                moved = {k: _full[k] * v / own[k] if own.get(k) else v for k, v in values.items()}
                return result.OUTPUTS[model](engine.run(model, {**_full, **moved, **(overrides or {})}))[0]

            moved, used = sources.apply(
                base, model, place["iso3"], full, result_of, place_name=place.get("adm1") or place.get("name")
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


def effects(stance: Stance) -> dict[str, list[dict]]:
    """Each option's effect on each model it touches: the model's own headline multiple (its own inputs, before any
    place) under that option, against the default."""
    out = {}
    for m in stance.models:
        base = _headline(m, stance.default_option.sets.get(m, {}), stance.default_option.factor)
        rows = []
        for o in stance.options:
            if o.per_place or stance is PLACE_RISK:
                rows.append({"option": o.key, "multiple": None, "per_place": True})
                continue
            x = _headline(m, o.sets.get(m, {}), o.factor)
            rows.append({"option": o.key, "multiple": x, "change_pct": (x / base - 1) * 100 if base else None})
        out[m] = rows
    return out


def describe(settings: Mapping[str, str], models=None, place_risk: bool = True) -> dict:
    """Everything a Stances panel, an MCP answer or an agent needs: each stance with its options, the current and
    default choices, who raised and decided it, and its effect on each model; then the source policy and the range."""
    shown = []
    for s in (*STANCES, PLACE_RISK):
        current = ("on" if place_risk else "off") if s is PLACE_RISK else choice(settings, s.key)
        shown.append(
            {
                "key": s.key,
                "link_key": PLACE_RISK_KEY if s is PLACE_RISK else PREFIX + s.key,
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
        "stances": shown,
        "repeat_enrol": {"link_key": PREFIX + REPEAT_KEY, "value": repeat_enrol(settings), "default": DEFAULT_REPEAT},
        "baseline": sources.describe(baseline(settings)),
        "range": {"link_key": RANGE_KEY, "pct": range_pct(settings), "default": ranges.DEFAULT_PCT},
        "used": phrases(settings, place_risk, models),
    }


def phrases(settings: Mapping[str, str], place_risk: bool = True, models=None) -> list[str]:
    """The stances a scenario uses, where they differ from the default, as short phrases ("MBW later children: 1.5
    everywhere"): what a scenario's summary says it used."""
    out = []
    for s in (*STANCES, PLACE_RISK):
        if models is not None and not any(m in models for m in s.models):
            continue
        current = ("on" if place_risk else "off") if s is PLACE_RISK else choice(settings, s.key)
        if current != s.default:
            label = s.option(current).label
            if s.key == "later" and current == "richmond":
                label += f", repeat enrolment {repeat_enrol(settings):.0%}"
            out.append(f"{s.label}: {label}")
    b = baseline(settings)
    if not sources.is_default(b):
        out.append(f"Baseline: {sources.label(b)}")
    elif sources.year_of(b):
        out.append(f"Baseline: counts projected to {sources.year_of(b)}")
    if range_pct(settings) != ranges.DEFAULT_PCT:
        out.append(f"Stated range: ±{range_pct(settings):g}%")
    return out
