"""Simulated fieldwork for a recurring study with a work plan: what a real team would send, day by day.

For labs-only synthetic programmes. Every household has one true story. An honest interview hears it with
the odd slip; a back check and a redone interview hear it again, sometimes from another adult; an invented
interview never hears it. So a back check disagrees because of what happened in the field, not because a
number says it should, and what the study does about it (``team.py``) changes what comes next.

The rates and where they come from (``RATES``) are assumptions about a survey like this one, not findings.
``EVENTS`` are the ordinary troubles of fieldwork: a day lost to rain, somebody ill, a phone that syncs
late, and how somebody works (``corner_cutter``).

Every chance is drawn from its own generator, seeded by the household and what is being decided. So the
same inputs give the same visits, and stepping time forward, handing households over or redoing interviews
never changes a visit already made.
"""

from __future__ import annotations

import random
from collections import defaultdict
from datetime import date, datetime, timedelta

from connect_labs.microplans.followup import recurring as rec
from connect_labs.microplans.followup import survey, workplan

#: The one who cuts corners when the caller does not say who does.
CUTS_CORNERS = rec.SIM_CARELESS
CORNER_CUTTER = "corner_cutter"

EVENTS = ("rain", "sick", "late_sync", CORNER_CUTTER)

RATES = {
    # South Africa's National Income Dynamics Study, wave 2 (Finn and Ranchhod, World Bank Economic Review
    # 2017): of 781 suspect households reached again, 234 were sound, 223 partly made up, 322 wholly.
    "cutter_sound": 0.30,
    "cutter_partial": 0.29,
    # Same study: 210 of the 991 households to verify could not be reached again (21%).
    "redo_not_possible": 0.21,
    # Assumed: an honest fact differs when a respondent miscounts, more when another adult answers.
    "fact_slip": 0.02,
    "fact_slip_other_adult": 0.05,
    # Assumed: what the programme did months ago is remembered less well.
    "outcome_slip": 0.05,
    "outcome_slip_other_adult": 0.15,
    "other_adult_answers": 0.25,
    # Assumed: another adult may not know that somebody came, or say nobody did.
    "honest_unsure": 0.05,
    "honest_denied": 0.02,
    "invented_denied": 0.85,
    "slips_a_day": 0.05,
    "found_on_return": 0.5,
    "backcheck_away": 0.12,
    "backcheck_late": 0.12,
}
#: Visits to a household before it is given up (DHS: three).
ATTEMPTS = 3
#: The most households one person gets to in a day, with the plan's six and what was left over.
DAY_MAX = 8
FIELD_START_UTC = (6, 30)
SPEED_KMH = 4.0


def _rng(seed: int, *what) -> random.Random:
    return random.Random("|".join([str(seed), *map(str, what)]))


def _as_date(value) -> date:
    return (
        value if isinstance(value, date) and not isinstance(value, datetime) else date.fromisoformat(str(value)[:10])
    )


class Calendar:
    """Who can work on which day, and when a phone's visits arrive."""

    def __init__(self, events: list[dict] | None):
        self.rain, self.sick, self.late = set(), [], []
        self.cutters: dict[str, date | None] = {}
        for e in events or []:
            kind = e.get("type")
            if kind not in EVENTS:
                raise ValueError(f"Unknown event {kind!r}; one of {', '.join(EVENTS)}.")
            if kind != "rain" and not e.get("enumerator"):
                raise ValueError(f"A {kind} event needs its `enumerator`.")
            if kind == "rain":
                self.rain.add(_as_date(e["date"]))
            elif kind == "sick":
                self.sick.append((e["enumerator"], _as_date(e["from"]), _as_date(e["to"])))
            elif kind == "late_sync":
                self.late.append((e["enumerator"], _as_date(e["from"]), _as_date(e["to"]), _as_date(e["synced"])))
            else:
                self.cutters[e["enumerator"].casefold()] = _as_date(e["from"]) if e.get("from") else None
        if events is None:
            self.cutters[CUTS_CORNERS.casefold()] = None

    def works(self, name: str, day: date) -> bool:
        return (
            day.weekday() != 6
            and day not in self.rain
            and not any(rec.same_person(n, name) and a <= day <= b for n, a, b in self.sick)
        )

    def arrives(self, name: str, finished: datetime) -> datetime:
        for n, a, b, synced in self.late:
            if rec.same_person(n, name) and a <= finished.date() <= b:
                return max(finished, finished.replace(year=synced.year, month=synced.month, day=synced.day))
        return finished

    def cuts_corners(self, name: str, day: date, first: date) -> bool:
        """Not on the first day out, when the supervisor goes along."""
        since = self.cutters.get(str(name).casefold(), False)
        return since is not False and day > first and (since is None or day >= since)


# --- what is true, and what gets written down -----------------------------------------------------------


def household(row: dict, seed: int) -> dict:
    """What an interview at this household would hear if everybody remembered everything."""
    rng = _rng(seed, row["id"], "truth")
    while True:
        answers = survey.simulate_answers(row["group"], rng)
        if answers["reached"] == survey.YES:
            return answers


def _flip(value: str) -> str:
    return {survey.YES: survey.NO, survey.NO: survey.YES}.get(value, value)


def _heard(truth: dict, rng: random.Random, facts: float, outcomes: float) -> dict:
    """``truth`` as told once: each answer slips with its kind's chance, and the skips still hold."""
    told = dict(truth)
    if "children_under5" in told and rng.random() < facts:
        options = survey._BY_ID["children_under5"]["options"]
        at = options.index(told["children_under5"])
        told["children_under5"] = options[at + 1 if at == 0 else at - 1]
    for q in ("screened", "received_rutf"):
        if q in told and rng.random() < outcomes:
            told[q] = _flip(told[q])
    return _consistent(told, rng)


def _consistent(answers: dict, rng: random.Random) -> dict:
    """``answers`` with the follow-up questions the skips call for, and no others."""
    out = {}
    fill = {"referred": survey.NO, "satisfaction": str(rng.choice((3, 4, 4, 5))), "recovered": survey.YES}
    for q in survey.QUESTIONS:
        if survey.asked(q["id"], out) and (q["id"] in answers or q["id"] in fill):
            out[q["id"]] = answers.get(q["id"], fill.get(q["id"]))
    return out


def _invented(rng: random.Random) -> dict:
    """An interview nobody gave. The enumerator does not know which group the household is in, so the
    guesses are the same everywhere."""
    answers = {"reached": survey.YES, "child_under5": survey.YES if rng.random() < 0.9 else survey.NO}
    answers["children_under5"] = rng.choice(("1", "1", "2", "2", "3"))
    answers["screened"] = survey.YES if rng.random() < 0.6 else survey.NO
    answers["referred"] = survey.YES if rng.random() < 0.3 else survey.NO
    answers["received_rutf"] = survey.YES if rng.random() < 0.3 else survey.NO
    return _consistent(answers, rng)


def _honest(row: dict, seed: int, attempt: int, rng: random.Random) -> dict:
    # Some households are hard to find at all; coming back helps with the ones nobody was home at.
    fate = _rng(seed, row["id"], "home")
    first = survey.simulate_answers(row["group"], fate)
    if first["reached"] != survey.YES:
        if attempt == 1 or first["not_reached"] != "not_home":
            return first
        if not any(fate.random() < RATES["found_on_return"] for _ in range(attempt - 1)):
            return first
    return _heard(household(row, seed), rng, RATES["fact_slip"], RATES["outcome_slip"])


CORNERS = ("sound", "partial", "invented")


def corner(hid: str, seed: int) -> str:
    """How somebody cutting corners does this household."""
    roll = _rng(seed, hid, "corner").random()
    if roll < RATES["cutter_sound"]:
        return "sound"
    return "partial" if roll < RATES["cutter_sound"] + RATES["cutter_partial"] else "invented"


# --- the survey visits ----------------------------------------------------------------------------------


def _planned_by_person(batches: list[dict], assignments: dict, redo: dict | None) -> dict[str, list[tuple]]:
    """``{enumerator: [(date, order, household id)]}`` over every unlocked batch and the redone interviews."""
    out = defaultdict(list)
    plans = []
    for b in sorted(batches, key=lambda b: int(b["number"])):
        entry = assignments.get(str(int(b["number"])))
        if b.get("issued_at") and entry and entry.get("plan"):
            # Nobody walks a batch before it is unlocked, so one unlocked late runs late.
            plans.append((max(str(b["issued_at"]), str(entry.get("starts_at") or "")), entry["plan"]))
    if redo:
        plans.append((redo["starts_at"], redo["plan"]))
    for base, plan in plans:
        for a in plan["assignments"]:
            day = rec._field_date(base, int(a["day"])).date()
            out[a["enumerator"]].append((day, int(a["order"]), a["household_id"]))
    return {name: sorted(items) for name, items in out.items()}


def survey_visits(
    rows: list[dict],
    batches: list[dict],
    assignments: dict,
    *,
    seed: int,
    completion: float = 1.0,
    events: list[dict] | None = None,
    redo_rows: list[dict] | None = None,
    redo_plan: dict | None = None,
    stopped: dict | None = None,
) -> list[dict]:
    """The team's visits along each unlocked batch's work plan, and along the redone interviews'.

    Each person walks their day's households in order from 07:30 at 4 km/h. What they do not get to, a day
    lost to rain or illness, and households with nobody home go to their next working day, up to
    ``DAY_MAX`` visits a day and ``ATTEMPTS`` tries. ``stopped`` (``{enumerator: when}``) are the ones taken
    off the study: they make no visit after that. A household nobody was home at has a visit per try
    (``arrived`` keeps the last one there was by a moment). A visit's ``received_at`` is when its phone synced."""
    calendar = Calendar(events)
    by_id = {r["id"]: r for r in rows}
    home_of = {r["id"]: by_id[r["household_id"]] for r in redo_rows or [] if r["household_id"] in by_id}
    out = []
    for name, planned in sorted(_planned_by_person(batches, assignments, redo_plan).items()):
        ends = next((str(at) for who, at in (stopped or {}).items() if rec.same_person(who, name)), None)
        ends = _as_date(ends) if ends else None
        first = planned[0][0]
        # (due, attempt, its place in the plan, household): the place keeps its own day, so the order of a
        # day never depends on what was later taken out of an earlier one.
        waiting = [(day, 1, (day, order), hid) for day, order, hid in planned]
        day, last = first, planned[-1][0] + timedelta(days=21)
        while waiting and day <= last and (ends is None or day <= ends):
            if calendar.works(name, day):
                due = sorted(w for w in waiting if w[0] <= day)
                todays, waiting = [], [w for w in waiting if w[0] > day]
                for w in due:
                    hid, attempt = w[3], w[1]
                    if hid not in by_id and hid not in home_of:
                        continue
                    if _rng(seed, hid, "never").random() >= completion:
                        continue
                    slips = attempt == 1 and w[2][0] == day and _rng(seed, hid, "slip").random() < RATES["slips_a_day"]
                    if slips or len(todays) >= DAY_MAX:
                        waiting.append((day + timedelta(days=1) if slips else w[0], attempt, w[2], hid))
                    else:
                        todays.append(w)
                for visit in _walk(name, day, todays, by_id, home_of, calendar, first, seed):
                    out.append(visit)
                    a = visit["answers"]
                    if a.get("not_reached") == "not_home" and visit.pop("attempt") < ATTEMPTS:
                        order = next(w for w in todays if w[3] == visit["household_id"])
                        waiting.append((day + timedelta(days=1), order[1] + 1, order[2], order[3]))
                    visit.pop("attempt", None)
            day += timedelta(days=1)
    return sorted(out, key=lambda v: (v["visited_at"], v["household_id"]))


def _walk(name, day, todays, by_id, home_of, calendar, first, seed):
    """One person's day: ``todays`` in order, each visit with its times and points."""
    clock_rng = _rng(seed, name, day, "start")
    clock = datetime.fromisoformat(f"{day}T00:00:00+00:00") + timedelta(
        hours=FIELD_START_UTC[0], minutes=FIELD_START_UTC[1] + clock_rng.randrange(0, 40)
    )
    cutting = calendar.cuts_corners(name, day, first)
    prev = spot = None
    for _due, attempt, _order, hid in todays:
        redone = hid in home_of
        row = home_of[hid] if redone else by_id[hid]
        rng = _rng(seed, hid, "visit", attempt)
        here = (float(row["lat"]), float(row["lon"]))
        how = corner(hid, seed) if cutting and not redone else "honest"
        if how == "invented":
            answers, minutes = _invented(rng), max(4.0, rng.gauss(8, 2))
            # Filled in without going there: the phone is still where the last real visit was.
            lat, lon = survey._jitter(*(spot or here), rng, metres=15.0)
            clock += timedelta(minutes=rng.randrange(2, 6))
        else:
            if prev is not None:
                clock += timedelta(minutes=60.0 * workplan.haversine_km(prev, here) / SPEED_KMH)
            prev = here
            clock += timedelta(minutes=rng.randrange(5, 15))  # find the household and consent
            if redone:
                roll = rng.random()
                if roll < RATES["redo_not_possible"]:
                    why = "refused" if roll < RATES["redo_not_possible"] / 2 else "not_home"
                    answers = {"reached": survey.NO, "not_reached": why}
                else:
                    answers = _heard(household(row, seed), rng, RATES["fact_slip"], RATES["outcome_slip"])
            else:
                answers = _honest(row, seed, attempt, rng)
                if how == "partial" and answers["reached"] == survey.YES:
                    # Met the family, asked the first question or two, and filled in the rest.
                    made_up = _invented(rng)
                    answers = _consistent({**made_up, "child_under5": answers["child_under5"]}, rng)
            if answers["reached"] != survey.YES:
                minutes = rng.uniform(2, 6)
            elif how == "partial":
                minutes = max(5.0, rng.gauss(12, 3))
            else:
                minutes = min(50.0, max(15.0, rng.gauss(28, 6)))
            lat, lon = spot = survey._jitter(*here, rng)
        started = clock
        clock = clock + timedelta(minutes=minutes)
        yield {
            "household_id": hid,
            "enumerator": name,
            "lat": lat,
            "lon": lon,
            "started_at": started.isoformat(),
            "visited_at": clock.isoformat(),
            "received_at": calendar.arrives(name, clock).isoformat(),
            "answers": answers,
            "attempt": attempt if not redone else ATTEMPTS,
        }


# --- the back checks ------------------------------------------------------------------------------------


def backcheck_visits(
    backcheck_rows: list[dict],
    survey_by_id: dict,
    rows: list[dict],
    backcheck_assignments: dict,
    *,
    seed: int,
    events: list[dict] | None = None,
) -> list[dict]:
    """Each drawn back check, visited on its planned day (or in the days after its draw) by somebody else.

    The family tells its own story again. Whether they say somebody came depends on whether somebody did:
    ``survey_by_id`` holds the interviews, and how a corner cutter did each one is known here. ``seed`` is
    the interviews' own: another one would be another set of families."""
    calendar = Calendar(events)
    by_id = {r["id"]: r for r in rows}
    first_day: dict[str, date] = {}
    for v in survey_by_id.values():
        day = _as_date(v["visited_at"])
        first_day[v["enumerator"]] = min(day, first_day.get(v["enumerator"], day))
    plans = {}
    for entry in backcheck_assignments.values():
        for a in (entry.get("plan") or {}).get("assignments") or []:
            plans[a["household_id"]] = a
    out = []
    for row in sorted(backcheck_rows, key=lambda r: r["id"]):
        home = by_id.get(row["household_id"])
        if home is None:
            continue
        rng = _rng(seed, row["id"], "backcheck")
        planned = plans.get(row["id"])
        day = rec._field_date(row["drawn_at"], int(planned["day"]) if planned else 1 + rng.randrange(3)).date()
        who = planned["enumerator"] if planned else f"sim-backchecker-{1 + rng.randrange(2)}"
        if rng.random() < RATES["backcheck_late"]:
            day += timedelta(days=rng.randrange(1, 4))
        away = rng.random() < RATES["backcheck_away"]
        if away:
            day += timedelta(days=1)  # they go back once
        while not calendar.works(who, day):
            day += timedelta(days=1)
        began = datetime.fromisoformat(f"{day}T00:00:00+00:00") + timedelta(
            hours=FIELD_START_UTC[0] + 1, minutes=35 * int((planned or {}).get("order") or 1) + rng.randrange(20)
        )
        done = began + timedelta(minutes=rng.uniform(8, 14))
        interview = survey_by_id.get(row["household_id"]) or {}
        name = interview.get("enumerator") or row.get("enumerator") or ""
        when = _as_date(interview["visited_at"]) if interview else day
        cut = calendar.cuts_corners(name, when, first_day.get(name, when))
        if row.get("enumerator") and not rec.same_person(row["enumerator"], name):
            cut = False  # it re-asks a redone interview, not this one
        out.append(
            {
                "household_id": row["id"],
                "enumerator": who,
                "lat": row["lat"],
                "lon": row["lon"],
                "started_at": began.isoformat(),
                "visited_at": done.isoformat(),
                "received_at": calendar.arrives(who, done).isoformat(),
                "answers": (
                    {"reached": survey.NO}
                    if away and rng.random() < 0.5
                    else _told_again(home, row, seed, rng, invented=cut and corner(home["id"], seed) == "invented")
                ),
            }
        )
    return sorted(out, key=lambda v: (v["visited_at"], v["household_id"]))


def _told_again(home: dict, row: dict, seed: int, rng: random.Random, *, invented: bool) -> dict:
    other = rng.random() < RATES["other_adult_answers"]
    roll = rng.random()
    if row.get("why") == rec.MISSED:
        # Nobody was home when the enumerator came, so most cannot say.
        came = survey.DONT_KNOW if roll < 0.55 else (survey.NO if roll < 0.58 else survey.YES)
        return {"reached": survey.YES, rec.INTERVIEWED: came}
    if invented:
        came = survey.NO if roll < RATES["invented_denied"] else survey.DONT_KNOW
    elif roll < RATES["honest_denied"]:
        came = survey.NO
    else:
        came = survey.DONT_KNOW if roll < RATES["honest_denied"] + RATES["honest_unsure"] else survey.YES
    told = _heard(
        household(home, seed),
        rng,
        RATES["fact_slip_other_adult" if other else "fact_slip"],
        RATES["outcome_slip_other_adult" if other else "outcome_slip"],
    )
    asked = {q for q, _ in rec.STABLE_QUESTIONS}
    return {"reached": survey.YES, rec.INTERVIEWED: came, **{q: v for q, v in told.items() if q in asked}}


def arrived(visits: list[dict], by: datetime | None) -> list[dict]:
    """The visits Labs would hold at ``by``: finished, and synced from the phone. One per household, the last."""
    from connect_labs.microplans.followup.service import at_or_before

    held = {}
    for v in sorted(visits, key=lambda v: v["visited_at"]):
        if at_or_before(v.get("received_at") or v["visited_at"], by):
            held[v["household_id"]] = v
    return list(held.values())
