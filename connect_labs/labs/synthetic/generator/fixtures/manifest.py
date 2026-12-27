"""Pydantic-validated YAML manifest schema for the synthetic generator.

The manifest is the structured contract between ACE's planning skill and
the engine. It is deterministic given ``random_seed`` and reviewable in
isolation — any opp's fixtures can be regenerated bit-for-bit from its
saved manifest.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    ValidationError,
    field_validator,
    model_validator,
)

from connect_labs.labs.synthetic.generator.fixtures.person_names import PersonNamesConfig

from . import corpus_manifest as cm


class ManifestValidationError(ValueError):
    """Raised when a manifest fails schema validation."""


# libyaml's C parser and emitter where the install has them (PyYAML's wheels do). A
# case-timelines manifest carries every modelled case, tens to hundreds of MB for a
# large opportunity, and the pure-Python ones spent most of a profile writing and
# re-reading it (4,000 cases: 168 of 221 seconds). Same documents, same safety.
YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
YAML_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)


class _NotStreamable(Exception):
    """A document only ``yaml.dump`` writes right: a repeated object (an anchor) or a tuple."""


def dump_yaml(data: Any) -> str:
    """``yaml.dump(data, Dumper=YAML_DUMPER, default_flow_style=False, sort_keys=False)``, streamed.

    The same bytes, without the memory. ``yaml.dump`` first turns the whole document into
    a graph of nodes, one per value, and only then writes it: an 8,000-case profile (a
    78 MB file) peaked 2 GB above its steady state there, and a 35,000-case one about
    9 GB -- most of a job machine's peak (2026-11-19). This hands the emitter one event
    per value as it walks the data, so nothing but the text accumulates. Each scalar is
    still represented and its tag resolved by PyYAML's own SafeRepresenter and Resolver,
    exactly as ``yaml.dump`` does (``yaml.serializer.Serializer.serialize_node``).

    An object that appears twice in ``data`` (a list, a dict, a date) gets an anchor and
    an alias from ``yaml.dump``; for that document this falls back to ``yaml.dump`` itself.
    Like ``yaml.dump`` with the safe dumper, it raises ``RepresenterError`` on a type the
    safe dumper has no representer for (a numpy number); anything else it does not
    write as a scalar, list or dict (a tuple) goes to ``yaml.dump`` as well.
    """
    from yaml import events as ev
    from yaml.nodes import MappingNode, ScalarNode, SequenceNode

    rep = yaml.SafeDumper(None, default_flow_style=False, sort_keys=False)
    map_tag = rep.resolve(MappingNode, None, True)
    seq_tag = rep.resolve(SequenceNode, None, True)
    seen: set[int] = set()

    def walk(x):
        # yaml.dump anchors any repeated object it does not ignore (a date, not just a
        # list or dict); ids are only compared while ``data`` holds every object alive.
        if not rep.ignore_aliases(x):
            if id(x) in seen:
                raise _NotStreamable
            seen.add(id(x))
        if type(x) is dict or type(x) is list:
            if type(x) is dict:
                yield ev.MappingStartEvent(None, map_tag, True, flow_style=False)
                for k, v in x.items():
                    yield from walk(k)
                    yield from walk(v)
                yield ev.MappingEndEvent()
            else:
                yield ev.SequenceStartEvent(None, seq_tag, True, flow_style=False)
                for v in x:
                    yield from walk(v)
                yield ev.SequenceEndEvent()
            return
        node = rep.represent_data(x)
        if not isinstance(node, ScalarNode):  # a tuple, say: let yaml.dump write it
            raise _NotStreamable
        implicit = (
            node.tag == rep.resolve(ScalarNode, node.value, (True, False)),
            node.tag == rep.resolve(ScalarNode, node.value, (False, True)),
        )
        yield ev.ScalarEvent(None, node.tag, implicit, node.value, style=node.style)

    def stream():
        yield ev.StreamStartEvent()
        yield ev.DocumentStartEvent(explicit=False)
        yield from walk(data)
        yield ev.DocumentEndEvent(explicit=False)
        yield ev.StreamEndEvent()

    try:
        return yaml.emit(stream(), Dumper=YAML_DUMPER)
    except _NotStreamable:
        return yaml.dump(data, Dumper=YAML_DUMPER, default_flow_style=False, sort_keys=False)


# ---------- Distributions ----------


class NormalDistribution(BaseModel):
    # `min`/`max` are accepted as aliases for lo/hi. They are the names an author
    # reaches for first, and before this they were silently swallowed by pydantic's
    # default extra="ignore" — a manifest that carefully bounded a field produced
    # unbounded draws (-0.776 people with a disability) with no error anywhere
    # (#1181). Anything else unknown now raises rather than vanishing.
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    distribution: Literal["normal"] = "normal"
    mean: float
    stddev: float = Field(ge=0)
    transform: str | None = None
    null_rate: float = Field(ge=0, le=1, default=0.0)
    # Optional plausible bounds (the profiler captures observed p1/p99). When set,
    # generated draws are clamped to [lo, hi] so an unbounded Normal can't emit
    # impossible values (negative ages, out-of-range vitals). Outliers may still
    # exceed these for seeded anomalies, but never flip sign on a non-negative field.
    lo: float | None = Field(default=None, validation_alias=AliasChoices("lo", "min"))
    hi: float | None = Field(default=None, validation_alias=AliasChoices("hi", "max"))
    # Round draws to whole numbers. A count of people is not 32.213 — and the HQ
    # schema's `int` kind only reaches fields the app declares, so a manifest-only
    # or orphan path had no way to say so (#1181).
    integer: bool = False

    @model_validator(mode="after")
    def _check_bounds(self):
        if self.lo is not None and self.hi is not None and self.hi < self.lo:
            raise ValueError("normal hi must be >= lo")
        return self


class UniformDistribution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    distribution: Literal["uniform"]
    low: float
    high: float
    transform: str | None = None
    null_rate: float = Field(ge=0, le=1, default=0.0)
    integer: bool = False

    @model_validator(mode="after")
    def _check_bounds(self):
        if self.high < self.low:
            raise ValueError("uniform high must be >= low")
        return self


class BinaryDistribution(BaseModel):
    """Draws 1 at ``rate`` (0 otherwise). ``period_rates`` overrides the rate for
    a specific period (week_index) so an outcome can vary round to round — e.g.
    vitamin-A confirmed at 0.52 in round 1 climbing to 0.68 by round 6."""

    distribution: Literal["binary"]
    rate: float = Field(ge=0, le=1)
    period_rates: dict[int, float] = Field(default_factory=dict)
    transform: str | None = None
    null_rate: float = Field(ge=0, le=1, default=0.0)

    @model_validator(mode="after")
    def _check_period_rates(self):
        for period, rate in self.period_rates.items():
            if not 0 <= rate <= 1:
                raise ValueError(f"period_rates[{period}] must be in [0, 1], got {rate}")
        return self

    def rate_for_period(self, period: int | None) -> float:
        if period is None:
            return self.rate
        return self.period_rates.get(period, self.rate)


class CategoricalDistribution(BaseModel):
    """Draw a category by observed frequency. ``values`` maps category -> rate;
    rates need not sum to exactly 1 (they are normalized at draw time)."""

    distribution: Literal["categorical"]
    values: dict[str, float]
    transform: str | None = None
    null_rate: float = Field(ge=0, le=1, default=0.0)

    @model_validator(mode="after")
    def _check_values(self):
        if not self.values:
            raise ValueError("categorical distribution needs at least one value")
        for k, v in self.values.items():
            if v < 0:
                raise ValueError(f"categorical rate for {k!r} must be >= 0, got {v}")
        if sum(self.values.values()) <= 0:
            raise ValueError("categorical rates must sum to > 0")
        return self


FieldDistribution = Annotated[
    NormalDistribution | UniformDistribution | BinaryDistribution | CategoricalDistribution,
    Field(discriminator="distribution"),
]


class CorrelationSpec(BaseModel):
    """Spearman rank-correlation over ``fields``, used to drive a Gaussian copula.
    ``matrix`` is square (len == len(fields)), symmetric, unit diagonal."""

    fields: list[str] = Field(min_length=1)
    matrix: list[list[float]]
    method: Literal["spearman"] = "spearman"

    @model_validator(mode="after")
    def _check_square(self):
        n = len(self.fields)
        if len(self.matrix) != n or any(len(row) != n for row in self.matrix):
            raise ValueError(f"correlation matrix must be {n}x{n} to match fields")
        return self


class TemporalProfile(BaseModel):
    day_of_week: list[float] = Field(min_length=7, max_length=7)
    hour_of_day: list[float] = Field(min_length=24, max_length=24)

    @model_validator(mode="after")
    def _check_nonneg(self):
        if any(w < 0 for w in self.day_of_week) or any(w < 0 for w in self.hour_of_day):
            raise ValueError("temporal weights must be >= 0")
        return self


class MeanStddev(BaseModel):
    mean: float
    stddev: float = Field(ge=0)


# ---------- FLW personas ----------

Archetype = Literal["rockstar", "steady", "struggling", "new_hire"]


class ImprovementArc(BaseModel):
    intervention_week: PositiveInt
    post_intervention_lift: float = Field(ge=-1, le=1)


class FlwPersona(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9_]+$")
    display_name: str | None = None
    archetype: Archetype
    accuracy_distribution: MeanStddev
    completeness_distribution: MeanStddev
    flag_rate: float = Field(ge=0, le=1)
    improvement_arc: ImprovementArc | None = None
    notes: str | None = None
    # Per-FLW overrides for cohort field distributions. The engine merges these
    # on top of ``BeneficiaryCohort.field_distributions`` before drawing a
    # visit's form_json — same field path, different distribution, only for
    # this persona. Use this when a signal should appear concentrated on a
    # single worker (e.g. gender skew that the audit "finds" on one FLW)
    # without bending the rest of the cohort.
    field_overrides: dict[str, FieldDistribution] = Field(default_factory=dict)


# ---------- Repeat groups ----------


class RepeatGroupSpec(BaseModel):
    """A CommCare repeat group — serialized as a JSON array of 0–N sub-records.

    ``count`` maps an instance-count to its rate (sampled per visit, normalized at
    draw time), so a repeat reproduces the real "how many children / measurements"
    distribution. ``field_distributions`` are keyed by child path **relative to each
    array element** (e.g. ``"weight"`` or ``"vitals.temp"``), drawn independently
    per instance. Empty ``field_distributions`` yields empty-object instances.
    """

    count: dict[int, float]
    field_distributions: dict[str, FieldDistribution] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_count(self):
        if not self.count:
            raise ValueError("repeat group count must have at least one entry")
        for k, v in self.count.items():
            if k < 0:
                raise ValueError(f"repeat count instance keys must be >= 0, got {k}")
            if v < 0:
                raise ValueError(f"repeat count rate for {k} must be >= 0, got {v}")
        if sum(self.count.values()) <= 0:
            raise ValueError("repeat count rates must sum to > 0")
        return self


# ---------- Beneficiary cohorts ----------

Progression = Literal["improvement_curve", "flat", "regression"]


class TrajectoryParams(BaseModel):
    """Per-field longitudinal model for *net-new* (synthetic) generation.

    ``trajectory``: each entity samples a latent ``intercept`` (its starting value,
    e.g. birth weight) and ``slope`` (per-x-unit change, e.g. daily gain); a visit's
    value is ``intercept + slope * x + N(0, residual_std)``, where ``x`` is the day
    offset (``x_axis="day"``) or visit index. ``progression`` on the cohort flips the
    slope's sign (regression → declining). ``autoregressive``: a smooth per-entity
    series, ``value_t = autocorr*value_{t-1} + (1-autocorr)*draw + N(0, residual_std)``.
    Mirror mode ignores these — it replays real series from the transplant pool.
    """

    model: Literal["trajectory", "autoregressive"]
    intercept: MeanStddev
    slope: MeanStddev
    residual_std: float = Field(ge=0, default=0.0)
    autocorr: float = Field(ge=0, le=1, default=0.0)
    x_axis: Literal["day", "visit_index"] = "day"


class LongitudinalSpec(BaseModel):
    """How a cohort's per-entity time series are produced.

    ``mirror``: replay real de-identified case series from ``transplant_pool`` (each
    ``{"owner", "start_date", "visits": [{"day", "values": {path: float}}]}``; a visit
    may also carry ``"review": {status, flagged, flag_reason, review_status}`` to AUTHOR
    its review outcome instead of drawing it from the persona's flag rate), with
    IQR/range-scaled jitter — reproduces visits/case, cases/FLW, timing and trajectory
    exactly. ``synthetic``: draw per-entity trajectories parametrically from ``fields``.
    """

    # "modelled": the pool holds NEW cases sampled at profile time from models of the
    # source's cases (case_model.py), replayed like any pool. "mirror" is the retired
    # mode whose pool was the real cases lightly perturbed; old manifests still carry
    # it, and provenance.replays_real_cases keeps their data from counting as generated.
    mode: Literal["modelled", "mirror", "synthetic"] = "synthetic"
    # "modelled" on a modelled pool whose numbers are modelled as well. Profiles saved on
    # 2026-10-15 replayed each real case's numbers into a "modelled" pool and carry no
    # such mark, so a "modelled" pool without it is treated as replaying real cases
    # (provenance.replays_real_cases): re-profile it.
    # "authored": a pool whose every series the caller WROTE (a demo's story -- ACE's
    # programme cascade writes one series per case from a PDD), copied from no real
    # case. It replays like any pool, in either mode (mirror keeps its per-case
    # constants overlay), and its data counts as generated. The same kind of claim as
    # "modelled": the caller's word on where the numbers came from.
    numbers: Literal["modelled", "authored"] | None = None
    # Transplant jitter as a fraction of each field's range, applied at replay time.
    jitter_frac: float = Field(ge=0, default=0.03)
    transplant_pool: list[dict[str, Any]] = Field(default_factory=list)
    fields: dict[str, TrajectoryParams] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_mode(self):
        if self.mode in ("modelled", "mirror") and not self.transplant_pool:
            raise ValueError(f"longitudinal mode {self.mode!r} requires a non-empty transplant_pool")
        return self


class RelevanceRule(BaseModel):
    """One XForm ``relevant`` condition, declared on a group base path.

    The generator samples every field independently, so mutually-exclusive
    relevance groups were BOTH populated on 100% of records — a not-held meeting
    still carried a `meeting_type`, and any payability predicate that ANDs across
    the group boundary overcounted by the entire non-occurrence rate. There is no
    read-side workaround: a pipeline field supports only one filter_path, so an
    opportunity whose rule spans a relevance group was unreproducible (#1181).
    """

    model_config = ConfigDict(extra="forbid")

    when: str
    """Dotted path of the controlling question, e.g. `form.meeting_conducted`."""
    equals: str | list[str]
    """Value (or values) of `when` that make this group relevant."""

    def is_relevant(self, controller_value) -> bool:
        expected = self.equals if isinstance(self.equals, list) else [self.equals]
        return any(str(controller_value) == str(e) for e in expected)


def entity_label(names: list[str], idx: int) -> str:
    """Entity `idx` (1-based)'s name from `names`, or "Beneficiary <idx>" when there are none."""
    if not names:
        return f"Beneficiary {idx}"
    i = max(int(idx), 1) - 1
    base = names[i % len(names)]
    rnd = i // len(names)
    return base if rnd == 0 else f"{base} ({rnd + 1})"


class BeneficiaryCohort(BaseModel):
    id: str
    size: PositiveInt
    field_distributions: dict[str, FieldDistribution]
    # Group base path -> the condition that makes it relevant, mirroring the
    # XForm's own `relevant` attribute. Everything at or under a base whose rule
    # is false is left out of the record entirely.
    relevance_groups: dict[str, RelevanceRule] = Field(default_factory=dict)
    progression: Progression
    correlation: CorrelationSpec | None = None
    # Repeat groups keyed by their array base path (e.g. "form.children"). Each emits
    # a JSON array of sub-records; scalar fields under a repeat base are not filled.
    repeat_groups: dict[str, RepeatGroupSpec] = Field(default_factory=dict)
    # Per-entity longitudinal behaviour. None → legacy i.i.d. per-visit draws.
    longitudinal: LongitudinalSpec | None = None
    # path -> form name -> share of that form's visits the source records the path on
    # (profiler._profile_presence_by_form). Mirror replay fills a field on a form only
    # at this rate, never on a form the source does not record it on.
    presence_by_form: dict[str, dict[str, float]] = Field(default_factory=dict)
    # Human names for the cohort's entities, written to each visit's `entity_name`
    # (the field Connect itself carries the case name in). Entity N (1-based) takes
    # the Nth name; past the end the list repeats with a " (2)", " (3)" suffix so
    # names stay distinct. Empty keeps the old "Beneficiary N".
    entity_names: list[str] = Field(default_factory=list)

    @field_validator("entity_names")
    @classmethod
    def _check_entity_names(cls, v: list[str]) -> list[str]:
        names = [str(n).strip() for n in v]
        if any(not n for n in names):
            raise ValueError("entity_names must not contain blank names")
        return names

    def entity_label(self, idx: int) -> str:
        """The display name of entity `idx` (1-based)."""
        return entity_label(self.entity_names, idx)


# ---------- Anomalies ----------

AnomalyType = Literal["field_outlier", "missing_visits", "duplicate_submission"]


class Anomaly(BaseModel):
    """An injected defect.

    Leaving both `week` and `weeks` unset means EVERY week, not none. It used to
    mean none: `_anomalies_at` returned [] unless one was set, so a declared
    anomaly with only `flw_ids` silently no-opped and the demo simply had no
    anomaly in it — with nothing logged (#1181).
    """

    id: str
    type: AnomalyType
    flw_ids: list[str]
    field_path: str | None = None
    week: int | None = None
    weeks: list[int] | None = None
    detection_path: str | None = None
    reviewer_visible_in: list[str] = Field(default_factory=list)


# ---------- KPI config ----------

KpiAggregation = Literal["validated_rate", "non_null_rate", "mean", "count"]


class KpiSpec(BaseModel):
    kpi: str
    field_path: str
    aggregation: KpiAggregation
    threshold_underperform: float
    threshold_target: float | None = None


# ---------- Coaching arcs ----------


class CoachingMessage(BaseModel):
    role: Literal["bot", "flw"]
    text: str
    ts: dt.datetime


class CoachingArc(BaseModel):
    flw_id: str
    week_triggered: PositiveInt
    persona: str
    target_behavior: str
    transcript: list[CoachingMessage]
    follow_up_outcome_week: PositiveInt | None = None
    # How a CLOSED arc resolved. Defaults to a satisfactory close (the historical
    # behavior). ``"suspended"`` marks an AI-flagged photo-fraud suspension — a
    # distinct SOP-breaching fate that seeds a ``closed_suspended_fraud`` task + a
    # ``completed_fail_misleading`` audit and reads BELOW on the PAR aggregate.
    # Only meaningful when ``follow_up_outcome_week`` is set.
    follow_up_outcome_action: Literal["satisfactory", "warned", "suspended"] | None = None


# ---------- Tasks ----------

TaskPriority = Literal["low", "medium", "high"]
TaskStatus = Literal["pending", "in_progress", "completed"]


class TaskSpec(BaseModel):
    flw_id: str
    title: str
    priority: TaskPriority
    status: TaskStatus
    created_week: PositiveInt
    ocs_persona: str | None = None


# ---------- Image config ----------


class ShowcaseCase(BaseModel):
    """One named demo case replaying a corpus trajectory.

    ``trajectory`` names a series in the corpus manifest (``normal_02``,
    ``slow_03``, ...). Those are real infants' real weight series, so "good
    gain" and "insufficient gain" are properties of the source data rather than
    something invented here — pick the bucket that tells the story.

    ``outcome`` is what the AI reviewer should conclude:

    ``pass``
        the entered value equals the photo's confirmed reading.
    ``fail_number``
        a readable photo of the right infant with the wrong value entered —
        the payment-integrity case the agreement reviewers exist to catch.
    ``fail_photo``
        an unusable frame. The weight is left alone; the visit fails on the
        image, not the arithmetic.
    """

    name: str = Field(min_length=1)
    trajectory: str = Field(min_length=1)
    flw: str = Field(min_length=1)
    outcome: Literal["pass", "fail_number", "fail_photo"] = "pass"
    # The weighings ``outcome`` applies to, by position: 0 is the first weighing,
    # -1 the last. Unset, every weighing. A single wrong number at the last
    # weighing is what makes a weighing hard to believe (one impossible step in
    # an otherwise believable series); a wrong number at EVERY weighing is a
    # consistent series that no growth check can tell from the truth.
    outcome_at: list[int] | None = None
    # Form answers to write at given weighings, by position as above:
    # ``{-1: {"form.danger_signs_checklist.danger_sign_positive": "yes"}}``. The
    # case is otherwise a clone of an ordinary case, so anything a coaching story
    # turns on -- skin-to-skin hours falling, a danger sign with no referral --
    # is declared here, at the app's own paths, rather than left to whatever the
    # template case happened to record.
    answers: dict[int, dict[str, Any]] = Field(default_factory=dict)


class ImageConfig(BaseModel):
    question_path: str = "form.muac_group.muac_display_group_1.muac_photo"
    # Legacy uncategorized pool — kept so existing opps with `stock_image_count`
    # alone keep working. Maps to muac_NNN.jpg / synth-muac-NNN.
    stock_image_count: PositiveInt = 15
    probability: float = Field(ge=0, le=1, default=0.85)
    # Two-pool corpus. When good_image_count is set, visits are assigned from
    # the good or bad pool based on per-FLW bad_rate; pool entries map to
    # muac_good_NNN.jpg / muac_bad_NNN.jpg and synth-muac-good-NNN /
    # synth-muac-bad-NNN. When good_image_count is None, the legacy
    # uncategorized pool above is used.
    good_image_count: PositiveInt | None = None
    bad_image_count: PositiveInt | None = None
    default_bad_rate: float = Field(ge=0, le=1, default=0.0)
    flw_bad_rates: dict[str, float] = Field(default_factory=dict)

    # ---- corpus selection -------------------------------------------------
    # Which stock corpus to draw from. Drives BOTH the blob id the image server
    # resolves (``synth-<corpus>-good-007``) and the stock filename it maps to
    # (``<corpus>_good_007.jpg``). Defaults to "muac" so every existing manifest
    # keeps its exact prior behaviour.
    corpus: str = Field(default="muac", pattern=r"^[a-z0-9][a-z0-9-]*$")
    # Substring identifying the LEAF field whose presence makes a visit eligible
    # for a photo — a visit with no measurement has nothing to photograph.
    # Defaults to the corpus name, which is right for both "muac" and "scale"
    # (KMC weight fields are named child_weight_*), and is overridable when a
    # corpus and its field disagree.
    measurement_field_match: str | None = None

    # ---- ground truth, required for any AGREEMENT reviewer -----------------
    # blob_id -> the value actually visible in that photo, e.g.
    # {"synth-scale-good-001": 1535}.
    #
    # A MUAC corpus never needed this: its bad pool is categorised by IMAGE
    # DEFECT (framing, tape_usage, equipment) and the overzoom agent judges the
    # picture alone. The scale agents do something different — they post the
    # photo together with the reading entered on the form and return match /
    # no-match — so a photo whose true value is unknown makes every verdict an
    # accident of which image happened to land on which visit. It would look
    # like a working AI review and mean nothing.
    #
    # With readings set, a GOOD-pool visit has ``reading_path`` written to the
    # photo's own value (they agree, the reviewer passes it) and a BAD-pool
    # visit is written a deliberately different value (they disagree, and the
    # reviewer has something real to catch).
    readings: dict[str, float] = Field(default_factory=dict)
    # Form path receiving that value. Required whenever ``readings`` is set.
    #
    # Accepts a LIST when one cohort spec spans opportunities whose forms name
    # the measurement differently -- KMC opp 675 writes
    # `anthropometric.child_weight` where the other ten write
    # `anthropometric.child_weight_visit`. Paths are tried in order against each
    # visit and the FIRST that holds a number wins, so the list is a set of
    # candidates, not a set of destinations: a visit is read from and written
    # back to the same path.
    #
    # Deliberately NOT resolved by field-name search, which is how eligibility
    # works. Opp 675's form carries ten leaves whose names contain "weight" --
    # including `child_weight_difference` (a ~20 g delta), `birth_weight` (a
    # constant, which would flatten every growth curve), a string label, and the
    # photo field itself. Only a human knows which one is the measurement.
    reading_path: str | list[str] | None = None
    # How far a bad-pool visit's entered value is pushed off the photo's true
    # value. Multiplicative, so it scales across birthweights.
    bad_reading_factor: float = Field(gt=0, default=1.35)
    # ---- weight-matched selection (opt-in) --------------------------------
    # When set, a photo is no longer drawn round-robin and then written over the
    # cohort's own value. Instead the pool image whose ``readings`` entry is
    # CLOSEST to the value the cohort already generated is chosen, and only if it
    # lands within this tolerance (same unit as the reading, e.g. grams).
    #
    # Round-robin plus write-back is correct for a CROSS-SECTIONAL corpus like
    # MUAC, where each visit's reading stands alone. It is wrong for a
    # LONGITUDINAL one: the KMC cohort sets ``mirror: true`` specifically to
    # reproduce a per-child weight-vs-age growth curve (#713, #734), and
    # overwriting each visit's weight with an unrelated photo's value turns that
    # curve back into noise while every count still reports success. See #1558.
    #
    # Left None, behaviour is byte-for-byte what it was, so no existing manifest
    # moves. There is deliberately no default value: how many grams still count
    # as "the same weight" is a property of the corpus and the scale's
    # granularity, not something this file can guess.
    reading_match_tolerance: float | None = Field(gt=0, default=None)
    # Of the visits a per-FLW bad rate marks as SHOULD FAIL, the share that fail
    # because the PHOTO is unusable rather than because the NUMBER is wrong.
    #
    # These are different defects and a demo usually wants both. The number case is
    # the payment-integrity one -- a good photo of the right infant with a value that
    # disagrees with it -- and it is the default because it is what the agreement
    # reviewers were built to catch. The photo case fails on the image alone and
    # leaves the cohort's own weight untouched, since a bad-pool frame has no reading
    # to match against.
    #
    # Only consulted in weight-matched mode; without a tolerance the historical
    # bad-pool round-robin applies unchanged.
    bad_photo_share: float = Field(ge=0, le=1, default=0.0)
    # ---- showcase cases (opt-in) -----------------------------------------
    # Named demo cases, each replaying one corpus trajectory end to end so a
    # person can OPEN that case and walk its photos.
    #
    # The probabilistic knobs above spread images across a cohort, which is the
    # right shape for "does the audit find anything" and useless for "show me
    # the faltering-growth case": a spread contains no case you can name, and
    # mirror mode names its entities `Beneficiary 47`. A showcase case is
    # designated instead — searchable name, a REAL corpus infant replayed so
    # every visit has a photo whose confirmed reading IS that visit's weight,
    # and a declared outcome for the reviewer to reach.
    #
    # Pair with `probability: 0.0` to photograph ONLY these and leave the rest
    # of the cohort untouched.
    showcase: list[ShowcaseCase] = Field(default_factory=list)
    # Where the showcase cases sit in the timeline. Unset, each case starts on the
    # timeline's first day, which puts every photographed visit in the data's
    # first month. A report dated at the END of the data then sees no recent
    # weighing on any of them: a case state needs one within 30 days of the
    # report date, so the photo cases had no Coach button and no picture of
    # their own (programme 10121, report as of 2026-10-11, cases dated Apr-May).
    #
    # ``end`` puts each case's LAST weighing on the opportunity's last day (the
    # timeline's end_date), with its other visits running back from there at
    # the usual spacing, so the photo cases are as recent as the data is after
    # every regeneration and a report run on the latest data finds each one in
    # its coaching situation. A date pins the last weighing to that day instead
    # (or to end_date, if the data stops sooner) -- for a demo tied to a report
    # with a fixed date. Never starts before the timeline.
    showcase_last_visit_on: dt.date | Literal["end"] | None = None

    @model_validator(mode="after")
    def _check_readings(self):
        # The CORPUS is the authority on what each of its photos shows, so a config
        # that names a ground-truth corpus does not restate those numbers -- it gets
        # them. Left unwired, every caller had to inline the whole reading table by
        # hand, and forgetting to was silent: `reading_match_tolerance` refused to
        # validate, and without one the weight-matched path simply never engaged and
        # the cohort generated zero paired photos while every count reported success.
        # Explicit-first, so a caller can still override the corpus for a test.
        if not self.readings and self.reading_path and cm.requires_ground_truth(self.corpus):
            self.readings = cm.readings_for(self.corpus)
        if self.readings and not self.reading_path:
            raise ValueError("image_config.readings requires reading_path (where to write the value)")
        # A tolerance with nothing to match against is a silent no-op: selection
        # would fall straight back to round-robin and the manifest would look as
        # though it had opted into curve preservation. Same reasoning as the
        # readings/reading_path pair above -- fail at config time, not in a
        # dashboard a week later.
        if self.reading_match_tolerance is not None and not self.readings:
            raise ValueError(
                "image_config.reading_match_tolerance requires readings (the per-blob ground truth to match against)"
            )
        return self

    @property
    def field_match(self) -> str:
        return (self.measurement_field_match or self.corpus).lower()

    @property
    def reading_paths(self) -> list[str]:
        """``reading_path`` normalised to a list, empty when unset."""
        if not self.reading_path:
            return []
        if isinstance(self.reading_path, str):
            return [self.reading_path]
        return list(self.reading_path)


# ---------- Timeline ----------


class Timeline(BaseModel):
    start_date: dt.date
    end_date: dt.date
    weeks: PositiveInt
    visit_cadence_per_week_per_flw: MeanStddev
    weekly_volume_multipliers: list[float] | None = None

    @model_validator(mode="after")
    def _check_dates(self):
        if self.end_date <= self.start_date:
            raise ValueError("end_date must be after start_date")
        span_days = (self.end_date - self.start_date).days
        expected_weeks = round(span_days / 7)
        if abs(self.weeks - expected_weeks) > 1:
            raise ValueError(
                f"weeks={self.weeks} is inconsistent with date range " f"({span_days} days = ~{expected_weeks} weeks)"
            )
        return self

    @model_validator(mode="after")
    def _check_weekly_multipliers(self):
        if self.weekly_volume_multipliers is not None:
            if len(self.weekly_volume_multipliers) != self.weeks:
                raise ValueError("weekly_volume_multipliers length must equal weeks")
            if any(m < 0 for m in self.weekly_volume_multipliers):
                raise ValueError("weekly_volume_multipliers must be >= 0")
        return self


# ---------- Geography (visit GPS placement) ----------


class Geography(BaseModel):
    """Spread synthetic visit GPS across a real area so the service-delivery
    overlay renders points 'on the ground' instead of blank locations.

    Households are placed in a handful of settlement clusters inside ``polygon``;
    each beneficiary keeps a fixed household location, so repeat visits to the
    same beneficiary stack at the same point (realistic, appropriately spaced).
    The placement is deterministic given the manifest ``random_seed``.
    """

    # GeoJSON geometry (Polygon or MultiPolygon), coordinates in [lon, lat].
    polygon: dict[str, Any] | None = None
    # A clone's alternative to a polygon (profiler._profile_geography): each worker
    # persona's own point, [lon, lat], already moved off the source's map. A
    # worker's households cluster around their point, so the clone keeps the
    # programme's spread without carrying any real household.
    persona_centers: dict[str, list[float]] = Field(default_factory=dict)
    # A transplant's places (labs/synthetic/transplant.py): named target areas as GeoJSON
    # geometries, and the area each worker persona works in. A household of a worker
    # with an area is kept inside that area's outline.
    areas: dict[str, dict[str, Any]] = Field(default_factory=dict)
    persona_areas: dict[str, str] = Field(default_factory=dict)
    # Each worker visits only their own households (the i.i.d. path; a modelled pool
    # already ties every case to its owner). Off keeps every older manifest's draws.
    households_follow_workers: bool = False
    # How many settlement clusters to scatter households across the polygon.
    settlements: PositiveInt = 6
    # Village radius (km) — households are gaussian-offset from a settlement center.
    settlement_spread_km: float = Field(gt=0, default=1.2)
    # Reported GPS altitude (m) and accuracy (m) ranges for the packed location string.
    altitude_m: MeanStddev = Field(default_factory=lambda: MeanStddev(mean=480.0, stddev=15.0))
    accuracy_m_min: float = Field(ge=0, default=4.0)
    accuracy_m_max: float = Field(ge=0, default=12.0)

    @model_validator(mode="after")
    def _check_polygon(self):
        if self.polygon is None:
            if not self.persona_centers:
                raise ValueError("geography needs a polygon or persona_centers")
            for persona, point in self.persona_centers.items():
                if len(point) != 2 or not (-180 <= point[0] <= 180 and -90 <= point[1] <= 90):
                    raise ValueError(f"geography.persona_centers[{persona!r}] must be [lon, lat]")
            for persona, area in self.persona_areas.items():
                if area not in self.areas:
                    raise ValueError(f"geography.persona_areas[{persona!r}] names no area in geography.areas")
            if self.accuracy_m_max < self.accuracy_m_min:
                raise ValueError("geography.accuracy_m_max must be >= accuracy_m_min")
            return self
        gtype = self.polygon.get("type") if isinstance(self.polygon, dict) else None
        if gtype not in ("Polygon", "MultiPolygon"):
            raise ValueError("geography.polygon must be a GeoJSON Polygon or MultiPolygon geometry")
        if not self.polygon.get("coordinates"):
            raise ValueError("geography.polygon is missing coordinates")
        if self.accuracy_m_max < self.accuracy_m_min:
            raise ValueError("geography.accuracy_m_max must be >= accuracy_m_min")
        return self


# ---------- Form flow (one visit per form, following the app's case flow) ----------


class DayRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: NonNegativeInt
    max: NonNegativeInt

    @model_validator(mode="after")
    def _check_order(self):
        if self.min > self.max:
            raise ValueError(f"day range min ({self.min}) > max ({self.max})")
        return self


# Answer path -> value (or values) the beneficiary's latest answer there must equal.
Condition = dict[str, str | list[str]]


class DeliverUnitRef(BaseModel):
    """A Connect deliver unit, by any of what Connect knows it by. The opportunity's own
    ``deliver_units`` fill in the rest; an ``id`` given here is used as it stands."""

    model_config = ConfigDict(extra="forbid")

    id: PositiveInt | None = None
    slug: str | None = None  # the <deliver id="..."> of the form's Connect block
    name: str | None = None

    @model_validator(mode="after")
    def _check_any(self):
        if self.id is None and not self.slug and not self.name:
            raise ValueError("a deliver_unit needs an id, slug or name")
        return self


class ConditionalAnswer(BaseModel):
    """``value`` at ``path`` on ``share`` of the eligible beneficiaries' visits of this form.

    Eligible: every ``when`` condition holds on the beneficiary's answers so far (this
    visit's included). Whether a beneficiary is one of the ``share`` is drawn once, at
    their first eligible visit. No other visit carries ``value`` at ``path``: there the
    answer is ``otherwise``, or, without one, whatever the field draws unless that is
    ``value``, in which case the field is left blank.
    """

    model_config = ConfigDict(extra="forbid")

    path: str
    value: str
    share: float = Field(ge=0, le=1)
    when: Condition = Field(default_factory=dict)
    at_most_once: bool = True
    otherwise: str | None = None


class FormSpec(BaseModel):
    """One form of the app, and when a beneficiary gets a visit of it."""

    model_config = ConfigDict(extra="forbid")

    # The form's name in the app (a submission's form.@name). The app structure
    # supplies its questions and xmlns; ``xmlns`` here picks the form out instead.
    name: str = Field(min_length=1)
    xmlns: str | None = None
    # registration: opens a beneficiary, once each. followup: a later visit to one.
    # survey: not about a beneficiary at all -- ``per_week`` per worker.
    role: Literal["registration", "followup", "survey"] = "followup"
    # The Connect deliver unit a visit of this form is paid under: its id, its slug or
    # name, or the three spelled out. None: Connect does not pay for this form.
    deliver_unit: PositiveInt | str | DeliverUnitRef | None = None
    # Forms the beneficiary must already have had; a followup's default is registration.
    after: list[str] = Field(default_factory=list)
    when: Condition = Field(default_factory=dict)
    share: float = Field(ge=0, le=1, default=1.0)
    delay_days: DayRange = Field(default_factory=lambda: DayRange(min=7, max=21))
    count: PositiveInt = 1
    interval_days: DayRange = Field(default_factory=lambda: DayRange(min=7, max=14))
    per_week: float = Field(ge=0, default=1.0)
    # Question paths this form records beyond the app structure's (or in place of it,
    # when the opportunity has none): the cohort's distributions at these paths fill here.
    fields: list[str] = Field(default_factory=list)
    field_distributions: dict[str, FieldDistribution] = Field(default_factory=dict)
    answers: list[ConditionalAnswer] = Field(default_factory=list)


class FormFlow(BaseModel):
    """Generate one visit per form, beneficiary by beneficiary, instead of a stream of
    visits that each fill every form's questions (connect-labs#2620).

    Each of the cohort's ``size`` beneficiaries is registered once by one worker, on
    one of that worker's working days, and keeps one ``entity_id`` through every
    visit after. A visit carries its form's name and xmlns, only that form's
    questions, and -- on a paid form -- the deliver unit and the Connect
    <deliver> block it is paid under.
    """

    model_config = ConfigDict(extra="forbid")

    forms: list[FormSpec] = Field(min_length=1)
    # Registrations fall in the first N weeks; None spreads them across the timeline.
    registration_weeks: PositiveInt | None = None

    @model_validator(mode="after")
    def _check_flow(self):
        names = [f.name for f in self.forms]
        duplicate = {n for n in names if names.count(n) > 1}
        if duplicate:
            raise ValueError(f"form_flow names a form more than once: {sorted(duplicate)}")
        registrations = [f.name for f in self.forms if f.role == "registration"]
        if len(registrations) > 1:
            raise ValueError(f"form_flow has more than one registration form: {registrations}")
        if any(f.role == "followup" for f in self.forms) and not registrations:
            raise ValueError("form_flow has follow-up forms but no registration form to open a beneficiary")
        roles = {f.name: f.role for f in self.forms}
        for f in self.forms:
            for prior in f.after:
                if prior not in roles:
                    raise ValueError(f"form {f.name!r} comes after unknown form {prior!r}")
                if roles[prior] == "survey" or f.role != "followup":
                    raise ValueError(f"only a follow-up can come after another form ({f.name!r} after {prior!r})")
        self.ordered()  # raises on a cycle
        return self

    def prior_forms(self, form: FormSpec) -> list[str]:
        if form.role != "followup":
            return []
        return form.after or [f.name for f in self.forms if f.role == "registration"]

    def ordered(self) -> list[FormSpec]:
        """Beneficiary forms, every form after the forms it comes after."""
        pending = [f for f in self.forms if f.role != "survey"]
        done: list[FormSpec] = []
        while pending:
            ready = [f for f in pending if all(p in {d.name for d in done} for p in self.prior_forms(f))]
            if not ready:
                raise ValueError(f"form_flow's `after` has a cycle among {[f.name for f in pending]}")
            done.extend(ready)
            pending = [f for f in pending if f not in ready]
        return done


# ---------- Top-level manifest ----------


class Manifest(BaseModel):
    opportunity_id: PositiveInt
    opportunity_name: str
    random_seed: NonNegativeInt
    timeline: Timeline
    flw_personas: list[FlwPersona] = Field(min_length=1)
    beneficiary_cohorts: list[BeneficiaryCohort] = Field(min_length=1)
    anomalies: list[Anomaly] = Field(default_factory=list)
    kpi_config: list[KpiSpec] = Field(min_length=1)
    coaching_arcs: list[CoachingArc] = Field(default_factory=list)
    tasks: list[TaskSpec] = Field(default_factory=list)
    image_config: ImageConfig | None = None
    # Invented mother and baby names written at the app's name questions, keyed by
    # case id (person_names.py). A replay-time CHOICE layered on like image_config.
    person_names: PersonNamesConfig | None = None
    # Optional: place visit GPS across a real area (renders on the delivery overlay).
    geography: Geography | None = None
    temporal: TemporalProfile | None = None
    flag_reason_distribution: dict[str, float] = Field(default_factory=dict)
    # Share of otherwise-approved visits relabelled `over_limit` (made after a claim limit
    # was reached: valid data, not paid). Per-opportunity, because whether a programme hits
    # its cap at all is a property of that programme: many never do, hence a 0.0 default.
    # Capped at 0.5 rather than 1.0: over_limit is an edge condition, and a manifest
    # asking for a majority of visits to be over-cap is a typo, not a scenario.
    over_limit_rate: float = Field(ge=0, le=0.5, default=0.0)
    # The source's own status mix, for flagged and for unflagged visits:
    # {"flagged": {status: share}, "unflagged": {...}} (profiler.profile_status_by_flag).
    # When present it decides a visit's status in place of the fixed rules in
    # status.decide_visit_status. Connect flags a visit and still approves it: at KMC
    # EHA 98% of flagged visits were approved or over the cap, where the fixed rule
    # made them 60% pending and 40% rejected -- 17% of the clone's visits left out of
    # every report that counts valid visits.
    status_by_flag: dict[
        Literal["flagged", "unflagged"], dict[Literal["approved", "pending", "rejected", "over_limit"], float]
    ] = Field(default_factory=dict)
    # One visit per form, following the app's case flow (FormFlow). None keeps the
    # one-stream-of-visits generator every manifest before connect-labs#2620 used.
    form_flow: FormFlow | None = None

    @classmethod
    def from_yaml(cls, source: str | bytes) -> Manifest:
        try:
            data = yaml.load(source, Loader=YAML_LOADER)  # noqa: S506 -- a safe loader
        except yaml.YAMLError as exc:
            raise ManifestValidationError(f"YAML parse error: {exc}") from exc
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: Any) -> Manifest:
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise ManifestValidationError(str(exc)) from exc

    @model_validator(mode="after")
    def _check_references(self):
        flw_ids = {p.id for p in self.flw_personas}
        for arc in self.coaching_arcs:
            if arc.flw_id not in flw_ids:
                raise ValueError(f"coaching_arc references unknown flw_id={arc.flw_id}")
        for anomaly in self.anomalies:
            unknown = set(anomaly.flw_ids) - flw_ids
            if unknown:
                raise ValueError(f"anomaly {anomaly.id} references unknown flw_ids={unknown}")
        for task in self.tasks:
            if task.flw_id not in flw_ids:
                raise ValueError(f"task references unknown flw_id={task.flw_id}")
        longitudinal = self.beneficiary_cohorts[0].longitudinal
        if self.form_flow is not None and longitudinal is not None and longitudinal.mode != "synthetic":
            # A replayed pool already carries each real visit's own form; there is no
            # flow to invent on top of it.
            raise ValueError(f"form_flow cannot be combined with a {longitudinal.mode!r} longitudinal pool")
        return self
