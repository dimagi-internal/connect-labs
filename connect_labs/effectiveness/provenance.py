"""How every CEA input value says where it came from: one registry of the rules that pick a value and the assumptions
that shape it, and one record shape every value carries.

Owner, Jon, 19 Dec 2026: "we are going to have an evolving set of algorithms and different approaches and different
sources ... we are building a system that can be extremely clear about its assumptions and options in each and every
case." So the choices Labs makes are DATA, not branches:

* **Rules** (``RULES``) pick one figure from the candidates Labs holds for an input (the newest survey, the most
  confident, a blend). Each is a registered function with a key, a version, a label and a plain description; adding
  one is ``register_rule(...)``, and every surface (the Baseline choice, the agent tools, the Sources page, the
  country page) lists it from here. Bump ``version`` when what a rule computes changes, so a value records which
  version picked it.
* **Assumptions** (``ASSUMPTIONS``) are the named steps that change or qualify a value after or instead of a rule:
  a fallback, a scaling, a levelling, the trust dial. A value lists the keys of the ones applied to it; the registry
  says what each one is and where it is made in the code.

**The record** every value carries (``record``) is the same everywhere a value is shown: ``value``, ``source``,
``release``, ``year``, ``rule`` (key, version, label), ``candidates`` (each with its value, year, standard error,
whether it was used and its weight), ``assumptions`` (keys) and ``alternatives`` (the value each other registered rule
would give from the same candidates, so a reader sees what the choice moves).

Pure: no Django.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Rule:
    """One registered way to pick a figure among candidates."""

    key: str
    version: int
    label: str
    summary: str
    #: ``fn(candidates, params) -> (used, how)``: ``candidates`` newest first, each with ``value``, ``year`` and
    #: ``se`` (or None) and ``modelled`` where it is a modelled estimate; ``used`` is ``[(candidate, weight), ...]``.
    fn: Callable[[list[dict], Mapping], tuple[list[tuple[dict, float]], str]]
    params: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class Assumption:
    """One named step that changes or qualifies a value; a value lists the keys of those applied to it."""

    key: str
    version: int
    label: str
    summary: str
    #: Where the step is made (module.function), so a reader can find it.
    where: str


RULES: dict[str, Rule] = {}
ASSUMPTIONS: dict[str, Assumption] = {}


def register_rule(rule: Rule) -> Rule:
    if rule.key in RULES:
        raise ValueError(f"rule {rule.key!r} is already registered")
    RULES[rule.key] = rule
    return rule


def register_assumption(a: Assumption) -> Assumption:
    if a.key in ASSUMPTIONS:
        raise ValueError(f"assumption {a.key!r} is already registered")
    ASSUMPTIONS[a.key] = a
    return a


# ---------------------------------------------------------------------------------------------------- the rules


def _newest(cs: list[dict], params: Mapping):
    surveys = [c for c in cs if not c.get("modelled")]
    pick = surveys[0] if surveys else cs[0]
    return [(pick, 1.0)], ("the newest survey" if surveys else "the only figure held (modelled)")


def _confident(cs: list[dict], params: Mapping):
    within = params["within_years"]
    newest = cs[0]
    pool = [c for c in cs if c["year"] >= newest["year"] - within and c.get("se") is not None]
    if not pool:
        return [
            (newest, 1.0)
        ], "the newest survey (no survey in the period says how sure it is, so none is more confident)"
    best = min(pool, key=lambda c: (c["se"], -c["year"]))
    return [(best, 1.0)], (
        f"the most confident figure within {within} years of the newest (standard error {best['se']:.1f} points, "
        f"from {best.get('se_from') or 'its interval'})"
    )


def _blend(cs: list[dict], params: Mapping):
    within = params["within_years"]
    newest = cs[0]
    pool = [c for c in cs if c["year"] >= newest["year"] - within]
    if len(pool) == 1:
        return [(newest, 1.0)], f"the newest figure (the only one within {within} years)"
    if all(c.get("se") for c in pool):
        ws = [1 / c["se"] ** 2 for c in pool]
        return [(c, w / sum(ws)) for c, w in zip(pool, ws)], (
            f"{len(pool)} figures within {within} years of the newest, weighted by the inverse of their variance"
        )
    return [(c, 1 / len(pool)) for c in pool], (
        f"{len(pool)} figures within {within} years of the newest, weighted equally "
        "(not every one says how sure it is)"
    )


NEWEST = register_rule(
    Rule(
        "newest",
        1,
        "Newest survey",
        "The newest survey Labs holds (the DHS Program's own at a tie); a modelled estimate is never the newest "
        "survey. The default: a programme starts from today's coverage, and coverage moves fast.",
        _newest,
    )
)
CONFIDENT = register_rule(
    Rule(
        "confident",
        1,
        "Most confident recent figure",
        "Of the figures within 5 years of the newest, the one with the smallest standard error (its published "
        "interval, else its sample size with a design effect of 2). A modelled estimate may be chosen.",
        _confident,
        {"within_years": 5},
    )
)
BLEND = register_rule(
    Rule(
        "blend",
        1,
        "Blend of recent figures",
        "The figures within 3 years of the newest, weighted by the inverse of their variance (equally when "
        "one does not "
        "say how sure it is), each survey counted once. A modelled estimate may be included.",
        _blend,
        {"within_years": 3},
    )
)
DEFAULT_RULE = NEWEST.key


def apply_rule(key: str, cs: list[dict]):
    """``(used, how, rule)`` for a registered rule over annotated candidates (newest first); the default rule for an
    unknown key."""
    rule = RULES.get(key) or RULES[DEFAULT_RULE]
    used, how = rule.fn(cs, rule.params)
    return used, how, rule


def combine(used: Sequence[tuple[dict, float]]) -> tuple[float, float | None]:
    """The weighted value and its standard error (None unless every used figure has one)."""
    value = sum(c["value"] * w for c, w in used)
    se = math.sqrt(sum((w * c["se"]) ** 2 for c, w in used)) if all(c.get("se") is not None for c, _ in used) else None
    return value, se


def alternatives(cs: list[dict], scale: float = 1.0) -> dict[str, float]:
    """The value each registered rule gives from the same candidates (x ``scale``), so a reader sees what the choice
    moves."""
    out = {}
    for key, rule in RULES.items():
        used, _how = rule.fn(cs, rule.params)
        out[key] = round(combine(used)[0] * scale, 6)
    return out


def rule_ref(key: str) -> dict:
    r = RULES.get(key) or RULES[DEFAULT_RULE]
    return {"key": r.key, "version": r.version, "label": r.label}


# ---------------------------------------------------------------------------------------------------- assumptions

for _a in (
    Assumption(
        "spec_figure",
        1,
        "The published model's own figure",
        "Labs holds no figure for this input in this country, or the model's survey is at least two years newer than "
        "Labs' newest (and not the same survey dated differently): the figure connect-cea-models vendored stands.",
        "labs_inputs.pick",
    ),
    Assumption(
        "same_survey_dating",
        1,
        "Same survey, dated differently",
        "The model dates a survey by its fieldwork's end and Labs by its start; a survey id or a fieldwork range that "
        "starts in Labs' year is one survey, so Labs' copy is used.",
        "labs_inputs.same_survey",
    ),
    Assumption(
        "survey_counted_once",
        1,
        "Each survey counted once",
        "UNICEF's copy of a DHS the DHS Program also publishes is dropped from the candidates.",
        "labs_inputs.distinct",
    ),
    Assumption(
        "admin_fallback",
        1,
        "Programme-reported figure",
        "No survey figure: the figure the programme reports (vitamin A two-dose, UNICEF; pre-school deworming, WHO, "
        "ten years old or less and under 100%). Programme data often reads higher than a survey.",
        "labs_inputs.admin_figure",
    ),
    Assumption(
        "median_fallback",
        1,
        "Labs' fallback median",
        "No figure at all: the median the published model states (deworming 46%, worm burden 9.3%).",
        "labs_inputs.labs_fallback",
    ),
    Assumption(
        "modelled_candidate",
        1,
        "A modelled estimate among the candidates",
        "IHME's Local Burden of Disease estimate is a candidate beside the surveys (internal testing only); only "
        "'most confident' and 'blend' may use it.",
        "labs_inputs.MODELLED",
    ),
    Assumption(
        "trust_pull",
        1,
        "Pulled toward the model's figure by the trust dial",
        "Below 100% trust, Labs' figure is moved toward the published model's (a country) or its country's "
        "(a region): "
        "anchor + trust x (figure - anchor).",
        "labs_inputs.apply, market._pull",
    ),
    Assumption(
        "area_survey",
        1,
        "The area's own survey figure",
        "The region's (or district's) own figure from its survey, as a share.",
        "baseline._pct",
    ),
    Assumption(
        "area_pattern_scaling",
        1,
        "The country's figure scaled by the area's pattern",
        "The model's country figure times the area's measure over the country's (from one source, nearest year): "
        "diarrhoea and child death rates by under-five mortality, worm burden by STH prevalence.",
        "baseline._scaled",
    ),
    Assumption(
        "levelled_to_country",
        1,
        "Levelled to the country's current figure",
        "A region's modelled newborn mortality scaled so the country's regions average to its current UN figure.",
        "baseline._levelled_newborn",
    ),
    Assumption(
        "country_figure",
        1,
        "The country's figure",
        "The area has no figure of its own for this input: it takes the country's.",
        "baseline.Baselines.for_area",
    ),
):
    register_assumption(_a)


# ---------------------------------------------------------------------------------------------------- the record


def record(
    *,
    value,
    source=None,
    release=None,
    year=None,
    rule: "str | Mapping | None" = None,
    candidates: list | None = None,
    assumptions: Sequence[str] = (),
    alternatives: Mapping[str, float] | None = None,
) -> dict:
    """The provenance one value carries, in the one shape every surface shows. Unknown assumption keys are refused,
    so a value never cites a step the registry cannot explain."""
    unknown = [a for a in assumptions if a not in ASSUMPTIONS]
    if unknown:
        raise KeyError(f"unregistered assumption(s) {unknown}: register them in provenance.ASSUMPTIONS")
    return {
        "value": value,
        "source": source,
        "release": release,
        "year": year,
        "rule": (rule if isinstance(rule, Mapping) else rule_ref(rule)) if rule else None,
        "candidates": list(candidates or []),
        "assumptions": list(dict.fromkeys(assumptions)),
        "alternatives": dict(alternatives or {}),
    }


def describe() -> dict:
    """The registry for a page, a tool or an agent: every rule and assumption, with its version and description."""
    return {
        "default_rule": DEFAULT_RULE,
        "baseline_methods": [
            {"key": r.key, "version": r.version, "label": r.label, "summary": r.summary} for r in METHODS.values()
        ],
        "rules": [
            {"key": r.key, "version": r.version, "label": r.label, "summary": r.summary, "params": dict(r.params)}
            for r in RULES.values()
        ],
        "assumptions": [
            {"key": a.key, "version": a.version, "label": a.label, "summary": a.summary, "where": a.where}
            for a in ASSUMPTIONS.values()
        ],
    }


def labels(keys: Sequence[str]) -> list[str]:
    return [ASSUMPTIONS[k].label for k in keys if k in ASSUMPTIONS]


# ---------------------------------------------------------------------------------------------------- baseline methods

#: The second family of rules: how a place's MORTALITY inputs are taken from the published source families (UN IGME,
#: IHME GBD 2023). Implemented in ``sources`` (one place, as before); registered here so a mortality value names its
#: method and version as a survey value names its rule.
METHODS: dict[str, Rule] = {}


def _not_here(cs, params):  # the computation lives in ``sources``; the registry carries the description
    raise NotImplementedError("baseline methods are computed in effectiveness.sources")


for _key, _label, _summary in (
    (
        "newest",
        "Most recent estimate per place",
        "For each place, the most recent estimate held: UN IGME 2024 for a country, GBD 2023's own figure for a state "
        "or province GBD estimates. The default.",
    ),
    (
        "latest",
        "One pinned release everywhere",
        "The first source family holding the place, one release everywhere; with UN IGME alone this is the models as "
        "published.",
    ),
    (
        "average",
        "Geometric blend of the families",
        "The geometric mean of the families' figures, one vote per family, latest release each.",
    ),
    (
        "conservative",
        "Lowest result",
        "Per place, the family whose figure gives the lowest result.",
    ),
    (
        "projected",
        "Carried to the baseline year",
        "The latest figure carried to the baseline year on the same source's own trend, capped at 5% a year and five "
        "years.",
    ),
):
    METHODS[_key] = Rule(_key, 1, _label, _summary, _not_here)


def method_ref(key: str) -> dict:
    m = METHODS.get(key)
    return {
        "family": "baseline_method",
        "key": key,
        "version": m.version if m else None,
        "label": m.label if m else key,
    }
