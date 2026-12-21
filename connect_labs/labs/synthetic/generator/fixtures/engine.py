"""Top-level generator orchestrator.

Composes manifest → timeline → fields → status → user_data → works
into the five fixture dicts the labs synthetic system serves.
"""

from __future__ import annotations

import copy
import datetime as dt
import logging
import math
import random
import uuid
from typing import Any

from .copula import build_copula_sampler
from .entities import plan_mirror_visits
from .fields import _outlier, fill_form_json
from .images import assign_visit_images
from .manifest import Manifest
from .opportunity import build_opportunity
from .schema_loader import AppForm, FormSchema, parse_form_schemas_from_app_json
from .showcase import build_showcase_visits
from .status import authored_visit_status, decide_visit_status
from .tasks import build_task_records
from .timeline import expand_visit_schedule
from .user_data import build_user_data
from .works import build_works_and_modules

logger = logging.getLogger(__name__)


def _sample_hour(rng: random.Random, temporal) -> int:
    """Return the base hour for visit timestamps.

    When *temporal* is present and its ``hour_of_day`` weights are non-zero,
    draw one hour via weighted sampling.  Otherwise return 11 (legacy default)
    WITHOUT consuming any rng draws — so the None-temporal golden output is
    byte-identical to the previous hardcoded timestamps.
    """
    if temporal and sum(temporal.hour_of_day) > 0:
        return rng.choices(range(24), weights=temporal.hour_of_day, k=1)[0]
    return 11  # legacy default base hour


def _anomalies_at(week_index: int, flw_id: str, manifest: Manifest):
    out = []
    for a in manifest.anomalies:
        if flw_id not in a.flw_ids:
            continue
        if a.week is not None:
            if a.week == week_index:
                out.append(a)
        elif a.weeks:
            if week_index in a.weeks:
                out.append(a)
        else:
            # Neither set: every week. This used to mean NO week — the loop fell
            # through and returned nothing — so an anomaly declared with only
            # flw_ids silently no-opped and the demo shipped without the defect it
            # was supposed to showcase, with nothing logged (#1181).
            out.append(a)
    return out


def warn_on_anomalies_that_match_nothing(manifest: Manifest, flw_ids) -> list[str]:
    """Report anomalies whose ``flw_ids`` match no generated FLW.

    A typo'd or stale id makes an anomaly vanish just as silently as the missing
    week did, and the output looks like a clean dataset rather than a broken
    manifest. Returned as well as logged so callers can surface it.
    """
    known = set(flw_ids)
    problems = []
    for a in manifest.anomalies:
        missing = [f for f in a.flw_ids if f not in known]
        if missing:
            msg = f"anomaly {a.id!r} names FLW ids that were not generated: {missing}"
            problems.append(msg)
            logger.warning("synthetic: %s", msg)
        if not a.flw_ids:
            msg = f"anomaly {a.id!r} has an empty flw_ids and will never fire"
            problems.append(msg)
            logger.warning("synthetic: %s", msg)
    return problems


def _persona_index(manifest: Manifest):
    return {p.id: p for p in manifest.flw_personas}


_DUPLICATE_FLAG_REASON = "Beneficiary already visited this week"


def _make_duplicate(visit: dict[str, Any], created_dt: dt.datetime, rng: random.Random) -> dict[str, Any]:
    """A near-identical resubmission of ``visit`` for the duplicate_submission anomaly.

    Same beneficiary (entity_id), same date, and a deep-copied identical form_json,
    submitted a few minutes later with a fresh id/xform_id and a dedup flag. The
    original is left clean; only this copy carries the flag, so a dedup check finds a
    matched pair rather than two independently-flagged rows.
    """
    dup_created = created_dt + dt.timedelta(minutes=rng.randint(2, 25))
    dup = copy.deepcopy(visit)
    dup.update(
        {
            "id": rng.getrandbits(60),
            "xform_id": str(uuid.UUID(int=rng.getrandbits(128))),
            "status": "pending",
            "flagged": True,
            "flag_reason": _DUPLICATE_FLAG_REASON,
            "review_status": "pending",
            "status_modified_date": (dup_created + dt.timedelta(hours=1)).isoformat(),
            "review_created_on": (dup_created + dt.timedelta(hours=1, minutes=30)).isoformat(),
            "date_created": dup_created.isoformat(),
        }
    )
    return dup


def _payment_units(detail: dict[str, Any]) -> list[dict[str, Any]]:
    return detail.get("payment_units", [])


def _default_deliver_unit(detail: dict[str, Any]) -> int | None:
    units = detail.get("deliver_units") or []
    return units[0]["id"] if units else None


def _build_household_locations(
    geography, cohort_size: int, rng: random.Random, owners: dict[int, str] | None = None
) -> dict[int, tuple[float, float]]:
    """Place one fixed household point (lon, lat) per beneficiary index, scattered
    across a few settlement clusters inside the geography polygon. Deterministic
    given ``rng``. Visits to the same beneficiary then stack at the same point.

    A clone's geography carries a point per worker instead of a polygon: each
    household then sits around the point of the worker who owns it (``owners``:
    beneficiary index -> persona id), or around a random worker's point when its
    owner has none."""
    if geography.polygon is None:
        return _households_around_workers(geography, cohort_size, rng, owners or {})
    from shapely.geometry import Point, shape

    poly = shape(geography.polygon)
    minx, miny, maxx, maxy = poly.bounds

    def rand_in_poly() -> Point:
        for _ in range(20000):
            p = Point(rng.uniform(minx, maxx), rng.uniform(miny, maxy))
            if poly.contains(p):
                return p
        return poly.representative_point()

    centers = [rand_in_poly() for _ in range(int(geography.settlements))]
    spread = float(geography.settlement_spread_km)
    locations: dict[int, tuple[float, float]] = {}
    for bidx in range(1, cohort_size + 1):
        c = centers[rng.randrange(len(centers))]
        dlat = rng.gauss(0.0, spread) / 111.0
        dlon = rng.gauss(0.0, spread) / (111.0 * max(0.1, math.cos(math.radians(c.y))))
        p = Point(c.x + dlon, c.y + dlat)
        if not poly.contains(p):
            p = c  # offset wandered outside the ward — clamp to the settlement center
        locations[bidx] = (p.x, p.y)
    return locations


def _households_around_workers(geography, cohort_size: int, rng: random.Random, owners: dict[int, str]):
    centers = geography.persona_centers
    names = sorted(centers)
    spread = float(geography.settlement_spread_km)
    shapes = _area_shapes(geography)
    locations: dict[int, tuple[float, float]] = {}
    for bidx in range(1, cohort_size + 1):
        owner = owners.get(bidx, "")
        lon, lat = centers.get(owner) or centers[names[rng.randrange(len(names))]]
        dlat = rng.gauss(0.0, spread) / 111.0
        dlon = rng.gauss(0.0, spread) / (111.0 * max(0.1, math.cos(math.radians(lat))))
        point = (lon + dlon, lat + dlat)
        area = shapes.get(geography.persona_areas.get(owner, ""))
        if area is not None:
            from shapely.geometry import Point

            if not area.contains(Point(*point)):
                point = (lon, lat)  # wandered outside the worker's area: the worker's own point
        locations[bidx] = point
    return locations


def _area_shapes(geography) -> dict:
    """The geography's named areas as shapely shapes ({} when it has none)."""
    if not getattr(geography, "areas", None):
        return {}
    from shapely.geometry import shape

    return {name: shape(geom) for name, geom in geography.areas.items()}


def _follows_workers(geography) -> bool:
    return bool(geography and geography.households_follow_workers and geography.persona_centers)


def _packed_location(locations, bidx: int, geography, rng: random.Random) -> str:
    """CommCare packed GPS string 'lat lon altitude accuracy' for a beneficiary's
    household; empty string when no geography is configured."""
    if not geography or locations is None:
        return ""
    lon, lat = locations[bidx]
    alt = rng.gauss(geography.altitude_m.mean, geography.altitude_m.stddev)
    acc = rng.uniform(geography.accuracy_m_min, geography.accuracy_m_max)
    return f"{lat:.6f} {lon:.6f} {alt:.0f} {acc:.0f}"


def _build_mirror_visits(
    *,
    manifest: Manifest,
    cohort,
    longitudinal,
    form_schema: FormSchema,
    rng: random.Random,
    persona_index: dict[str, Any],
    personas,
    deliver_unit_id: int | None,
) -> list[dict[str, Any]]:
    """Replay the transplant pool: one stable entity per real case, with its owner
    FLW, timing, visit count, and (jittered) value trajectory reproduced exactly."""
    # The app's own `calculate` expressions tell us which values are derived rather
    # than measured; those are replayed verbatim instead of jittered.
    computed_paths = {q.json_path for q in form_schema.questions if getattr(q, "calculated", False)}
    planned = plan_mirror_visits(
        longitudinal,
        seed=manifest.random_seed,
        no_jitter_paths=computed_paths,
        entity_names=cohort.entity_names,
        # The source's own first and last day: nothing replays outside them.
        window=(manifest.timeline.start_date, manifest.timeline.end_date),
    )
    owned = _modelled_paths(longitudinal)
    entity_count = max((pv.beneficiary_idx for pv in planned), default=0)
    owners = {pv.beneficiary_idx: pv.owner for pv in planned}
    household_locations = (
        _build_household_locations(manifest.geography, entity_count, rng, owners)
        if manifest.geography and entity_count
        else None
    )
    start_date = manifest.timeline.start_date

    visits: list[dict[str, Any]] = []
    for pv in planned:
        persona = persona_index.get(pv.owner) or personas[0]
        location = _packed_location(household_locations, pv.beneficiary_idx, manifest.geography, rng)
        # week index relative to the timeline, for any non-forced period-varying draws.
        period = max(1, (pv.visit_date - start_date).days // 7 + 1)
        # Seeded QA anomalies still apply under faithful replay (mirror is the clone
        # default since #734): a missing_visits drops this visit, a field_outlier
        # corrupts one transplanted measure, a duplicate_submission appends a flagged
        # copy — so curated mirror clones keep the signal audits/evals look for.
        anomalies = _anomalies_at(period, persona.id, manifest)
        if any(a.type == "missing_visits" for a in anomalies):
            continue
        forced_values = pv.forced_values
        outlier_paths = [
            a.field_path for a in anomalies if a.type == "field_outlier" and a.field_path in cohort.field_distributions
        ]
        if outlier_paths:
            forced_values = dict(forced_values)
            for path in outlier_paths:
                forced_values[path] = _outlier(cohort.field_distributions[path], rng)
        form_json = fill_form_json(
            schema=form_schema,
            cohort=cohort,
            anomalies_for_visit=[],
            rng=rng,
            persona=persona,
            period=period,
            forced_values=forced_values,
            mirror=True,
            owned_paths=owned,
        )
        if location:
            form_json.setdefault("metadata", {})["location"] = location
        status = decide_visit_status(
            persona=persona,
            has_anomaly=bool(outlier_paths),
            rng=rng,
            flag_reason_distribution=manifest.flag_reason_distribution,
            over_limit_rate=manifest.over_limit_rate,
            status_by_flag=manifest.status_by_flag,
        )
        # A pool that authored this visit's review outcome wins over the draw. The draw
        # still runs, so the rng stream -- and every other visit -- is unchanged.
        if pv.review is not None:
            status = authored_visit_status(pv.review)
        base_hour = _sample_hour(rng, manifest.temporal)
        created_dt = dt.datetime.combine(pv.visit_date, dt.time(base_hour, 0))
        visit = {
            "id": rng.getrandbits(60),
            "xform_id": str(uuid.UUID(int=rng.getrandbits(128))),
            "opportunity_id": manifest.opportunity_id,
            "username": persona.id,
            "deliver_unit": str(deliver_unit_id) if deliver_unit_id is not None else "",
            "deliver_unit_id": deliver_unit_id,
            "entity_id": pv.entity_id,
            "entity_name": pv.entity_name,
            "visit_date": pv.visit_date.isoformat(),
            "status": status.status,
            "reason": None,
            "location": location,
            "flagged": status.flagged,
            "flag_reason": status.flag_reason,
            "form_json": form_json,
            "completed_work": "",
            "status_modified_date": (created_dt + dt.timedelta(hours=1)).isoformat(),
            "review_status": status.review_status,
            "review_created_on": (created_dt + dt.timedelta(hours=1, minutes=30)).isoformat(),
            "justification": None,
            "date_created": created_dt.isoformat(),
            "completed_work_id": None,
            "images": [],
        }
        visits.append(visit)
        # A duplicate_submission resubmits the same case minutes later with a dedup
        # flag — the "already visited" signal a QA check is meant to catch.
        if any(a.type == "duplicate_submission" for a in anomalies):
            visits.append(_make_duplicate(visit, created_dt, rng))
    return visits


def _progression_sign(progression: str) -> int:
    """Trend direction for net-new trajectories: improvement rises, regression falls,
    flat has no trend (value stays near its per-entity intercept plus noise/AR)."""
    return {"improvement_curve": 1, "regression": -1, "flat": 0}.get(progression, 0)


def _synthetic_traj_step(traj, sign, entity_state, traj_rng, idx, visit_date):
    """Advance one entity's net-new trajectory and return (forced_values, entity_id).

    On first sight of an entity, sample its latent params (intercept = starting
    value, slope = per-x change) once and mint a stable id. Each visit's value is
    ``intercept + sign*slope*x + noise`` (x = days since the entity's first visit,
    or visit index), blended with the previous value for an autoregressive field.
    """
    st = entity_state.get(idx)
    if st is None:
        latent = {}
        for path, tp in traj.fields.items():
            intercept = traj_rng.gauss(tp.intercept.mean, tp.intercept.stddev)
            slope = traj_rng.gauss(tp.slope.mean, tp.slope.stddev)
            latent[path] = (intercept, slope)
        st = {
            "first_date": visit_date,
            "visit_index": 0,
            "last": {},
            "latent": latent,
            "id": str(uuid.UUID(int=traj_rng.getrandbits(128))),
        }
        entity_state[idx] = st
    st["visit_index"] += 1
    forced: dict[str, float] = {}
    for path, tp in traj.fields.items():
        intercept, slope = st["latent"][path]
        x = (visit_date - st["first_date"]).days if tp.x_axis == "day" else st["visit_index"] - 1
        base = intercept + sign * slope * x
        if tp.model == "autoregressive" and path in st["last"]:
            base = tp.autocorr * st["last"][path] + (1 - tp.autocorr) * base
        val = base + (traj_rng.gauss(0, tp.residual_std) if tp.residual_std else 0.0)
        st["last"][path] = val
        forced[path] = val
    return forced, st["id"]


def _modelled_paths(longitudinal) -> frozenset[str]:
    """Every field a modelled pool records anywhere: the pool decides each of them on
    every visit, blank included (see fill_form_json's ``owned_paths``)."""
    if getattr(longitudinal, "mode", None) != "modelled":
        return frozenset()
    return frozenset(
        path
        for series in longitudinal.transplant_pool
        for visit in series.get("visits") or []
        for kind in ("values", "dates", "cats")
        for path in visit.get(kind) or {}
    )


def generate(
    *,
    manifest: Manifest,
    opportunity_detail: dict[str, Any],
    form_schema: FormSchema,
    app_structure: dict[str, Any] | None = None,
    app_forms: list[AppForm] | None = None,
) -> dict[str, Any]:
    """``app_forms``: the deliver app's forms one by one, which a ``form_flow`` manifest
    generates against; read from ``app_structure`` when not given."""
    rng = random.Random(manifest.random_seed)
    personas = manifest.flw_personas
    persona_index = _persona_index(manifest)
    cohort = manifest.beneficiary_cohorts[0]  # v1 supports the primary cohort
    deliver_unit_id = _default_deliver_unit(opportunity_detail)
    payment_units = _payment_units(opportunity_detail)

    # Mirror mode replays real de-identified case series as stable entities; it
    # bypasses the FLW-cadence slot schedule because it reproduces the source's
    # exact owner/timing/visit-count structure directly.
    longitudinal = cohort.longitudinal
    if longitudinal is not None and longitudinal.mode in ("modelled", "mirror"):
        visits = _build_mirror_visits(
            manifest=manifest,
            cohort=cohort,
            longitudinal=longitudinal,
            form_schema=form_schema,
            rng=rng,
            persona_index=persona_index,
            personas=personas,
            deliver_unit_id=deliver_unit_id,
        )
        return _assemble(
            manifest=manifest,
            visits=visits,
            personas=personas,
            payment_units=payment_units,
            opportunity_detail=opportunity_detail,
            app_structure=app_structure,
            rng=rng,
        )

    if manifest.form_flow is not None:
        # Imported here: form_flow builds on this module's helpers.
        from .form_flow import build_form_flow_visits

        visits = build_form_flow_visits(
            manifest=manifest,
            cohort=cohort,
            app_forms=app_forms if app_forms is not None else parse_form_schemas_from_app_json(app_structure or {}),
            opportunity_detail=opportunity_detail,
            rng=rng,
        )
        return _assemble(
            manifest=manifest,
            visits=visits,
            personas=personas,
            payment_units=payment_units,
            opportunity_detail=opportunity_detail,
            app_structure=app_structure,
            rng=rng,
        )

    # A transplant ties each household to one worker, and each worker visits only their own.
    follow = _follows_workers(manifest.geography)
    owner_of: dict[int, str] = {}
    own_households: dict[str, list[int]] = {}
    if follow:
        for bidx in range(1, cohort.size + 1):
            owner = personas[(bidx - 1) % len(personas)].id
            owner_of[bidx] = owner
            own_households.setdefault(owner, []).append(bidx)
    household_locations = (
        _build_household_locations(manifest.geography, cohort.size, rng, owner_of or None)
        if manifest.geography
        else None
    )

    slots = expand_visit_schedule(
        manifest.timeline,
        personas,
        random_seed=manifest.random_seed,
        day_of_week=(manifest.temporal.day_of_week if manifest.temporal else None),
    )
    slots.sort(key=lambda s: (s.visit_date, s.flw_id))

    copula_sampler = build_copula_sampler(cohort.correlation, cohort.field_distributions, seed=manifest.random_seed)

    # Net-new (synthetic) longitudinal: give each beneficiary a stable id and a
    # per-entity trajectory threaded across its repeat visits. Inactive (traj None)
    # leaves every rng draw in its legacy position, so default output is unchanged.
    traj = longitudinal if (longitudinal is not None and longitudinal.mode == "synthetic") else None
    traj_sign = _progression_sign(cohort.progression) if traj else 0
    traj_rng = random.Random(manifest.random_seed ^ 0x7137A1) if traj else None
    entity_state: dict[int, dict[str, Any]] = {}

    visits: list[dict[str, Any]] = []
    for slot in slots:
        persona = persona_index[slot.flw_id]
        anomalies = _anomalies_at(slot.week_index, slot.flw_id, manifest)
        # A missing_visits anomaly removes the targeted FLW's visits for this week,
        # leaving a detectable coverage gap (the visit is simply never emitted).
        if any(a.type == "missing_visits" for a in anomalies):
            continue
        correlated_values = copula_sampler.draw() if copula_sampler else None
        forced_values = None
        traj_entity_id = None
        if traj:
            # Pick the entity first (so its trajectory can drive this visit), then
            # advance its per-entity series.
            beneficiary_idx = rng.randint(1, cohort.size)
            forced_values, traj_entity_id = _synthetic_traj_step(
                traj, traj_sign, entity_state, traj_rng, beneficiary_idx, slot.visit_date
            )
        form_json = fill_form_json(
            schema=form_schema,
            cohort=cohort,
            anomalies_for_visit=anomalies,
            rng=rng,
            persona=persona,
            period=slot.week_index,
            correlated_values=correlated_values,
            forced_values=forced_values,
        )
        # Only a within-visit anomaly (a seeded field_outlier) flags the genuine
        # visit. A duplicate_submission flags its injected copy instead (below), so
        # the original stays clean — mirroring how a real dedup check fires.
        status = decide_visit_status(
            persona=persona,
            has_anomaly=any(a.type == "field_outlier" for a in anomalies),
            rng=rng,
            flag_reason_distribution=manifest.flag_reason_distribution,
            over_limit_rate=manifest.over_limit_rate,
            status_by_flag=manifest.status_by_flag,
        )
        # One beneficiary index per visit, reused for the display name AND the
        # household GPS so repeat visits to the same beneficiary share a location.
        # Under a synthetic trajectory the index was already drawn above (to drive
        # the entity's series), so don't draw a second one — keeps legacy draw order.
        if not traj:
            if follow and own_households.get(persona.id):
                beneficiary_idx = rng.choice(own_households[persona.id])
            else:
                beneficiary_idx = rng.randint(1, cohort.size)
        location = _packed_location(household_locations, beneficiary_idx, manifest.geography, rng)
        # The service-delivery GPS pipeline (SERVICE_DELIVERY_GPS_SCHEMA) reads the
        # device location from form_json.metadata.location (packed "lat lon alt acc"),
        # mirroring real CommCare submissions. The top-level `location` field alone is
        # invisible to that pipeline, so mirror it into metadata.location here.
        if location:
            form_json.setdefault("metadata", {})["location"] = location
        base_hour = _sample_hour(rng, manifest.temporal)
        created_dt = dt.datetime.combine(slot.visit_date, dt.time(base_hour, 0))
        # Visit id MUST be a PostgreSQL bigint-compatible integer — the audit
        # data-access layer and labs cache both type the column as int, and a
        # UUID-string id breaks `filter_visit_ids=set([...])` lookups + the
        # `/audit/api/<id>/bulk-data/` rendering path (500s on type mismatch).
        # 60 bits ≈ 1e18, way under bigint max; chance of collision with another
        # synthetic opp is vanishingly small for demo-scale fixture sets.
        visit = {
            "id": rng.getrandbits(60),
            "xform_id": str(uuid.UUID(int=rng.getrandbits(128))),
            "opportunity_id": manifest.opportunity_id,
            "username": persona.id,
            "deliver_unit": str(deliver_unit_id) if deliver_unit_id is not None else "",
            "deliver_unit_id": deliver_unit_id,
            "entity_id": traj_entity_id if traj else str(uuid.UUID(int=rng.getrandbits(128))),
            "entity_name": cohort.entity_label(beneficiary_idx),
            "visit_date": slot.visit_date.isoformat(),
            "status": status.status,
            "reason": None,
            "location": location,
            "flagged": status.flagged,
            "flag_reason": status.flag_reason,
            "form_json": form_json,
            "completed_work": "",
            "status_modified_date": (created_dt + dt.timedelta(hours=1)).isoformat(),
            "review_status": status.review_status,
            "review_created_on": (created_dt + dt.timedelta(hours=1, minutes=30)).isoformat(),
            "justification": None,
            "date_created": created_dt.isoformat(),
            "completed_work_id": None,
            "images": [],
        }
        visits.append(visit)

        # A duplicate_submission anomaly resubmits the same visit minutes later:
        # same beneficiary, identical form_json, but a new id and a dedup flag — the
        # signal an audit/QA "already visited" check is meant to catch.
        if any(a.type == "duplicate_submission" for a in anomalies):
            visits.append(_make_duplicate(visit, created_dt, rng))

    return _assemble(
        manifest=manifest,
        visits=visits,
        personas=personas,
        payment_units=payment_units,
        opportunity_detail=opportunity_detail,
        app_structure=app_structure,
        rng=rng,
    )


def _assemble(
    *,
    manifest: Manifest,
    visits: list[dict[str, Any]],
    personas,
    payment_units: list[dict[str, Any]],
    opportunity_detail: dict[str, Any],
    app_structure: dict[str, Any] | None,
    rng: random.Random,
) -> dict[str, Any]:
    """Shared tail: images, tasks, user_data, works/modules, opportunity. Both the
    legacy slot-based path and the mirror path build a ``visits`` list and assemble
    the five fixture endpoints the same way from here."""
    image_stats = None
    if manifest.image_config:
        image_stats = assign_visit_images(visits, manifest.image_config, rng)
        # Showcase cases are BUILT, not sampled, so they are appended after the
        # probabilistic pass rather than fed through it — their photo and their
        # entered value both come straight from the corpus trajectory, and
        # running them through nearest-match selection could only move them off
        # the pairing the trajectory already fixed.
        showcase_visits = build_showcase_visits(
            manifest.image_config,
            opportunity_id=manifest.opportunity_id,
            start_date=manifest.timeline.start_date,
            end_date=manifest.timeline.end_date,
            deliver_unit_id=_default_deliver_unit(opportunity_detail),
            # The path the cohort actually used, so a multi-candidate
            # reading_path cannot split the demo cases off into a field the
            # audit does not read (#1602).
            reading_path=(image_stats or {}).get("resolved_reading_path"),
            # The cohort's own cases are the templates a showcase case is cloned
            # from, so it carries every field a standard case does.
            template_visits=visits,
        )
        if showcase_visits:
            visits.extend(showcase_visits)
            image_stats = dict(image_stats or {})
            image_stats["showcase_cases"] = len(manifest.image_config.showcase)
            # The registration form each case opens with carries no weighing
            # and no photo; the stat is photographed visits, as it reads.
            image_stats["showcase_visits"] = sum(1 for v in showcase_visits if v.get("images"))

    if manifest.person_names:
        # After the showcase cases are appended, so they are named too.
        from connect_labs.labs.synthetic.generator.fixtures.person_names import apply_person_names

        apply_person_names(visits, manifest.person_names)

    persona_names = {p.id: p.display_name or p.id for p in personas}
    task_records = build_task_records(
        opportunity_id=manifest.opportunity_id,
        tasks=manifest.tasks,
        coaching_arcs=manifest.coaching_arcs,
        timeline=manifest.timeline,
        persona_names=persona_names,
    )

    user_data = build_user_data(personas, visits)
    works, modules = build_works_and_modules(visits, payment_units)
    opportunity = build_opportunity(opportunity_detail, opportunity_name_override=manifest.opportunity_name)

    return {
        "opportunity": opportunity,
        "user_visits": visits,
        "user_data": user_data,
        "completed_works": works,
        "completed_module": modules,
        "task_records": task_records,
        "app_structure": app_structure,
        # Not a fixture endpoint -- a generation diagnostic, so a caller can
        # report "0 images assigned" instead of handing back a dataset whose
        # missing photos only surface when someone runs an image audit on it.
        "image_stats": image_stats,
    }
