"""The scenario: the properties of what someone is working on, as one object.

Every page of the cost-effectiveness explorer is a view of the same few choices: which places, which programmes
(models), what the models are assumed to say, and the bar they are held to. They were kept apart, once per page and
under different link keys. A ``Scenario`` is those choices in one place, read from a link and written back to one, so a
change made on one page is the same change on the next and any state is a link someone can send.

* **Places**: an indicator over a threshold in some countries (``indicator=all`` means everywhere with data), at the
  grain of a ``country`` or a ``territory`` (a state or province). Whole countries are ``iso``; ``regions`` narrows a
  country to some of its regions (``ISO3:boundary_id``, geoBoundaries' own ``shapeID``, which survives a reload where a
  database id would not): a country with regions chosen is sized from just those, a country in ``iso`` stays whole.
* **Programmes**: one or more models.
* **Target**: how many people to reach. With one, the best places are filled first (``market.plan``), within any
  **limits** (the smallest place worth working in, the most countries).
* **Budget**: dollars a year to spend, the same plan asked in dollars (``budget.plan``): the best places first until
  the spend reaches it. With a target as well, whichever comes first.
* **Trust**: how far to believe a place's own figures, from 100% (all of it) down to 0% (a territory takes its
  country's, a country takes the model's): the way to see whether a plan survives noisy data.
* **Dials**: three plain changes to a model, the same on every page: ``extra`` (dollars a person a year the model does
  not count; below zero when delivery is cheaper), ``effect`` (% of the model's effect on deaths) and ``reach`` (the
  most of a place's cases the programme can reach, in %). Link key ``<model>_<dial>``. A model whose practical reach is
  below everyone starts lower (``DIAL_DEFAULTS``).
* **Assumptions**: any of a model's own inputs, changed. Link key ``i.<model>.<input>``. ``place_risk=0`` switches off
  scaling a model's baseline risk to the place (``market.PLACE_RISK``).
* **Bar**: the multiple of GiveWell's benchmark a programme must clear.
* **Stances**: named judgement calls that apply across models (``st.<key>``), the data-source policy (``source``) and
  the ±X% of the stated range (``range``): ``stances`` reads and writes them, ``judgement`` applies them.

Only what differs from the default is written to a link, so a default scenario is the bare page. Pure: no Django, no
database. Whether an indicator or a country exists is the baseline's to say (``people``); this module keeps what it
was given.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from connect_labs.effectiveness import engine, explore

EVERYWHERE = "all"
DEFAULT_MODEL = "chc"
GRAINS = ("country", "territory")
COST_BASES = ("model", "observed")
DEFAULT_GRAIN = "country"

#: The dials, in the order a page shows them. ``extra`` is dollars (and may be negative: delivery cheaper than
#: the model); ``effect``, ``reach`` and ``counted`` are percent.
#: ``reach`` (the most of a place's cases) is a market's, ``counted`` (the share of a delivery's people believed) a
#: delivery's: each page shows the one it uses (``describe.LEAVES_OUT``).
DIALS: tuple[dict, ...] = (
    {
        "key": "extra",
        "label": "Extra cost per person",
        "unit": "$ a year, below zero if cheaper",
        "default": 0.0,
        "signed": True,
        "hint": "Cost the model does not count, bought outside the programme; below zero when delivery costs less",
    },
    {
        "key": "effect",
        "label": "Effect",
        "unit": "% of the model's",
        "default": 100.0,
        "signed": False,
        "hint": "How much of the model's effect on deaths you believe",
    },
    {
        "key": "reach",
        "label": "Most you can reach",
        "unit": "% of the cases in a place",
        "default": 100.0,
        "signed": False,
        "hint": "The most of a place's cases the programme can reach: nobody reaches all of them",
    },
    {
        "key": "counted",
        "label": "People counted",
        "unit": "% of those reached",
        "default": 100.0,
        "signed": False,
        "hint": "The share of the people a delivery counted you believe are distinct people reached",
    },
)
KNOBS = tuple(d["key"] for d in DIALS)
KNOB_DEFAULT = {d["key"]: d["default"] for d in DIALS}
SIGNED = {d["key"] for d in DIALS if d["signed"]}

#: A programme that cannot practically reach everyone starts at the most it can. Kangaroo Care enrols small babies at
#: home through visits: half of a place's small babies at best (owner, 17 Nov 2026).
DIAL_DEFAULTS: dict[str, dict[str, float]] = {"kc": {"reach": 50.0}}

#: Place choices a link may carry besides the ones above: the baseline reads them, a scenario only keeps them.
PLACE_EXTRAS = ("method", "resolution", "year", "target_year", "admin_level", "rollup")


def _stances():
    from connect_labs.effectiveness import stances  # imports engine and sources only; kept lazy as market is

    return stances


def default_dial(model: str, knob: str) -> float:
    """A dial's starting value for a model."""
    return DIAL_DEFAULTS.get(model, {}).get(knob, KNOB_DEFAULT[knob])


def dial_defaults() -> dict[str, dict[str, float]]:
    """Every model's starting value for every dial, for a page to compare against."""
    return {m: {k: default_dial(m, k) for k in KNOBS} for m in engine.MODELS}


def number(value: Any, default: float | None = None, *, positive: bool = False, signed: bool = False):
    """A finite number from a link value (non-negative unless ``signed``), or ``default``."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(v) or math.isinf(v) or (v < 0 and not signed) or (positive and v <= 0):
        return default
    return v


def _s(v: float) -> str:
    """A number as it is written in a link: ``2`` rather than ``2.0``."""
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def _words(raw: str) -> list[str]:
    return [w for w in (raw or "").replace(" ", ",").split(",") if w]


def region_ref(word: str) -> str | None:
    """A region as a link names it, ``ISO3:boundary_id`` (the country upper-cased), or None if ``word`` is not one."""
    iso, sep, bid = str(word or "").strip().partition(":")
    iso, bid = iso.strip().upper(), bid.strip()
    if not sep or not bid or len(iso) != 3 or not iso.isalpha() or "," in bid:
        return None
    return f"{iso}:{bid}"


def region_country(ref: str) -> str:
    """The country a region ref is in."""
    return ref.partition(":")[0]


@dataclass(frozen=True)
class Cap:
    """A ceiling on a figure a plan can be held to: a place above it is left out, a place with no figure is kept
    (nothing says it is over), and a multiple is never changed by it.

    One row here is the whole definition: the link key, where the figure comes from in the baseline, the words the page
    uses, and the column it shows. The plan, the link, the page's controls and the agent tool all read this list, so a
    new ceiling is one ``Cap`` (and the baseline figure behind it), not a new argument through every layer between.
    """

    key: str
    #: The baseline indicator the figure comes from, and the name it carries on a place and a row.
    indicator: str
    field: str
    label: str
    unit: str
    hint: str
    column: str
    column_hint: str


CAPS: tuple[Cap, ...] = (
    Cap(
        "max_conflict",
        "conflict_rate",
        "conflict_rate",
        "Most reported conflict deaths",
        "per 100,000 people a year",
        "A place with more reported deaths from organised violence (UCDP) is left out. "
        "A place with no figure stays in.",
        "Conflict",
        "Reported conflict deaths a year per 100,000 people (UCDP, latest three years). Reported, not all: a low "
        "figure where few report is weaker evidence.",
    ),
    Cap(
        "max_remote",
        "share_beyond_2h",
        "remote_share",
        "Most people beyond two hours' walk of care",
        "% of a place's people",
        "A place where more of the people are further than two hours' walk from a health facility is left out: a "
        "team has a harder time reaching them. A place with no figure stays in.",
        "Remote",
        "Share of the people more than two hours' walk from healthcare (travel-time surface x population).",
    ),
)
CAP_KEYS = tuple(c.key for c in CAPS)


def caps_for_page() -> list[dict]:
    """The ceilings as a page reads them: what to ask for, in what words, and which column to show."""
    return [asdict(c) for c in CAPS]


@dataclass(frozen=True)
class PlanLimits:
    """The limits that make a plan something a team can run. Each is optional, and none changes a place's multiple.

    ``min_place`` leaves out a place that can give fewer people than that, ``max_countries`` keeps to the countries the
    best plan leans on most, and ``caps`` holds any of the ceilings in ``CAPS`` that are set (``{key: value}``). One
    object, so a new kind of limit is a field here, one in ``Scenario`` (which hands them over as ``limits()``), and
    its rule in ``market.plan``, not a new argument through every layer between.
    """

    min_place: float | None = None
    max_countries: int | None = None
    caps: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Scenario:
    """What someone is working on. Dials and assumptions hold only what differs from the default."""

    models: tuple[str, ...] = (DEFAULT_MODEL,)
    indicator: str = EVERYWHERE
    threshold: float | None = None
    iso: tuple[str, ...] = ()
    #: Regions chosen within countries, ``ISO3:boundary_id``; a country with any is sized from just those.
    regions: tuple[str, ...] = ()
    bar: float | None = None
    target: float | None = None
    #: Dollars a year to spend (``budget.plan``); alongside or instead of ``target``.
    budget: float | None = None
    min_place: float | None = None
    max_countries: int | None = None
    #: The ceilings that are set, ``{Cap.key: value}``.
    caps: Mapping[str, float] = field(default_factory=dict)
    trust: float = 100.0
    place_risk: bool = True
    grain: str = DEFAULT_GRAIN
    #: "model" prices a person at the model's own figure; "observed" moves it toward what delivered opportunities cost
    #: where there are some (``observed.blend``).
    cost_basis: str = "model"
    dials: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    overrides: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    place_extras: Mapping[str, str] = field(default_factory=dict)
    #: The judgement calls, where they differ from the default (``stances.from_params``): the stances (``<key>``), the
    #: repeat-enrolment share, the baseline method (``baseline_method``, ``sources``, ``baseline_year``) and the
    #: stated range (``range``). ``stances.baseline``, ``range_pct``, ``repeat_enrol`` and ``choice`` read it.
    judgement: Mapping[str, str] = field(default_factory=dict)

    # ---- reading

    @classmethod
    def from_params(cls, params: Mapping[str, str]) -> Scenario:
        """The scenario a link describes. Anything unrecognised degrades to the default; an assumption that is not an
        input of its model raises ``explore.ExploreError`` with words, as the model explorer does."""
        models: list[str] = []
        for m in _words(params.get("models", "")):
            if m in engine.MODELS and m not in models:
                models.append(m)
        dials: dict[str, dict[str, float]] = {}
        overrides: dict[str, dict[str, float]] = {}
        for m in engine.MODELS:
            changed = {}
            for knob in KNOBS:
                start = default_dial(m, knob)
                v = number(params.get(f"{m}_{knob}"), start, signed=knob in SIGNED)
                if v != start:
                    changed[knob] = v
            if changed:
                dials[m] = changed
            prefix = f"i.{m}."
            raw = {k[len(prefix) :]: v for k, v in params.items() if k.startswith(prefix)}
            if raw:
                overrides[m] = explore.clean_overrides(m, raw)
        grain = (params.get("grain") or DEFAULT_GRAIN).strip()
        basis = (params.get("cost_basis") or "model").strip()
        most = number(params.get("max_countries"), positive=True)
        trust = number(params.get("trust"), 100.0)
        regions = tuple(dict.fromkeys(r for w in str(params.get("regions") or "").split(",") if (r := region_ref(w))))
        narrowed = {region_country(r) for r in regions}
        return cls(
            models=tuple(models) or (DEFAULT_MODEL,),
            indicator=(params.get("indicator") or EVERYWHERE).strip(),
            threshold=number(params.get("threshold")),
            # a country with regions chosen is those regions, not the whole country as well
            iso=tuple(c for c in (w.upper() for w in _words(params.get("iso", ""))) if c not in narrowed),
            regions=regions,
            bar=number(params.get("bar"), positive=True),
            target=number(params.get("target"), positive=True),
            budget=number(params.get("budget"), positive=True),
            min_place=number(params.get("min_place"), positive=True),
            max_countries=max(1, int(most)) if most else None,
            caps={c.key: v for c in CAPS if (v := number(params.get(c.key), positive=True)) is not None},
            trust=min(trust, 100.0),
            place_risk=str(params.get("place_risk", "1")).strip().lower() not in ("0", "false", "off", "no"),
            grain=grain if grain in GRAINS else DEFAULT_GRAIN,
            cost_basis=basis if basis in COST_BASES else "model",
            dials=dials,
            overrides=overrides,
            place_extras={k: str(params[k]) for k in PLACE_EXTRAS if params.get(k)},
            judgement=_stances().from_params(params),
        )

    # ---- what it says

    @property
    def everywhere(self) -> bool:
        return self.indicator == EVERYWHERE

    @property
    def place_countries(self) -> tuple[str, ...]:
        """Every country the scenario names: the whole ones, then those it has regions in."""
        return tuple(dict.fromkeys([*self.iso, *(region_country(r) for r in self.regions)]))

    def narrowed_to(self, iso3: str) -> Scenario:
        """The same places in one country only: the country whole, or the regions chosen in it."""
        iso3 = iso3.upper()
        mine = tuple(r for r in self.regions if region_country(r) == iso3)
        return replace(self, iso=() if mine else (iso3,), regions=mine)

    def dial(self, model: str, knob: str) -> float:
        return self.dials.get(model, {}).get(knob, default_dial(model, knob))

    def dials_for(self, model: str) -> dict[str, float]:
        """All three dials for a model, the unchanged ones at the model's starting values."""
        return {k: self.dial(model, k) for k in KNOBS}

    def overrides_for(self, model: str) -> dict[str, float]:
        return dict(self.overrides.get(model, {}))

    def limits(self) -> PlanLimits:
        """The plan's limits, as ``market.size`` takes them."""
        return PlanLimits(self.min_place, self.max_countries, dict(self.caps))

    def resolved_bar(self, default: float) -> float:
        return self.bar if self.bar is not None else default

    def changes(self) -> dict[str, int]:
        """How far the scenario is from the models as published, for the panel's "N changed" line.

        Only the programmes in play count: a dial left on a model that is switched off does not change what is shown.
        Switching off place-scaled risk counts as an assumption, when a programme in play has it."""
        from connect_labs.effectiveness import market  # the one place that says which models scale to the place

        scaled_off = int(not self.place_risk and any(m in market.PLACE_RISK for m in self.models))
        return {
            "dials": sum(len(self.dials.get(m, {})) for m in self.models),
            "assumptions": sum(len(self.overrides.get(m, {})) for m in self.models)
            + scaled_off
            + int(self.trust != 100.0)
            + int(self.cost_basis != "model")
            + len(_stances().phrases(self.judgement, True, self.models)),
        }

    # ---- writing

    def place_params(self) -> dict[str, str]:
        """The place choices as the baseline reads them (``people.question_for``)."""
        out = dict(self.place_extras)
        if self.grain == "territory":
            # a state or province each, never a country folded into one row
            out["rollup"] = "0"
            out.setdefault("admin_level", "1")
        out["indicator"] = self.indicator
        if self.threshold is not None:
            out["threshold"] = _s(self.threshold)
        if self.iso or self.regions:
            # the countries the regions are in are asked about too, narrowed to the regions (``regions``)
            out["iso"] = ",".join(self.place_countries)
        if self.regions:
            out["regions"] = ",".join(self.regions)
        # the baseline method's year projects the counts too, unless the place question names its own target_year
        year = self.judgement.get("baseline_year")
        if year and "target_year" not in out:
            out["target_year"] = year
        return out

    def to_params(self) -> dict[str, str]:
        """The link: only what differs from the default, so ``from_params(to_params())`` is this scenario."""
        out = {"models": ",".join(self.models)}
        if not self.everywhere:
            out["indicator"] = self.indicator
            if self.threshold is not None:
                out["threshold"] = _s(self.threshold)
        if self.iso:
            out["iso"] = ",".join(self.iso)
        if self.regions:
            out["regions"] = ",".join(self.regions)
        if self.bar is not None:
            out["bar"] = _s(self.bar)
        if self.target is not None:
            out["target"] = _s(self.target)
        if self.budget is not None:
            out["budget"] = _s(self.budget)
        if self.min_place is not None:
            out["min_place"] = _s(self.min_place)
        if self.max_countries is not None:
            out["max_countries"] = str(self.max_countries)
        out.update({k: _s(v) for k, v in self.caps.items() if k in CAP_KEYS})
        if self.trust != 100.0:
            out["trust"] = _s(self.trust)
        if not self.place_risk:
            out["place_risk"] = "0"
        if self.grain != DEFAULT_GRAIN:
            out["grain"] = self.grain
        if self.cost_basis != "model":
            out["cost_basis"] = self.cost_basis
        out.update(self.place_extras)
        out.update(_stances().to_params(self.judgement))
        for m, changed in self.dials.items():
            out.update({f"{m}_{k}": _s(v) for k, v in changed.items()})
        for m, changed in self.overrides.items():
            out.update({f"i.{m}.{k}": _s(v) for k, v in changed.items()})
        return out

    def to_state(self, default_bar: float, default_threshold: float | None = None) -> dict:
        """Every choice written out, for a page to start from: the page changes it and writes the link back."""
        return {
            "models": list(self.models),
            "indicator": self.indicator,
            "threshold": self.threshold if self.threshold is not None else default_threshold,
            "iso": ",".join(self.iso),
            # names are the baseline's to give (``place_set.region_items``); a page fills them in
            "regions": [{"id": r, "iso3": region_country(r), "name": ""} for r in self.regions],
            "bar": self.resolved_bar(default_bar),
            "target": self.target,
            "budget": self.budget,
            "min_place": self.min_place,
            "max_countries": self.max_countries,
            **{c.key: self.caps.get(c.key) for c in CAPS},
            "trust": self.trust,
            "place_risk": self.place_risk,
            "grain": self.grain,
            "cost_basis": self.cost_basis,
            "dials": {m: self.dials_for(m) for m in engine.MODELS},
            "overrides": {m: dict(v) for m, v in self.overrides.items()},
            # the judgement calls' link keys (``stances.link_keys``), apart from the place choices the baseline reads
            "judgement": _stances().to_params(self.judgement),
            "extras": dict(self.place_extras),
        }
