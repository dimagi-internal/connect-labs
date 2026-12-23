"""Transplant: the same programme, a new app, a new place.

A clone (``clone_from_prod``) replays a real opportunity in its own app and near its own
map. A TRANSPLANT keeps what was MEASURED from the real opportunity (its per-question
answer distributions, its workers' personas, its timing) and changes three things that
are CHOICES, declared in the cohort spec's ``transplant`` block:

* **the app**: the generated visits fill a different (mutated) app's questions. Every
  measured question is matched to the target app by path. Same path: carried. Changed
  options, renamed or re-weighted: declared in ``field_map``, with a note. A new
  question: an ``authored`` distribution, with a note saying where its figures come
  from. A question the target app no longer has: dropped. A target question nobody
  measured or authored is left blank, never invented.
* **the places**: each clone is generated into named target areas (a geometry, an admin
  area, a targeting submission's areas or a microplan's work areas). Every worker is
  assigned to one area; each worker's households sit inside it.
* **the size**: how many beneficiaries, how many workers, how many days from which date,
  and the most visits a worker makes in a day. The volume follows from these; the
  distributions are still the measured ones.

Each clone gets a provenance record (``TransplantReport``): its source, when it was
measured, which fields were measured, remapped, authored, dropped or left blank, the
target app and the target places, and a fidelity and coverage check. The record is
written beside the fixtures in Drive, onto the programme's ``synthetic`` settings and
into the opportunity's description, so a reader of the clone can tell measured from
authored.

This module is pure: no database, no network. ``transplant_build`` runs it in a job;
``transplant_resolve`` turns the spec's references (an HQ app, an admin area...) into
the app structure and geometries it needs, as the person who asked.
"""

from __future__ import annotations

import datetime as dt
import math
import random
from collections import defaultdict
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError, model_validator

from .generator.fixtures.manifest import (
    CategoricalDistribution,
    FieldDistribution,
    Geography,
    Manifest,
    MeanStddev,
    Timeline,
)
from .generator.fixtures.schema_loader import FormSchema, parse_form_schema_from_app_json
from .generator.fixtures.timeline import _ARCHETYPE_MULTIPLIER

#: What every transplanted clone's name carries, so nobody mistakes it for a real programme.
SIMULATED = "(simulated)"


# ---------------------------------------------------------------------------
# The spec: a cohort spec's ``transplant`` block.
# ---------------------------------------------------------------------------


class FieldMapEntry(BaseModel):
    """One measured question the target app changed, and how its answers carry over."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source: str = Field(alias="from")  # the source app's path, e.g. form.vaccines.given
    target: str | None = Field(default=None, alias="to")  # the target app's path (default: the same)
    # Source option -> target option. Several source options may fold into one target
    # option; their shares add up. A source option left out keeps its own value if the
    # target app still offers it, and is refused if it does not.
    options: dict[str, str] = Field(default_factory=dict)
    # Target option -> share, declared outright. Replaces the measured shares: the field
    # then counts as AUTHORED shares on a measured question ("reweighted").
    weights: dict[str, float] | None = None
    note: str = Field(min_length=3)  # why: e.g. "Somalia WHO 2025 schedule replaces the Nigerian one"

    @property
    def to(self) -> str:
        return self.target or self.source


class AuthoredField(BaseModel):
    """A question nobody measured (new in the target app), with figures someone chose."""

    model_config = ConfigDict(extra="forbid")

    distribution: FieldDistribution
    note: str = Field(min_length=3)  # where the figures come from (cite a source, or say "assumption")


class AreaSpec(BaseModel):
    """One target area. Name exactly one of geometry, admin_area, targeting, microplan."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    # A GeoJSON Polygon or MultiPolygon, [lon, lat].
    geometry: dict[str, Any] | None = None
    # An admin area: {country, level, name}, or a row from solicitation_area_search passed unchanged.
    admin_area: dict[str, Any] | None = None
    # A targeting submission's areas: {org, programme?, synthetic?, areas?: [names], works_here_only?: true}.
    targeting: dict[str, Any] | None = None
    # A microplan's work areas: {program_id, plan_id, sample_type?: "primary"}. Each work area becomes
    # an area of its own, and workers are spread across them.
    microplan: dict[str, Any] | None = None
    # How many of the clone's workers work here. Either every area of a clone says, or none does
    # (then workers are spread evenly).
    workers: PositiveInt | None = None

    @model_validator(mode="after")
    def _one_kind(self):
        given = [k for k in ("geometry", "admin_area", "targeting", "microplan") if getattr(self, k)]
        if len(given) != 1:
            raise ValueError(f"an area names exactly one of geometry, admin_area, targeting, microplan (got {given})")
        if self.geometry is not None:
            if self.geometry.get("type") not in ("Polygon", "MultiPolygon"):
                raise ValueError("an area's geometry is a GeoJSON Polygon or MultiPolygon")
            if not self.name:
                raise ValueError("an area given as a geometry needs a name")
        return self


class CampaignSize(BaseModel):
    """The declared size of one clone. Distributions stay measured; these are choices."""

    model_config = ConfigDict(extra="forbid")

    beneficiaries: PositiveInt  # e.g. 5000 under-fives
    workers: PositiveInt
    start_date: dt.date
    days: PositiveInt = 7  # whole weeks
    # The most visits a worker makes in one day (e.g. a programme's "max 10 paid visits a day").
    max_visits_per_worker_day: PositiveInt | None = None

    @model_validator(mode="after")
    def _whole_weeks(self):
        if self.days % 7:
            raise ValueError("size.days is a whole number of weeks (7, 14, ...)")
        return self


class TransplantClone(BaseModel):
    """One clone to make: usually one partner, in its own areas."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=3)  # the opportunity's name; "(simulated)" is added if missing
    # The real opportunity whose measurements this clone uses (one of the spec's opportunity_ids).
    # Default: the spec's first.
    source_opportunity_id: int | None = None
    areas: list[AreaSpec] = Field(min_length=1)
    size: CampaignSize | None = None
    # A pool in generator/fixtures/person_names.LOCALES for invented child names (e.g. "so").
    person_names_locale: str | None = None
    # What happens around the round of visits: training, a second pass, stock-outs, pay
    # (campaign_steps.CampaignSteps). Checked by parse_spec.
    steps: dict[str, Any] | None = None

    @property
    def label(self) -> str:
        return self.name if SIMULATED in self.name.lower() else f"{self.name} {SIMULATED}"


class TargetApp(BaseModel):
    """The (mutated) app the clones fill. Either an HQ app, or a Connect opportunity's deliver app."""

    model_config = ConfigDict(extra="forbid")

    domain: str | None = None
    app_id: str | None = None
    # The released version the simulation is meant to match; labs checks the app has it and says
    # when the app has moved on since.
    version: int | None = None
    opportunity_id: int | None = None
    # A copy of the app labs keeps in Drive: set by labs when a caller supplies the app's JSON
    # (synthetic_clone_opp target_app_json), so a regeneration reads the same app. domain,
    # app_id and version then only label it.
    drive_file_id: str | None = None

    @model_validator(mode="after")
    def _one_source(self):
        hq = bool(self.domain and self.app_id)
        opp = self.opportunity_id is not None
        if hq and opp:
            raise ValueError("target_app names either {domain, app_id} (an HQ app) or {opportunity_id}, not both")
        if not (hq or opp or self.drive_file_id):
            raise ValueError(
                "target_app names {domain, app_id} (an HQ app) or {opportunity_id} (a Connect opportunity)"
            )
        return self


class PersonNamePaths(BaseModel):
    model_config = ConfigDict(extra="forbid")

    child: list[str] = Field(default_factory=list)
    mother: list[str] = Field(default_factory=list)
    sex: list[str] = Field(default_factory=list)


class TransplantSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_app: TargetApp
    clones: list[TransplantClone] = Field(min_length=1)
    field_map: list[FieldMapEntry] = Field(default_factory=list)
    authored: dict[str, AuthoredField] = Field(default_factory=dict)
    # A measured question whose options the target app changed, without a field_map entry:
    # "error" refuses the build and lists them (the default: a change is declared, not guessed);
    # "trim" drops the options the target app no longer offers and renormalises.
    undeclared_option_changes: Literal["error", "trim"] = "error"
    person_names: PersonNamePaths | None = None

    @model_validator(mode="after")
    def _unique(self):
        names = [c.label for c in self.clones]
        if len(set(names)) != len(names):
            raise ValueError("every transplant clone needs its own name")
        sources = [e.source for e in self.field_map]
        if len(set(sources)) != len(sources):
            raise ValueError("field_map names a source path twice")
        return self


def parse_spec(data: dict, *, opportunity_ids: list[int] | None = None) -> TransplantSpec:
    """The ``transplant`` block, checked. Raises ValueError for the person."""
    try:
        spec = TransplantSpec.model_validate(data or {})
    except ValidationError as exc:
        raise ValueError(f"transplant: {exc}") from None
    if opportunity_ids is not None:
        for clone in spec.clones:
            if clone.source_opportunity_id is not None and clone.source_opportunity_id not in opportunity_ids:
                raise ValueError(
                    f"transplant clone {clone.name!r} names source {clone.source_opportunity_id}, "
                    "which is not one of the spec's opportunity_ids"
                )
    if spec.clones:
        from .campaign_steps import parse_steps
        from .generator.fixtures.person_names import LOCALES

        for clone in spec.clones:
            try:
                parse_steps(clone.steps)
            except ValueError as exc:
                raise ValueError(f"transplant clone {clone.name!r}: {exc}") from None

        for clone in spec.clones:
            if clone.person_names_locale and clone.person_names_locale not in LOCALES:
                raise ValueError(
                    f"transplant clone {clone.name!r}: person_names_locale {clone.person_names_locale!r} "
                    f"is not one of {', '.join(LOCALES)}"
                )
    return spec


# ---------------------------------------------------------------------------
# Applying it to one measured manifest.
# ---------------------------------------------------------------------------


class TransplantError(ValueError):
    """The transplant cannot be built as declared. Its message lists every problem."""


def _choices_ok(value: str, choices: set[str], multiselect: bool) -> bool:
    if multiselect:
        return all(tok in choices for tok in str(value).split())
    return str(value) in choices


def _map_value(value: str, options: dict[str, str], multiselect: bool) -> str:
    if multiselect:
        toks = [options.get(tok, tok) for tok in str(value).split()]
        return " ".join(dict.fromkeys(toks))
    return options.get(str(value), str(value))


def _point_in(geom, rng: random.Random):
    from shapely.geometry import Point

    minx, miny, maxx, maxy = geom.bounds
    for _ in range(5000):
        p = Point(rng.uniform(minx, maxx), rng.uniform(miny, maxy))
        if geom.contains(p):
            return p
    return geom.representative_point()


def _assign_workers(areas: list[dict], workers: int) -> list[int]:
    """How many workers each resolved area gets (declared counts, else an even spread)."""
    declared = [a.get("workers") for a in areas]
    if all(d for d in declared):
        if sum(declared) != workers:
            raise TransplantError(
                f"the areas' workers add up to {sum(declared)}, but size.workers is {workers}: make them agree"
            )
        return [int(d) for d in declared]
    if any(declared):
        raise TransplantError("either every area of a clone says how many workers it gets, or none does")
    base, extra = divmod(workers, len(areas))
    return [base + (1 if i < extra else 0) for i in range(len(areas))]


def apply_transplant(
    manifest: Manifest,
    *,
    spec: TransplantSpec,
    clone: TransplantClone,
    clone_index: int,
    source_app_structure: dict,
    target_app_structure: dict,
    areas: list[dict],
) -> tuple[Manifest, FormSchema, dict]:
    """The measured ``manifest`` rebuilt for the target app, places and size, with its report.

    ``areas`` are the clone's resolved areas: ``{name, geometry, source, workers?}`` each.
    Returns ``(manifest, target_schema, report)``: the schema holds only the target app's
    questions that have a distribution, so a question nobody measured or authored is blank.
    """
    from shapely.geometry import shape

    cohort = manifest.beneficiary_cohorts[0]
    if cohort.longitudinal is not None and cohort.longitudinal.mode != "synthetic":
        raise TransplantError(
            "a transplant replays no case timelines (each real case belongs to the source app and place): "
            "build it with case_timelines: false"
        )
    problems: list[str] = []
    src_schema = parse_form_schema_from_app_json(source_app_structure or {})
    tgt_schema = parse_form_schema_from_app_json(target_app_structure or {})
    if not tgt_schema.questions:
        raise TransplantError("the target app has no deliver forms with questions")
    tgt = tgt_schema.by_path()
    src_paths = set(src_schema.by_path())
    declared = {e.source: e for e in spec.field_map}

    carried: list[str] = []
    trimmed: list[dict] = []
    remapped: list[dict] = []
    reweighted: list[dict] = []
    dropped: list[str] = []
    rename: dict[str, str] = {}  # source path -> target path, for every field kept
    changed_meaning: set[str] = set()  # target paths whose answers no longer mean what was measured
    new_dists: dict[str, Any] = {}

    for path, dist in cohort.field_distributions.items():
        entry = declared.get(path)
        if entry is not None:
            q = tgt.get(entry.to)
            if q is None:
                problems.append(f"field_map: {entry.to!r} (from {path!r}) is not a question in the target app")
                continue
            multi = q.kind == "multiselect"
            if entry.weights is not None:
                bad = [o for o in entry.weights if q.choices and not _choices_ok(o, set(q.choices), multi)]
                if bad:
                    problems.append(f"field_map {path!r}: weights name options the target app lacks: {bad}")
                    continue
                new_dists[entry.to] = CategoricalDistribution(
                    distribution="categorical",
                    values=dict(entry.weights),
                    null_rate=getattr(dist, "null_rate", 0.0),
                )
                reweighted.append({"from": path, "to": entry.to, "note": entry.note})
                changed_meaning.add(entry.to)
            elif isinstance(dist, CategoricalDistribution):
                values: dict[str, float] = defaultdict(float)
                for opt, share in dist.values.items():
                    values[_map_value(opt, entry.options, multi)] += share
                bad = [o for o in values if q.choices and not _choices_ok(o, set(q.choices), multi)]
                if bad:
                    problems.append(
                        f"field_map {path!r} -> {entry.to!r}: measured options {bad} have no target option; "
                        "map them in `options` or declare `weights`"
                    )
                    continue
                new_dists[entry.to] = dist.model_copy(update={"values": dict(values)})
                remapped.append({"from": path, "to": entry.to, "options": entry.options, "note": entry.note})
                if entry.options:
                    changed_meaning.add(entry.to)
            else:
                new_dists[entry.to] = dist
                remapped.append({"from": path, "to": entry.to, "note": entry.note})
            rename[path] = entry.to
            continue

        q = tgt.get(path)
        if q is None:
            dropped.append(path)
            continue
        if isinstance(dist, CategoricalDistribution) and q.kind in ("select", "multiselect") and q.choices:
            multi = q.kind == "multiselect"
            choices = set(q.choices)
            missing = [o for o in dist.values if not _choices_ok(o, choices, multi)]
            if missing:
                if spec.undeclared_option_changes == "error":
                    problems.append(
                        f"{path!r}: the target app no longer offers measured options {missing} -- declare the "
                        "change in field_map (options or weights), or set undeclared_option_changes: trim"
                    )
                    continue
                kept = {o: s for o, s in dist.values.items() if o not in missing}
                if not kept:
                    dropped.append(path)
                    continue
                new_dists[path] = dist.model_copy(update={"values": kept})
                trimmed.append({"path": path, "removed_options": missing})
                rename[path] = path
                continue
        new_dists[path] = dist
        carried.append(path)
        rename[path] = path

    for path in declared:
        if path not in cohort.field_distributions:
            problems.append(
                f"field_map names {path!r}, which the source opportunity never recorded (nothing to remap)"
            )

    authored: list[dict] = []
    for path, field in spec.authored.items():
        if path not in tgt:
            problems.append(f"authored: {path!r} is not a question in the target app")
            continue
        if path in new_dists:
            problems.append(
                f"authored: {path!r} was measured in the source; to change its shares use field_map weights"
            )
            continue
        new_dists[path] = field.distribution
        authored.append({"path": path, "note": field.note})

    if problems:
        raise TransplantError("The transplant cannot be built as declared:\n- " + "\n- ".join(problems))

    # Target questions a person answers that nobody measured or authored: left blank.
    not_simulated = sorted(
        q.json_path
        for q in tgt_schema.questions
        if q.json_path not in new_dists and not q.calculated and q.kind not in ("image",)
    )

    # Relevance, correlation, overrides and repeat groups follow their paths, or are dropped.
    relevance = {}
    dropped_structure: dict[str, list[str]] = defaultdict(list)
    tgt_prefixes = {p.rsplit(".", i)[0] for p in tgt for i in range(1, p.count(".") + 1)}
    for base, rule in cohort.relevance_groups.items():
        when = rename.get(rule.when)
        if base in tgt_prefixes and when and when not in changed_meaning:
            relevance[base] = rule.model_copy(update={"when": when})
        else:
            dropped_structure["relevance_groups"].append(base)
    correlation = None
    if cohort.correlation is not None:
        fields = [rename.get(f) for f in cohort.correlation.fields]
        if all(fields) and not any(f in changed_meaning for f in fields):
            correlation = cohort.correlation.model_copy(update={"fields": fields})
        else:
            dropped_structure["correlation"].append(", ".join(cohort.correlation.fields))
    repeat_groups = {}
    for base, rg in cohort.repeat_groups.items():
        if base in tgt_prefixes:
            repeat_groups[base] = rg
        else:
            dropped_structure["repeat_groups"].append(base)

    # --- workers and size ----------------------------------------------------------
    seed = (manifest.random_seed * 1_000_003 + 7919 * (clone_index + 1)) % (2**31)
    rng = random.Random(seed)
    size = clone.size
    source_personas = list(manifest.flw_personas)
    if size is not None:
        if size.workers <= len(source_personas):
            picked = rng.sample(source_personas, size.workers)
        else:
            picked = [source_personas[i % len(source_personas)] for i in range(size.workers)]
            rng.shuffle(picked)
    else:
        picked = source_personas
    personas = []
    for i, p in enumerate(picked, start=1):
        overrides = {
            rename[k]: v for k, v in p.field_overrides.items() if k in rename and rename[k] not in changed_meaning
        }
        personas.append(
            p.model_copy(
                update={"id": f"flw_{i:03d}", "display_name": None, "notes": None, "field_overrides": overrides}
            )
        )
    for kind in ("anomalies", "coaching_arcs", "tasks"):
        items = getattr(manifest, kind)
        if items:
            dropped_structure[kind].append(f"{len(items)} (they name the source's workers)")

    timeline = manifest.timeline
    temporal = manifest.temporal
    worked_weekdays = 7
    if temporal and temporal.day_of_week and sum(temporal.day_of_week) > 0:
        worked_weekdays = sum(1 for w in temporal.day_of_week if w > 0)
    if size is not None:
        weeks = size.days // 7
        if size.max_visits_per_worker_day:
            capacity = size.workers * weeks * worked_weekdays * size.max_visits_per_worker_day
            if size.beneficiaries > capacity:
                need = math.ceil(size.beneficiaries / (weeks * worked_weekdays * size.max_visits_per_worker_day))
                raise TransplantError(
                    f"{size.beneficiaries} visits in {size.days} days at most {size.max_visits_per_worker_day} a "
                    f"worker a day (the source works {worked_weekdays} days a week) needs at least {need} workers; "
                    f"size.workers is {size.workers}"
                )
        mult = sum(_ARCHETYPE_MULTIPLIER.get(p.archetype, 1.0) for p in personas)
        src = timeline.visit_cadence_per_week_per_flw
        cv = (src.stddev / src.mean) if src.mean > 0 else 0.2
        mean = size.beneficiaries / (weeks * mult)
        timeline = Timeline(
            start_date=size.start_date,
            end_date=size.start_date + dt.timedelta(days=size.days),
            weeks=weeks,
            visit_cadence_per_week_per_flw=MeanStddev(mean=mean, stddev=max(0.0, mean * min(cv, 0.5))),
        )

    # --- places --------------------------------------------------------------------
    counts = _assign_workers(areas, len(personas))
    centers: dict[str, list[float]] = {}
    persona_areas: dict[str, str] = {}
    area_geoms: dict[str, dict] = {}
    geography_report = []
    it = iter(personas)
    for area, n in zip(areas, counts, strict=True):
        name = area["name"]
        area_geoms[name] = area["geometry"]
        geom = shape(area["geometry"])
        ids = []
        for _ in range(n):
            p = next(it)
            pt = _point_in(geom, rng)
            centers[p.id] = [round(pt.x, 6), round(pt.y, 6)]
            persona_areas[p.id] = name
            ids.append(p.id)
        geography_report.append({"area": name, "source": area.get("source"), "workers": n, "worker_ids": ids})
    old_geo = manifest.geography
    geography = Geography(
        persona_centers=centers,
        areas=area_geoms,
        persona_areas=persona_areas,
        households_follow_workers=True,
        settlement_spread_km=min(old_geo.settlement_spread_km, 1.2) if old_geo else 0.8,
        accuracy_m_min=old_geo.accuracy_m_min if old_geo else 4.0,
        accuracy_m_max=old_geo.accuracy_m_max if old_geo else 12.0,
    )

    new_cohort = cohort.model_copy(
        update={
            "size": size.beneficiaries if size is not None else cohort.size,
            "field_distributions": new_dists,
            "relevance_groups": relevance,
            "correlation": correlation,
            "repeat_groups": repeat_groups,
            "presence_by_form": {},
            "entity_names": [],
        }
    )
    person_names = None
    if clone.person_names_locale and spec.person_names and spec.person_names.child:
        from .generator.fixtures.person_names import PersonNamesConfig

        person_names = PersonNamesConfig(
            locale=clone.person_names_locale,
            child_paths=[p for p in spec.person_names.child if p in tgt],
            mother_paths=[p for p in spec.person_names.mother if p in tgt],
            sex_paths=[p for p in spec.person_names.sex if p in tgt],
        )
    out = manifest.model_copy(
        update={
            "opportunity_name": clone.label,
            "random_seed": seed,
            "timeline": timeline,
            "flw_personas": personas,
            "beneficiary_cohorts": [new_cohort, *manifest.beneficiary_cohorts[1:]],
            "anomalies": [],
            "coaching_arcs": [],
            "tasks": [],
            "geography": geography,
            "image_config": None,
            "person_names": person_names,
            "form_flow": None,
        }
    )
    # Validate the assembled manifest as a whole (references, timeline, geography).
    out = Manifest.from_dict(out.model_dump(mode="json", by_alias=True))

    schema = FormSchema(questions=[q for q in tgt_schema.questions if q.json_path in new_dists])
    report = {
        "fields": {
            "measured_carried": sorted(carried),
            "measured_options_trimmed": trimmed,
            "measured_remapped": remapped,
            "reweighted_declared": reweighted,
            "authored": authored,
            "dropped_not_in_target_app": sorted(dropped),
            "left_blank_not_measured_or_authored": not_simulated,
            "source_paths_not_in_source_app": sorted(p for p in dropped if p not in src_paths),
        },
        "counts": {
            "measured_carried": len(carried) + len(trimmed),
            "measured_remapped": len(remapped),
            "reweighted_declared": len(reweighted),
            "authored": len(authored),
            "dropped": len(dropped),
            "left_blank": len(not_simulated),
        },
        "structure_dropped": dict(dropped_structure),
        "geography": geography_report,
        "size": (
            {
                "beneficiaries": size.beneficiaries,
                "workers": size.workers,
                "start_date": size.start_date.isoformat(),
                "days": size.days,
                "max_visits_per_worker_day": size.max_visits_per_worker_day,
                "worker_personas_from_source": len(source_personas),
            }
            if size is not None
            else None
        ),
        "not_measured": [
            "GPS altitude and accuracy ranges are the generator's defaults",
            "household points are drawn inside the target areas around each worker's point",
        ],
    }
    return out, schema, report


# ---------------------------------------------------------------------------
# After generation: the day cap, and the checks the report carries.
# ---------------------------------------------------------------------------

_DATE_FIELDS = ("date_created", "status_modified_date", "review_created_on")


def _shift(visit: dict, new_date: dt.date) -> None:
    old = dt.date.fromisoformat(visit["visit_date"])
    delta = new_date - old
    visit["visit_date"] = new_date.isoformat()
    for key in _DATE_FIELDS:
        val = visit.get(key)
        if val:
            visit[key] = (dt.datetime.fromisoformat(val) + delta).isoformat()


def enforce_daily_cap(visits: list[dict], *, cap: int, start: dt.date, end: dt.date) -> dict:
    """No worker makes more than ``cap`` visits in a day: a visit over the cap moves to the
    nearest day in [start, end) the worker has room on, and is dropped only when none has.
    Mutates and returns counts ``{moved, dropped}``; the list keeps its order."""
    days = [start + dt.timedelta(days=i) for i in range((end - start).days)]
    load: dict[tuple[str, dt.date], int] = defaultdict(int)
    moved = 0
    keep: list[dict] = []
    for v in sorted(visits, key=lambda x: (x["visit_date"], x.get("date_created") or "")):
        who = v["username"]
        day = dt.date.fromisoformat(v["visit_date"])
        if load[(who, day)] < cap:
            load[(who, day)] += 1
            keep.append(v)
            continue
        free = sorted((d for d in days if load[(who, d)] < cap), key=lambda d: (abs((d - day).days), d))
        if not free:
            continue
        _shift(v, free[0])
        load[(who, free[0])] += 1
        moved += 1
        keep.append(v)
    dropped = len(visits) - len(keep)
    kept_ids = {id(v) for v in keep}
    visits[:] = [v for v in visits if id(v) in kept_ids]
    return {"moved": moved, "dropped": dropped}


def coverage_check(visits: list[dict], manifest: Manifest, areas: list[dict] | None = None) -> dict:
    """Where the generated visits landed: each visit's GPS against its worker's area.

    ``areas`` are the resolved areas. One made of a microplan's work areas (``parts``) is checked
    against those outlines: the manifest's own copy is simplified to ~100 m, coarser than a
    25-50 m work area, so checking against it put visits standing in the plan outside it
    (56% "inside" on programme 10264, where every visit was in a planned work area).
    """
    from shapely.geometry import Point, shape
    from shapely.ops import unary_union

    geo = manifest.geography
    shapes = {name: shape(g) for name, g in (geo.areas if geo else {}).items()}
    for area in areas or []:
        if area.get("parts") and area["name"] in shapes:
            outlines = [shape(p["geometry"]) for p in area["parts"]]
            shapes[area["name"]] = unary_union([g if g.is_valid else g.buffer(0) for g in outlines])
    per_area: dict[str, dict[str, int]] = defaultdict(lambda: {"visits": 0, "inside": 0})
    no_gps = 0
    for v in visits:
        loc = (v.get("location") or "").split()
        area = (geo.persona_areas if geo else {}).get(v.get("username"))
        if len(loc) < 2 or area not in shapes:
            no_gps += 1
            continue
        lat, lon = float(loc[0]), float(loc[1])
        per_area[area]["visits"] += 1
        # covers with a ~1 m margin: a point rounded to 6 decimals may sit on the edge.
        if shapes[area].distance(Point(lon, lat)) < 1e-5:
            per_area[area]["inside"] += 1
    total = sum(a["visits"] for a in per_area.values())
    inside = sum(a["inside"] for a in per_area.values())
    return {
        "visits_with_gps": total,
        "visits_without_gps": no_gps,
        "share_inside_worker_area": round(inside / total, 4) if total else None,
        "per_area": dict(per_area),
    }


def day_load(visits: list[dict]) -> dict:
    """Visits per worker-day: the most any worker made in a day, and the average."""
    load: dict[tuple[str, str], int] = defaultdict(int)
    for v in visits:
        load[(v["username"], v["visit_date"])] += 1
    if not load:
        return {"max": 0, "mean": 0.0, "worker_days": 0}
    return {
        "max": max(load.values()),
        "mean": round(sum(load.values()) / len(load), 2),
        "worker_days": len(load),
    }


def fidelity_summary(manifest: Manifest, visits: list[dict], report: dict) -> dict:
    """The generated answers against the distributions they were drawn from (measured,
    remapped or authored), as the share of fields within tolerance."""
    from .generator.fixtures.fidelity import compare

    scored = compare(manifest, visits)["fields"]
    measured = set(report["fields"]["measured_carried"]) | {
        t["path"] for t in report["fields"]["measured_options_trimmed"]
    }
    tvds = [e["tvd"] for p, e in scored.items() if "tvd" in e and p in measured]
    worst = sorted(((p, e["tvd"]) for p, e in scored.items() if "tvd" in e and p in measured), key=lambda x: -x[1])[:5]
    return {
        "measured_categorical_fields": len(tvds),
        "mean_tvd": round(sum(tvds) / len(tvds), 4) if tvds else None,
        "within_0_05": sum(1 for t in tvds if t <= 0.05),
        "worst": [{"path": p, "tvd": t} for p, t in worst],
        "how": "total variation distance between each measured question's source shares and the clone's "
        "(0 = identical); answers are drawn independently and then run through the target form's own "
        "conditions and calculations, so a pattern the form does not enforce holds only where a correlation "
        "was carried",
    }


def provenance_sentence(*, source: dict, measured_at: str, app_meta: dict, report: dict) -> str:
    """One line a reader of the clone sees first (the opportunity's description)."""
    c = report["counts"]
    places = ", ".join(sorted({g["area"] for g in report["geography"]}))
    app = app_meta.get("name") or app_meta.get("app_id") or "the target app"
    version = f" v{app_meta['version']}" if app_meta.get("version") else ""
    return (
        f"SIMULATED, not a real programme. Answer distributions and worker personas measured on {measured_at[:10]} "
        f"from real Connect opportunity #{source.get('id')} ({source.get('name', '')}); "
        f"app changed to {app}{version}; "
        f"places changed to {places}. Fields: {c['measured_carried']} measured, {c['measured_remapped']} measured "
        f"and remapped, {c['reweighted_declared']} re-weighted by declaration, {c['authored']} authored, "
        f"{c['left_blank']} left blank. No real case, name or location is in this data."
    )
