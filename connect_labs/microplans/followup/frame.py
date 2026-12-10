"""Build a blinded follow-up survey sample from a programme's visit records plus area samples.

A follow-up study checks, after the fact, what a programme recorded. It surveys four groups with
one instrument, by a firm that is not told which group a household is in:

``treated``
    Households of children the programme screened and referred for treatment. A census when there
    are few enough (``FollowupConfig.treated_census_max``), else a simple random sample.
``screened_not_treated``
    Households screened with no treatment indicated: a random sample, allocated across workers in
    proportion to how many each screened, so a few busy workers do not dominate.
``intervention_area`` / ``comparison_area``
    Area samples (rooftop pins) from the intervention ward and a bordering comparison ward, drawn by
    the existing sampler (``sampling.frame.generate_frame``). Comparing these two is like with like:
    same method in both wards, so it measures what the programme reached, not how it kept records.

Every group arrives at the firm the same way, as one GPS point per household with a neutral id, so
nothing in the list tells the firm which group a point belongs to. The key that maps ids back to
groups (and to the programme's case ids) stays with whoever runs the study.

Everything here is pure: callers load the visits and run the area sampler.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from connect_labs.microplans.sampling.sample import _hamilton_allocate

GROUPS = ("treated", "screened_not_treated", "intervention_area", "comparison_area")

#: Where the RUTF community-based identification app records the screening outcome.
DEFAULT_REFERRED_PATH = ("form", "anthropometric_appetite", "muac_measurement", "muac_qualifies")
DEFAULT_REFERRED_VALUES = ("yes",)


@dataclass(frozen=True)
class ScreeningRecord:
    """One screened child: the first screening visit the programme recorded for it."""

    entity_id: str
    worker: str
    lat: float
    lon: float
    referred: bool
    visit_date: str = ""


@dataclass(frozen=True)
class FollowupConfig:
    treated_census_max: int = 500  # at or below this many treated children, survey them all
    treated_n: int = 300  # sample size when the treated group is larger than that
    not_treated_n: int = 200
    seed: int = 20261205


@dataclass
class Household:
    """A household to survey. ``source`` is the programme case id or the area cluster it came from."""

    group: str
    lat: float
    lon: float
    weight: float
    source: str
    worker: str = ""
    properties: dict = field(default_factory=dict)


def _dig(obj, path):
    for key in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def parse_location(location: str | None) -> tuple[float, float] | None:
    """Connect's ``"lat lon alt accuracy"`` string to ``(lat, lon)``, or None when unusable."""
    if not location:
        return None
    parts = str(location).split()
    if len(parts) < 2:
        return None
    try:
        lat, lon = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    return lat, lon


def screening_records(
    visits,
    *,
    referred_path=DEFAULT_REFERRED_PATH,
    referred_values=DEFAULT_REFERRED_VALUES,
) -> tuple[list[ScreeningRecord], dict]:
    """The first screening per child from visit rows (``entity_id``, ``username``, ``visit_date``,
    ``location``, ``form_json``), with counts of what was dropped and why.

    A visit counts as a screening when the outcome field at ``referred_path`` is filled. A child is
    ``referred`` when its first screening's outcome is one of ``referred_values``.
    """
    firsts: dict[str, dict] = {}
    for visit in visits:
        entity = visit.get("entity_id")
        outcome = _dig(visit.get("form_json") or {}, referred_path)
        if not entity or outcome in (None, ""):
            continue
        date = str(visit.get("visit_date") or "")
        if entity not in firsts or date < str(firsts[entity].get("visit_date") or ""):
            firsts[entity] = {**visit, "_outcome": outcome}

    records, dropped = [], {"no_gps": 0}
    wanted = {str(v).lower() for v in referred_values}
    for entity, visit in sorted(firsts.items()):
        point = parse_location(visit.get("location"))
        if point is None:
            dropped["no_gps"] += 1
            continue
        records.append(
            ScreeningRecord(
                entity_id=str(entity),
                worker=str(visit.get("username") or ""),
                lat=point[0],
                lon=point[1],
                referred=str(visit["_outcome"]).lower() in wanted,
                visit_date=str(visit.get("visit_date") or ""),
            )
        )
    return records, dropped


def _household(record: ScreeningRecord, group: str, weight: float) -> Household:
    return Household(
        group=group, lat=record.lat, lon=record.lon, weight=weight, source=record.entity_id, worker=record.worker
    )


def draw_list_groups(records: list[ScreeningRecord], config: FollowupConfig) -> list[Household]:
    """Draw ``treated`` and ``screened_not_treated`` from the programme's screening records.

    Weights are design weights (population over sample, per worker for the stratified group), so a
    group's results can be weighted back to everyone the programme screened.
    """
    rng = random.Random(config.seed)
    treated = sorted((r for r in records if r.referred), key=lambda r: r.entity_id)
    others = sorted((r for r in records if not r.referred), key=lambda r: r.entity_id)
    out: list[Household] = []

    if len(treated) <= config.treated_census_max:
        out += [_household(r, "treated", 1.0) for r in treated]
    else:
        take = min(config.treated_n, len(treated))
        weight = len(treated) / take
        out += [_household(r, "treated", weight) for r in rng.sample(treated, take)]

    by_worker: dict[str, list[ScreeningRecord]] = defaultdict(list)
    for record in others:
        by_worker[record.worker].append(record)
    workers = sorted(by_worker)
    total = min(config.not_treated_n, len(others))
    if total:
        sizes = np.array([len(by_worker[w]) for w in workers], dtype=float)
        allocation = _hamilton_allocate(total, sizes)
        for worker, take in zip(workers, allocation):
            take = int(min(take, len(by_worker[worker])))
            if take <= 0:
                continue
            weight = len(by_worker[worker]) / take
            out += [_household(r, "screened_not_treated", weight) for r in rng.sample(by_worker[worker], take)]
    return out


def area_households(pins) -> list[Household]:
    """Primary rooftop pins from ``generate_frame`` (GeoJSON features) as area-group households.

    Alternates are left for the firm's substitution rule and are not survey targets.
    """
    out = []
    for feature in pins:
        props = feature.get("properties", {})
        if props.get("sample_type", "primary") != "primary":
            continue
        arm = props.get("arm")
        if arm not in ("intervention", "comparison"):
            continue
        lon, lat = feature["geometry"]["coordinates"][:2]
        out.append(
            Household(
                group=f"{arm}_area",
                lat=float(lat),
                lon=float(lon),
                weight=float(props.get("weight") or 1.0),
                source=f"{arm}:psu-{props.get('cluster')}",
            )
        )
    return out


def blind(households: list[Household], *, seed: int, prefix: str = "HH") -> tuple[list[dict], list[dict]]:
    """Shuffle every household into one list with neutral ids.

    Returns ``(firm_rows, key_rows)``. The firm's rows carry only an id and a point. The key, kept
    by the study's owner, maps each id to its group, weight and source (programme case or cluster).
    """
    order = list(households)
    random.Random(seed).shuffle(order)
    width = max(4, int(math.log10(max(len(order), 1))) + 1)
    firm_rows, key_rows = [], []
    for n, household in enumerate(order, start=1):
        hid = f"{prefix}-{n:0{width}d}"
        firm_rows.append({"id": hid, "lat": round(household.lat, 6), "lon": round(household.lon, 6)})
        key_rows.append(
            {
                "id": hid,
                "group": household.group,
                "weight": round(household.weight, 4),
                "source": household.source,
                "worker": household.worker,
            }
        )
    return firm_rows, key_rows


def summarise(key_rows: list[dict]) -> dict:
    """Households per group, for the study page and the solicitation's sample size."""
    counts = {group: 0 for group in GROUPS}
    for row in key_rows:
        counts[row["group"]] = counts.get(row["group"], 0) + 1
    return {"total": len(key_rows), "by_group": counts}


#: Why an area group drew fewer rooftops than planned, in words for the plan page.
_SHORTFALL_REASONS = {
    "too_few_clusters": (
        "the ward has only {clusters_formed} settlement clusters, fewer than the {psus_target} planned"
    ),
    "density_mismatch": (
        "only {clusters_in_density_range} of its {clusters_formed} settlement clusters are as densely built as "
        "the intervention ward's, and drawing from the others would break the like-for-like comparison"
    ),
    "small_clusters": "some of its clusters have fewer than {per_psu} rooftops at least 15 m apart",
}


def area_sample_check(frame_stats: list[dict], wards: list[dict]) -> list[dict]:
    """Planned against drawn rooftops for each area group, with the reason for any shortfall.

    ``frame_stats`` are the sampler's per-arm stats (``sampling.frame.sample_size_check`` adds the
    targets and ``shortfall``); ``wards`` are the plan's ``{name, arm}``. Each row is
    ``{group, arm, wards, planned, drawn, psus, psus_target, shortfall, note}``; ``note`` is None
    when the group reached its plan, else one sentence saying how short it is and why, so the
    plan states a shortfall instead of quietly surveying fewer households.
    """
    out = []
    for stats in frame_stats or []:
        arm = stats.get("arm")
        if arm not in ("intervention", "comparison"):
            continue
        names = [w.get("name") for w in wards if w.get("arm") == arm and w.get("name")]
        ward = ", ".join(names) or f"the {arm} ward"
        planned = int(stats.get("primaries_target") or 0)
        drawn = int(stats.get("primaries") or 0)
        short = stats.get("shortfall")
        note = None
        if short:
            per_psu = planned // max(int(short.get("psus_target") or 1), 1)
            why = _SHORTFALL_REASONS.get(short.get("reason"), "the ward has too few eligible rooftops").format(
                per_psu=per_psu, **short
            )
            note = (
                f"{arm.capitalize()} rooftops: {drawn} of {planned} planned households drawn in {ward} "
                f"({short.get('psus')} of {short.get('psus_target')} clusters), because {why}. "
                f"Add a bordering, similarly built ward to the {arm} area to reach the plan."
            )
        out.append(
            {
                "group": f"{arm}_area",
                "arm": arm,
                "wards": names,
                "planned": planned,
                "drawn": drawn,
                "psus": int(stats.get("psus_selected") or 0),
                "psus_target": int(stats.get("psus_target") or 0),
                "shortfall": short,
                "note": note,
            }
        )
    return out
