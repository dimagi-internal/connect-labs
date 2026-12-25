"""The ordinary trouble of a simulated campaign, and what a supervisor does about it.

A round where everybody works every day and every visit is sound shows none of what a campaign's checks
are for. Four things go wrong here, each only where declared:

* ``rain``: nobody goes out. The day's visits are made on each worker's next day of work, and everything
  after them moves too, so the round ends later.
* ``sick``: one worker is off for some days. A colleague may take some of each day's visits; the rest wait.
* ``late_sync``: a phone out of signal. The visits were made on their day, but arrive when it syncs.
* ``corner_cutter``: a worker sends made-up visits, all from one spot within minutes. Connect flags each
  (``location``, its own rule); on ``found_on`` the supervisor rejects them, and the worker stops, or
  comes back on ``back_on``. Nobody saw those children, so a second pass goes back for them.

``last_day`` is when the round has to stop: a visit pushed past it is not made.

Pure: visits are changed in place, and ``restore`` puts back exactly what ``Changes`` recorded.
"""

from __future__ import annotations

import copy
import datetime as dt
import random
from collections import defaultdict
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from .plan_walk import _swap
from .visit_patch import _move_visit

#: Connect's own code and wording (commcare_connect/utils/flags.py).
TOO_CLOSE = {"flags": [["location", "Visit location is too close to another visit"]]}


class _Event(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Sick(_Event):
    worker: str
    start: dt.date = Field(alias="from")
    to: dt.date
    covered_by: str | None = None
    # The most of the sick worker's visits a colleague adds to their own day.
    cover_visits_per_day: PositiveInt | None = None

    @model_validator(mode="after")
    def _makes_sense(self):
        if self.to < self.start:
            raise ValueError("a sick worker's `to` is before `from`")
        if bool(self.covered_by) != bool(self.cover_visits_per_day):
            raise ValueError("covered_by and cover_visits_per_day go together")
        if self.covered_by == self.worker:
            raise ValueError("a sick worker cannot cover for themselves")
        return self


class LateSync(_Event):
    worker: str
    start: dt.date = Field(alias="from")
    to: dt.date
    synced: dt.date

    @model_validator(mode="after")
    def _makes_sense(self):
        if not self.start <= self.to <= self.synced:
            raise ValueError("late_sync needs from <= to <= synced")
        return self


class CornerCutter(_Event):
    worker: str
    start: dt.date = Field(alias="from")
    # The share of the worker's visits between `from` and `found_on` that are made up.
    share: float = Field(gt=0, le=1)
    found_on: dt.date
    # The day they work again. None: they do not, and the rest of their visits are not made.
    back_on: dt.date | None = None

    @model_validator(mode="after")
    def _makes_sense(self):
        if self.found_on <= self.start:
            raise ValueError("corner_cutter: found_on must be after `from`")
        if self.back_on and self.back_on <= self.found_on:
            raise ValueError("corner_cutter: back_on must be after found_on")
        return self


class FieldEventsStep(_Event):
    note: str = Field(min_length=3)  # where these come from: a source, or "assumption"
    rain: list[dt.date] = []
    sick: list[Sick] = []
    late_sync: list[LateSync] = []
    corner_cutter: list[CornerCutter] = []
    last_day: dt.date | None = None

    @model_validator(mode="after")
    def _something_happens(self):
        if not (self.rain or self.sick or self.late_sync or self.corner_cutter):
            raise ValueError("field_events declares no event")
        cutters = [c.worker for c in self.corner_cutter]
        if len(set(cutters)) != len(cutters):
            raise ValueError("corner_cutter names one worker twice")
        return self

    @property
    def stopped(self) -> set[str]:
        """Workers who do not work again."""
        return {c.worker for c in self.corner_cutter if c.back_on is None}


class Changes:
    """What each changed visit said before, kept as the few values that differ."""

    def __init__(self):
        self._before: dict[str, dict] = {}
        self._now: dict[str, dict] = {}

    def of(self, visit: dict) -> dict:
        """``visit``, about to be changed."""
        key = str(visit["id"])
        if key not in self._before:
            self._before[key] = copy.deepcopy(visit)
            self._now[key] = visit
        return visit

    def recorded(self) -> dict[str, list]:
        out = {key: _differences(before, self._now[key]) for key, before in self._before.items()}
        return {key: diff for key, diff in out.items() if diff}


def _differences(before, now, path=()) -> list:
    if isinstance(before, dict) and isinstance(now, dict) and before.keys() == now.keys():
        return [d for k in before for d in _differences(before[k], now[k], (*path, k))]
    if isinstance(before, list) and isinstance(now, list) and len(before) == len(now):
        return [d for i in range(len(before)) for d in _differences(before[i], now[i], (*path, i))]
    return [] if before == now else [[list(path), before]]


def restore(visits: list[dict], recorded: dict[str, list] | None) -> None:
    """Put every changed visit back as it was, in place."""
    if not recorded:
        return
    for visit in visits:
        for path, value in recorded.get(str(visit.get("id"))) or []:
            if not path:
                visit.clear()
                visit.update(copy.deepcopy(value))
                continue
            node = visit
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = copy.deepcopy(value)


def apply_events(
    visits: list[dict], step: FieldEventsStep, changes: Changes, *, seed: int
) -> tuple[list[dict], list[dict], set[str], dict[str, Any]]:
    """``(visits made, visits not made, ids of made-up visits, report)``."""
    by_worker: dict[str, list[dict]] = defaultdict(list)
    for v in visits:
        by_worker[v["username"]].append(v)
    _check(step, by_worker)
    # A day of the week nobody works on (a Friday) stays a day off when visits move.
    weekdays = {_day(v).weekday() for v in visits}
    report: dict[str, Any] = {"note": step.note}

    away = {w: _away(step, w) for w in by_worker}
    covered: list[dict] = []
    if step.sick:
        report["sick"] = [_cover(by_worker[event.worker], event, changes, covered, away) for event in step.sick]
    moved, lost = 0, []
    taken = {str(v["id"]) for v in covered}
    for worker, mine in by_worker.items():
        n, late = _slip([v for v in mine if str(v["id"]) not in taken], away[worker], weekdays, step, changes)
        moved += n
        lost += late
    if step.rain:
        report["rain"] = {"days": [d.isoformat() for d in sorted(step.rain)]}
    report["visits_moved_later"] = moved

    gone = {str(v["id"]) for v in lost}
    made_up: set[str] = set()
    if step.corner_cutter:
        report["corner_cutter"] = []
        for event in step.corner_cutter:
            mine = [v for v in visits if v["username"] == event.worker and str(v["id"]) not in gone]
            invented, entry = _made_up(mine, event, changes, seed)
            made_up |= invented
            if event.back_on is None:
                unmade = [v for v in mine if _day(v) >= event.found_on]
                lost += unmade
                gone |= {str(v["id"]) for v in unmade}
                entry["visits_not_made"] = len(unmade)
            report["corner_cutter"].append(entry)
    if step.late_sync:
        report["late_sync"] = [
            _late([v for v in visits if v["username"] == event.worker and str(v["id"]) not in gone], event, changes)
            for event in step.late_sync
        ]
    report["visits_not_made"] = len(lost)
    kept = [v for v in visits if str(v["id"]) not in gone]
    report["last_day"] = max((_day(v) for v in kept), default=None)
    report["last_day"] = report["last_day"].isoformat() if report["last_day"] else None
    return kept, lost, made_up - gone, report


def _day(visit: dict) -> dt.date:
    return dt.date.fromisoformat(str(visit["visit_date"])[:10])


def _check(step: FieldEventsStep, by_worker: dict[str, list[dict]]) -> None:
    named = {e.worker for e in (*step.sick, *step.late_sync, *step.corner_cutter)}
    named |= {e.covered_by for e in step.sick if e.covered_by}
    if unknown := sorted(named - set(by_worker)):
        raise ValueError(f"field_events names workers with no visits here: {', '.join(unknown)}")
    for event in step.corner_cutter:
        if event.start <= min(_day(v) for v in by_worker[event.worker]):
            raise ValueError(
                f"corner_cutter: {event.worker} cannot start on their first day, when the supervisor goes along"
            )


def _away(step: FieldEventsStep, worker: str):
    """Whether ``worker`` is off on a day."""
    off = [(e.start, e.to) for e in step.sick if e.worker == worker]
    off += [
        (e.found_on, e.back_on - dt.timedelta(days=1)) for e in step.corner_cutter if e.worker == worker and e.back_on
    ]
    rain = set(step.rain)
    return lambda day: day in rain or any(a <= day <= b for a, b in off)


def _slip(mine: list[dict], away, weekdays: set[int], step: FieldEventsStep, changes: Changes):
    """Each day's visits on the first free day at or after it, in order: ``(how many moved, those not made)``."""
    days: dict[dt.date, list[dict]] = defaultdict(list)
    for v in mine:
        days[_day(v)].append(v)
    if not any(away(day) for day in days):
        return 0, []
    moved, lost, free = 0, [], None
    for day in sorted(days):
        to = max(day, free) if free else day
        while away(to) or to.weekday() not in weekdays:
            to += dt.timedelta(days=1)
        free = to + dt.timedelta(days=1)
        if to == day:
            continue
        for v in days[day]:
            if step.last_day and to > step.last_day:
                lost.append(v)
                continue
            _redate(changes.of(v), to)
            moved += 1
    return moved, lost


def _redate(visit: dict, day: dt.date) -> None:
    # Imported here: campaign_steps imports this module.
    from .campaign_steps import _shift_dates

    if isinstance(visit.get("form_json"), dict):
        visit["form_json"] = _shift_dates(visit["form_json"], day - _day(visit))
    _move_visit(visit, day.isoformat())


def _cover(mine: list[dict], event: Sick, changes: Changes, covered: list[dict], away: dict) -> dict:
    """A colleague makes some of each day's visits, that day."""
    off = [v for v in mine if event.start <= _day(v) <= event.to]
    took: dict[dt.date, int] = defaultdict(int)
    if event.covered_by:
        for v in sorted(off, key=_sent):
            if away[event.covered_by](_day(v)) or took[_day(v)] >= event.cover_visits_per_day:
                continue
            took[_day(v)] += 1
            changes.of(v)["username"] = event.covered_by
            if isinstance(v.get("form_json"), dict):
                v["form_json"] = _swap(v["form_json"], event.worker, event.covered_by)
            covered.append(v)
    return {
        "worker": event.worker,
        "from": event.start.isoformat(),
        "to": event.to.isoformat(),
        "covered_by": event.covered_by,
        "visits_covered": sum(took.values()),
        "visits_waiting": len(off) - sum(took.values()),
    }


def _made_up(mine: list[dict], event: CornerCutter, changes: Changes, seed: int) -> tuple[set[str], dict]:
    window = sorted((v for v in mine if event.start <= _day(v) < event.found_on), key=_sent)
    rng = random.Random(f"{seed}:corner-cutter:{event.worker}")
    chosen = {str(v["id"]) for v in rng.sample(window, round(event.share * len(window)))}
    by_day: dict[dt.date, list[dict]] = defaultdict(list)
    for v in window:
        if str(v["id"]) in chosen:
            by_day[_day(v)].append(v)
    for day, invented in by_day.items():
        spot = next((v["location"] for v in invented if len(str(v.get("location") or "").split()) >= 2), None)
        sent = _sent(invented[0])
        for v in invented:
            changes.of(v)
            if spot and len(str(v.get("location") or "").split()) >= 2:
                old = v["location"]
                v["location"] = spot
                if isinstance(v.get("form_json"), dict):
                    v["form_json"] = _swap(v["form_json"], old, spot)
            if sent:
                v["date_created"] = sent
                sent = (dt.datetime.fromisoformat(sent) + dt.timedelta(minutes=rng.randint(1, 3))).isoformat()
            looked = dt.datetime.combine(event.found_on, dt.time(10), tzinfo=dt.UTC).isoformat()
            v.update(
                status="rejected",
                review_status="rejected",
                flagged=True,
                flag_reason=copy.deepcopy(TOO_CLOSE),
                status_modified_date=looked,
                review_created_on=looked,
            )
    return chosen, {
        "worker": event.worker,
        "from": event.start.isoformat(),
        "found_on": event.found_on.isoformat(),
        "back_on": event.back_on.isoformat() if event.back_on else None,
        "visits_in_that_time": len(window),
        "made_up_and_rejected": len(chosen),
    }


def _late(mine: list[dict], event: LateSync, changes: Changes) -> dict:
    waiting = [v for v in mine if event.start <= _day(v) <= event.to]
    for v in waiting:
        if not v.get("date_created"):
            continue
        changes.of(v)
        made = dt.datetime.fromisoformat(str(v["date_created"]))
        came = made + (event.synced - _day(v))
        v["date_created"] = came.isoformat()
        for key in ("status_modified_date", "review_created_on"):
            # Nobody reviews a visit before it arrives; a review later than that keeps its time.
            if v.get(key) and (seen := dt.datetime.fromisoformat(str(v[key]))) < came:
                v[key] = (came + (seen - made)).isoformat()
    return {
        "worker": event.worker,
        "from": event.start.isoformat(),
        "to": event.to.isoformat(),
        "synced": event.synced.isoformat(),
        "visits_arrived_late": len(waiting),
    }


def _sent(visit: dict) -> str:
    return str(visit.get("date_created") or "")
