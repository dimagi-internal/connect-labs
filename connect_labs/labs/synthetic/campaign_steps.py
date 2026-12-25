"""The parts of a campaign that happen around its first round of visits.

The generator makes one round of visits and stops. A real campaign has more to it, and a simulation
that leaves it out cannot show it: workers are trained and tested before they start, a worker with no
stock left stops working, workers go back to the places the first round missed, and workers are paid.
Rain falls and people get ill. Each is an optional step here, off unless declared:

* ``field_events``: rain, a sick worker, a phone that syncs late, a worker who makes visits up, and what the
  supervisor does about it (``field_events.py``);
* ``training``: learn modules completed and an assessment passed, before each worker's first visit;
* ``second_pass``: workers return to the work areas of their microplan group that are short of the
  plan, and find a declared share of the children still missing;
* ``stock_outs``: a worker who has used the last of an item makes no more visits until the next
  handout reaches them (the supply chain's own records say when);
* ``payments``: each worker is paid for approved visits, on declared days (not for ones over the payment limit).

The figures a step needs (a pass mark, a share found, a rate) are choices, not measurements, so every
step that has one carries a ``note`` saying where it comes from.

Applying is repeatable: the state returned says exactly what was added, removed and set, and ``undo``
takes it all back, so applying a changed spec starts from the visits as generated, and applying none
restores them. Same seed, same result. Pure: no database, no Drive (``campaign_steps_apply``).
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import random
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError, model_validator

from .field_events import Changes, FieldEventsStep, apply_events, restore
from .generator.fixtures.person_names import PersonNamesConfig, apply_person_names
from .generator.fixtures.works import build_works_and_modules
from .plan_walk import _expected, _put, _route
from .transplant import _point_in
from .visit_patch import _move_visit

#: What the steps write on a worker's row; ``undo`` removes exactly these.
WORKER_FIELDS = (
    "user_invite_status",
    "invited_date",
    "date_learn_started",
    "completed_learn_date",
    "date_claimed",
    "payment_accrued",
)
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class _Step(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(min_length=3)  # where the figures come from: a source, or "assumption"


class Module(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    minutes: PositiveInt = 15


class TrainingStep(_Step):
    modules: list[Module] = Field(min_length=1)
    passing_score: int = Field(ge=1, le=100)
    # The share of workers who pass the assessment on their first try. The rest pass on a second, the next day.
    first_try_pass_share: float = Field(ge=0, le=1)
    # Training ends this many days before the campaign's first day.
    ends_days_before: PositiveInt = 1
    days: PositiveInt = 3


class SecondPassStep(_Step):
    start_date: dt.date
    days: PositiveInt
    max_visits_per_worker_day: PositiveInt
    # The share of the children still missing from the plan that the second visit finds.
    found_share: float = Field(gt=0, le=1)


class StockOutStep(BaseModel):
    """No figures of its own: the handouts, and what a visit uses, are the supply chain's records."""

    model_config = ConfigDict(extra="forbid")

    # Only these items (supply item ids). Default: every item the opportunity has a dispensing rule for.
    item_ids: list[int] | None = None


class PaymentStep(_Step):
    amount_per_visit: Decimal = Field(gt=0)
    currency: str = Field(min_length=3, max_length=3)
    # Each pays for the approved visits made before it and not yet paid.
    pay_dates: list[dt.date] = Field(min_length=1)
    # The share of payments the worker has confirmed receiving, the day after.
    confirmed_share: float = Field(default=1.0, ge=0, le=1)


class CampaignSteps(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field_events: FieldEventsStep | None = None
    training: TrainingStep | None = None
    second_pass: SecondPassStep | None = None
    stock_outs: StockOutStep | None = None
    payments: PaymentStep | None = None

    @model_validator(mode="after")
    def _pay_in_order(self):
        if self.payments:
            self.payments.pay_dates = sorted(set(self.payments.pay_dates))
        return self

    @property
    def any(self) -> bool:
        return any((self.field_events, self.training, self.second_pass, self.stock_outs, self.payments))


def parse_steps(data: dict | None) -> CampaignSteps:
    """The ``steps`` block, checked. Raises ValueError for the person."""
    try:
        return CampaignSteps.model_validate(data or {})
    except ValidationError as exc:
        raise ValueError(f"steps: {exc}") from None


@dataclass
class ItemSupply:
    """One item as the supply chain has it for one opportunity."""

    item_id: int
    name: str
    # What each worker was handed: {username: [(day, quantity), ...]}.
    handed_out: dict[str, list[tuple[dt.date, Decimal]]]
    # What one visit used, from the dispensing rule: form_json -> quantity.
    used: Callable[[dict], Decimal]


@dataclass
class StepsResult:
    report: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)


def undo(fixtures: dict[str, Any], state: dict | None) -> None:
    """Take back everything an earlier application did, in place."""
    if not state:
        return
    added = set(state.get("added_visit_ids") or [])
    visits = [v for v in fixtures["user_visits"] if str(v.get("id")) not in added]
    present = {str(v.get("id")) for v in visits}
    visits += [v for v in state.get("removed_visits") or [] if str(v.get("id")) not in present]
    restore(visits, state.get("changed_visits"))
    fixtures["user_visits"] = _in_order(visits)
    for row in fixtures.get("user_data") or []:
        for key in WORKER_FIELDS:
            row.pop(key, None)
    for endpoint in ("assessment", "payment"):
        fixtures[endpoint] = []
    if "currency_before" in state and isinstance(fixtures.get("opportunity"), dict):
        fixtures["opportunity"]["currency"] = state["currency_before"]


def apply_steps(
    fixtures: dict[str, Any],
    steps: CampaignSteps,
    *,
    seed: int,
    areas: list[dict] | None = None,
    supplies: list[ItemSupply] | None = None,
    names: PersonNamesConfig | None = None,
    state: dict | None = None,
) -> StepsResult:
    """Apply ``steps`` to an opportunity's fixtures in place, replacing any earlier application."""
    undo(fixtures, state)
    visits = fixtures["user_visits"]
    if not visits:
        raise ValueError("this opportunity has no visits to build on")
    first, last = _span(visits)
    out = StepsResult()
    added: list[dict] = []
    removed: list[dict] = []
    changes = Changes()
    made_up: set[str] = set()
    stopped: set[str] = set()

    if steps.field_events:
        # First: what a worker had left to give, and what a second pass goes back for, follow from these.
        visits, removed, made_up, out.report["field_events"] = apply_events(
            visits, steps.field_events, changes, seed=seed
        )
        visits, stopped = _in_order(visits), steps.field_events.stopped
        first, last = _span(visits)
    if steps.stock_outs:
        # Before the second pass, so workers also go back for the children a stock-out cost.
        visits, short, out.report["stock_outs"] = _stock_outs(visits, steps.stock_outs, supplies or [])
        removed += short
        if not visits:
            raise ValueError("no visit is left once stock runs out: check the handouts and the dispensing rules")
    if steps.second_pass:
        if steps.second_pass.start_date <= last:
            raise ValueError(f"second_pass starts {steps.second_pass.start_date}, but the visits run to {last}")
        added, out.report["second_pass"] = _second_pass(
            visits, steps.second_pass, areas or [], seed, made_up=made_up, stopped=stopped
        )
        if names:
            apply_person_names(added, names)
        visits = _in_order(visits + added)
        if steps.stock_outs and added:
            # The return visits use stock too. Every visit kept above is kept again: it saw the same stock.
            visits, more, again = _stock_outs(visits, steps.stock_outs, supplies or [])
            removed += more
            out.report["stock_outs"] = _both_rounds(out.report["stock_outs"], again)

    fixtures["user_visits"] = visits
    _rebuild_workers(fixtures, visits)
    units = (fixtures.get("opportunity") or {}).get("payment_units") or []
    fixtures["completed_works"], fixtures["completed_module"] = build_works_and_modules(visits, units)
    workers = sorted(row["username"] for row in fixtures["user_data"])
    if steps.training:
        out.report["training"] = _training(fixtures, steps.training, workers, first, seed)
    currency_before = (fixtures.get("opportunity") or {}).get("currency")
    if steps.payments:
        out.report["payments"] = _payments(fixtures, steps.payments, visits, seed)

    kept_added = {str(v["id"]) for v in visits} & {str(v["id"]) for v in added}
    added_ids = {str(v["id"]) for v in added}
    out.state = {
        "steps": steps.model_dump(mode="json", exclude_none=True),
        "added_visit_ids": sorted(kept_added),
        # A second-pass visit a stock-out then removed was never the generator's: it is not kept to put back.
        "removed_visits": [v for v in removed if str(v["id"]) not in added_ids],
        # The generator's own values, of the visits above and of those kept.
        "changed_visits": changes.recorded(),
        "currency_before": currency_before,
        "report": out.report,
    }
    return out


# --- the second pass --------------------------------------------------------------


def _second_pass(
    visits: list[dict],
    step: SecondPassStep,
    areas: list[dict],
    seed: int,
    *,
    made_up: set[str] = frozenset(),
    stopped: set[str] = frozenset(),
) -> tuple[list[dict], dict]:
    """``made_up`` visits reached nobody; ``stopped`` workers do not come back."""
    from shapely.geometry import Point, shape
    from shapely.strtree import STRtree

    parts = [(i, shape(p["geometry"]), _expected(p)) for i, a in enumerate(areas) for p in a.get("parts") or []]
    if not parts:
        raise ValueError(
            "second_pass needs a microplan with grouped work areas (microplans_group_and_assign): "
            "it returns workers to the areas the plan says are short"
        )
    tree = STRtree([geom for _, geom, _ in parts])
    children: dict[int, set] = defaultdict(set)
    in_area: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    by_worker: dict[str, list[dict]] = defaultdict(list)
    for v in visits:
        if str(v["id"]) in made_up:
            continue
        by_worker[v["username"]].append(v)
        at = _at(v)
        if at is None:
            continue
        for hit in tree.query(Point(at), predicate="intersects"):
            children[int(hit)].add(str(v.get("entity_id") or v["id"]))
            in_area[v["username"]][parts[hit][0]] += 1
            break
    # A worker belongs to the group most of their visits were in.
    team: dict[int, list[str]] = defaultdict(list)
    for worker, counts in in_area.items():
        if worker in stopped:
            continue
        team[max(sorted(counts), key=lambda a: counts[a])].append(worker)

    before = _coverage(parts, children)
    room = step.days * step.max_visits_per_worker_day
    number = _next_beneficiary(visits)
    new: list[dict] = []
    looked = missing = unstaffed = 0
    went: set[str] = set()
    for area in range(len(areas)):
        short = [(n, geom, want - len(children[n])) for n, (a, geom, want) in enumerate(parts) if a == area]
        short = [(n, geom, gap) for n, geom, gap in short if gap > 0]
        missing += sum(gap for _, _, gap in short)
        workers = sorted(team.get(area) or [])
        if short and not workers:
            unstaffed += len(short)
            continue
        for k, worker in enumerate(workers):
            mine = [(geom, (n, gap)) for n, geom, gap in short[k :: len(workers)]]
            donors = sorted(by_worker[worker], key=lambda v: (v["visit_date"], str(v["id"])))
            # A string seeds the same stream in every process; hash() would not.
            rng = random.Random(f"{seed}:second-pass:{worker}")
            made = 0
            for geom, (n, gap) in _route(mine, _at(donors[-1]) or (0.0, 0.0)) if mine else []:
                if made >= room:
                    break
                looked += 1
                went.add(worker)
                for _ in range(gap):
                    if made >= room:
                        break
                    if rng.random() >= step.found_share:
                        continue
                    day = step.start_date + dt.timedelta(days=made // step.max_visits_per_worker_day)
                    child = _new_child(
                        rng.choice(donors), day, _point_in(geom, rng), f"{seed}:{worker}:{made}", number
                    )
                    children[n].add(child["entity_id"])
                    new.append(child)
                    number += 1
                    made += 1
    return new, {
        "from": step.start_date.isoformat(),
        "to": max((v["visit_date"] for v in new), default=None),
        "visits": len(new),
        "workers": len(went),
        "work_areas_returned_to": looked,
        "work_areas_with_no_worker": unstaffed,
        "children_missing_before": missing,
        "before": before,
        "after": _coverage(parts, children),
        "found_share": step.found_share,
        "note": step.note,
    }


def _coverage(parts, children) -> dict:
    seen = [(len(children.get(n) or ()), want) for n, (_, _, want) in enumerate(parts)]
    return {
        "work_areas": len(seen),
        "reached_in_full": sum(1 for got, want in seen if got >= want),
        "reached_in_part": sum(1 for got, want in seen if 0 < got < want),
        "not_reached": sum(1 for got, _ in seen if not got),
        "planned_visits": sum(want for _, want in seen),
        "planned_visits_met": sum(min(got, want) for got, want in seen),
    }


def _new_child(donor: dict, day: dt.date, point, key: str, number: int) -> dict:
    """A child nobody has seen yet, answering as one of this worker's own did: new identity, place and day."""
    digest = hashlib.sha256(f"second-pass:{key}".encode()).hexdigest()
    visit = copy.deepcopy(donor)
    shift = day - dt.date.fromisoformat(str(donor["visit_date"])[:10])
    if isinstance(visit.get("form_json"), dict):
        visit["form_json"] = _shift_dates(visit["form_json"], shift)
    _move_visit(visit, day.isoformat())
    _put(visit, point)
    # Digits, like every generated visit id, and inside a signed 64-bit integer.
    visit["id"] = type(donor["id"])(10**18 + int(digest[:15], 16) % 10**18)
    if "xform_id" in visit:
        visit["xform_id"] = _uuid(digest[16:48])
    visit["entity_id"] = _uuid(digest[32:64])
    visit["entity_name"] = f"Beneficiary {number}"
    visit["images"] = []  # the donor's photo shows another child
    return visit


def _uuid(hex32: str) -> str:
    return f"{hex32[:8]}-{hex32[8:12]}-{hex32[12:16]}-{hex32[16:20]}-{hex32[20:32]}"


def _shift_dates(node, shift: dt.timedelta):
    """Every date an answer holds, moved together, so an age still agrees with a date of birth."""
    if isinstance(node, dict):
        return {k: _shift_dates(v, shift) for k, v in node.items()}
    if isinstance(node, list):
        return [_shift_dates(v, shift) for v in node]
    if isinstance(node, str) and _ISO_DATE.fullmatch(node):
        try:
            return (dt.date.fromisoformat(node) + shift).isoformat()
        except ValueError:
            return node
    return node


def _next_beneficiary(visits: list[dict]) -> int:
    numbers = [re.fullmatch(r"Beneficiary (\d+)", str(v.get("entity_name") or "")) for v in visits]
    return max((int(m.group(1)) for m in numbers if m), default=0) + 1


def _at(visit: dict) -> tuple[float, float] | None:
    """``(lon, lat)`` of a visit, None when no GPS was recorded."""
    try:
        lat, lon = str(visit.get("location") or "").split()[:2]
        return float(lon), float(lat)
    except ValueError:
        return None


# --- stock-outs -------------------------------------------------------------------


def _stock_outs(visits, step: StockOutStep, supplies: list[ItemSupply]) -> tuple[list[dict], list[dict], dict]:
    supplies = [s for s in supplies if step.item_ids is None or s.item_id in step.item_ids]
    if not supplies:
        raise ValueError(
            "stock_outs needs a dispensing rule and handouts to workers in the opportunity's supply chain"
        )
    by_worker: dict[str, list[dict]] = defaultdict(list)
    for v in visits:
        by_worker[v["username"]].append(v)
    kept: list[dict] = []
    removed: list[dict] = []
    outs: list[dict] = []
    for worker in sorted(by_worker):
        # An item nobody ever handed this worker is not one they can run out of.
        carried = [s for s in supplies if s.handed_out.get(worker)]
        mine = sorted(by_worker[worker], key=lambda v: (v["visit_date"], v.get("date_created") or "", str(v["id"])))
        used = {s.item_id: Decimal(0) for s in carried}
        out: dict | None = None
        for v in mine:
            day = dt.date.fromisoformat(str(v["visit_date"])[:10])
            needs = {s.item_id: s.used(v.get("form_json") or {}) for s in carried}
            lacking = next(
                (
                    s
                    for s in carried
                    if needs[s.item_id]
                    > sum((q for d, q in s.handed_out[worker] if d <= day), Decimal(0)) - used[s.item_id]
                ),
                None,
            )
            if (
                out is not None
                and lacking is None
                and not any(
                    out["from"] < d <= day
                    for s in carried
                    if s.item_id == out["item_id"]
                    for d, _ in s.handed_out[worker]
                )
            ):
                # Still out: a child who needs nothing is not visited either, until stock arrives.
                lacking = next(s for s in carried if s.item_id == out["item_id"])
            if lacking is None:
                out = None
                for item_id, quantity in needs.items():
                    used[item_id] += quantity
                kept.append(v)
                continue
            if out is None or out["item_id"] != lacking.item_id:
                out = {
                    "worker": worker,
                    "item_id": lacking.item_id,
                    "item": lacking.name,
                    "from": day,
                    "visits_lost": 0,
                }
                outs.append(out)
            out["visits_lost"] += 1
            removed.append(v)
    return (
        _in_order(kept),
        removed,
        {
            "items": [s.name for s in supplies],
            "workers_ran_out": len({o["worker"] for o in outs}),
            "visits_lost": len(removed),
            "stock_outs": [{**o, "from": o["from"].isoformat()} for o in outs],
        },
    )


def _both_rounds(first: dict, second: dict) -> dict:
    outs = first["stock_outs"] + second["stock_outs"]
    return {
        "items": first["items"],
        "workers_ran_out": len({o["worker"] for o in outs}),
        "visits_lost": first["visits_lost"] + second["visits_lost"],
        "stock_outs": sorted(outs, key=lambda o: (o["worker"], o["from"])),
    }


# --- training and pay ---------------------------------------------------------------


def _training(fixtures: dict, step: TrainingStep, workers: list[str], first: dt.date, seed: int) -> dict:
    modules: list[dict] = []
    assessments: list[dict] = []
    rows = {r["username"]: r for r in fixtures["user_data"]}
    ends = first - dt.timedelta(days=step.ends_days_before)
    starts = ends - dt.timedelta(days=step.days - 1)
    first_try = _shares(workers, step.first_try_pass_share, f"{seed}:training")
    for worker in workers:
        rng = random.Random(f"{seed}:training:{worker}")
        done = dt.datetime.combine(starts, dt.time(8, rng.randrange(60)), tzinfo=dt.UTC)
        for n, module in enumerate(step.modules):
            day = starts + dt.timedelta(days=n * step.days // len(step.modules))
            if done.date() != day:
                done = dt.datetime.combine(day, dt.time(8, rng.randrange(60)), tzinfo=dt.UTC)
            minutes = max(1, round(module.minutes * rng.uniform(0.8, 1.4)))
            done += dt.timedelta(minutes=minutes)
            modules.append(
                {
                    "username": worker,
                    "module": module.name,
                    "date": done.isoformat(),
                    "duration": f"{minutes // 60:02d}:{minutes % 60:02d}:00",
                }
            )
        scores = [rng.randint(step.passing_score, 100)]
        if worker not in first_try:
            scores.insert(0, rng.randint(max(0, step.passing_score - 30), step.passing_score - 1))
        # A second try is the next day when there is one before the campaign, else later the same day.
        spare = step.ends_days_before > 1
        for n, score in enumerate(scores):
            when = done + (dt.timedelta(days=n, minutes=20) if spare else dt.timedelta(hours=n, minutes=20))
            assessments.append(
                {
                    "username": worker,
                    "app": "learn",
                    "date": when.isoformat(),
                    "score": score,
                    "passing_score": step.passing_score,
                    "passed": score >= step.passing_score,
                }
            )
        rows[worker].update(
            user_invite_status="accepted",
            invited_date=(starts - dt.timedelta(days=2)).isoformat(),
            date_learn_started=starts.isoformat(),
            completed_learn_date=when.isoformat(),
            date_claimed=when.isoformat(),
        )
    fixtures["completed_module"], fixtures["assessment"] = modules, assessments
    return {
        "workers": len(workers),
        "modules": len(step.modules),
        "from": starts.isoformat(),
        "to": max(a["date"] for a in assessments)[:10],
        "passing_score": step.passing_score,
        "passed_first_time": len(first_try),
        "passed_second_time": len(workers) - len(first_try),
        "note": step.note,
    }


def _payments(fixtures: dict, step: PaymentStep, visits: list[dict], seed: int) -> dict:
    earned: dict[str, list[str]] = defaultdict(list)
    for v in visits:
        # Not `over_limit`: that visit is valid data, but Connect does not pay the worker for it.
        if v.get("status") == "approved":
            earned[v["username"]].append(str(v["visit_date"])[:10])
    rows = []
    for worker in sorted(earned):
        since = ""
        for pay_date in step.pay_dates:
            until = pay_date.isoformat()
            count = sum(1 for d in earned[worker] if since <= d < until)
            since = until
            if count:
                rows.append({"username": worker, "visits": count, "date_paid": until})
    confirmed = _shares([f"{r['username']} {r['date_paid']}" for r in rows], step.confirmed_share, f"{seed}:payments")
    payments = []
    for r in rows:
        amount = step.amount_per_visit * r["visits"]
        ok = f"{r['username']} {r['date_paid']}" in confirmed
        next_day = (dt.date.fromisoformat(r["date_paid"]) + dt.timedelta(days=1)).isoformat()
        payments.append(
            {
                "username": r["username"],
                "created_at": r["date_paid"],
                "amount": f"{amount:.2f}",
                "amount_usd": f"{amount:.2f}" if step.currency == "USD" else None,
                "date_paid": r["date_paid"],
                "payment_unit": None,
                "confirmed": ok,
                "confirmation_date": next_day if ok else None,
            }
        )
    for row in fixtures["user_data"]:
        row["payment_accrued"] = float(step.amount_per_visit * len(earned.get(row["username"]) or []))
    if isinstance(fixtures.get("opportunity"), dict):
        fixtures["opportunity"]["currency"] = step.currency
    fixtures["payment"] = payments
    return {
        "currency": step.currency,
        "amount_per_visit": f"{step.amount_per_visit:.2f}",
        "approved_visits": sum(len(d) for d in earned.values()),
        "earned": f"{step.amount_per_visit * sum(len(d) for d in earned.values()):.2f}",
        "paid": f"{sum((Decimal(p['amount']) for p in payments), Decimal(0)):.2f}",
        "payments": len(payments),
        "confirmed": sum(1 for p in payments if p["confirmed"]),
        "workers_paid": len({p["username"] for p in payments}),
        "note": step.note,
    }


# --- shared -------------------------------------------------------------------------


def _shares(members: list[str], share: float, stream: str) -> set[str]:
    """``share`` of ``members``, to the nearest whole one: the declared figure is the one a reader counts."""
    return set(random.Random(stream).sample(sorted(members), round(share * len(members))))


def _span(visits: list[dict]) -> tuple[dt.date, dt.date]:
    days = sorted(str(v["visit_date"])[:10] for v in visits)
    return dt.date.fromisoformat(days[0]), dt.date.fromisoformat(days[-1])


def _in_order(visits: list[dict]) -> list[dict]:
    return sorted(visits, key=lambda v: (str(v["visit_date"]), v.get("date_created") or "", str(v["id"])))


def _rebuild_workers(fixtures: dict, visits: list[dict]) -> None:
    """Each worker's last day of work, after visits were added or removed. Nothing else on their row moves."""
    rows = fixtures.get("user_data") or []
    if not rows:
        rows = fixtures["user_data"] = [{"username": u, "name": u} for u in sorted({v["username"] for v in visits})]
    last: dict[str, str] = {}
    for v in visits:
        last[v["username"]] = max(last.get(v["username"], ""), str(v["visit_date"]))
    for row in rows:
        row["last_active"] = last.get(row["username"])
