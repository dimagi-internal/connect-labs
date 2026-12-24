"""Acting on what the monitor shows: watch an enumerator, take one off the study, redo interviews.

The monitor and the back checks say whose work is in doubt. These are the steps a study takes next,
after IPA's back-check action plan (warn and check more; then stop the person and redo the work):

* **watch**: later back-check draws take extra ones of this enumerator's interviews;
* **take off**: they stop, and every household planned for them that nobody has visited is dealt to
  other people, day by day, never past the interviews-a-day cap;
* **redo**: their interviews that no back check has confirmed go out again as new visits, by somebody
  else. The first interview is kept. The redone one takes its place in the results, and a doubtful
  interview that could not be redone is left out of them.

Everything here is pure; ``actions.py`` previews, saves and sends it to Connect. What was decided, when
and why is kept on the study (``recurring.team_log``), with what it changed, so a simulation can rewind.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from connect_labs.microplans.followup import recurring as rec
from connect_labs.microplans.followup import survey, workplan

WATCHED, OFF = "watched", "off"
#: Ends a redo's work-area id. It keeps the household's own prefix, which is what the survey app's list
#: filters on, and cannot reuse the first id: Connect counts that work area as visited.
REDO_SUFFIX = "R"


class TeamError(ValueError):
    pass


def _same(a, b) -> bool:
    return rec.same_person(a, b)


def team_log(block: dict) -> list[dict]:
    return list((block.get("recurring") or {}).get("team_log") or [])


def status(block: dict) -> dict[str, dict]:
    """Where each enumerator somebody has acted on stands now: ``{name: {status, since, note}}``."""
    out = {}
    for entry in team_log(block):
        if entry.get("status"):
            out[entry["enumerator"]] = {k: entry.get(k) for k in ("status", "at", "note")}
    return out


def watched(block: dict) -> set[str]:
    return {name for name, s in status(block).items() if s["status"] == WATCHED}


def off(block: dict) -> dict[str, str]:
    """Who has been taken off the study, and when."""
    return {name: s["at"] for name, s in status(block).items() if s["status"] == OFF}


def redo_rows(block: dict) -> list[dict]:
    return list(block.get("redo_key") or [])


def redo_entry(block: dict) -> dict:
    """The work plan of the redone interviews: ``{starts_at, plan}``, or ``{}``."""
    return dict((block.get("recurring") or {}).get("redo_plan") or {})


# --- dealing households to people, by date --------------------------------------------------------------


def _base(batch: dict, entry: dict):
    return entry.get("starts_at") or batch.get("issued_at")


def _day_of(base, when: date) -> int:
    """The field-day number of ``when`` counted from ``base`` (the inverse of ``recurring._field_date``)."""
    n = 1
    while rec._field_date(base, n).date() < when:
        n += 1
    return n


def _field_days_after(when: date):
    d = when
    while True:
        d += timedelta(days=1)
        if d.weekday() != 6:
            yield d


def deal(groups: list[tuple[date, list[dict]]], people: list[str], busy: Counter, cap: int) -> list[dict]:
    """Deal rows to ``people``: ``[{household_id, enumerator, date}]``.

    ``groups`` are ``(not before the day after this date, rows)``, dealt in order. Within one, rows are
    split by where they are and walked as one route; each goes on its person's first field day that has
    room under ``cap``. ``busy`` counts what everybody already has per ``(person, date)``, and is added to."""
    out = []
    for after, rows in groups:
        if not rows:
            continue
        load = {p: sum(n for (who, d), n in busy.items() if who == p and d > after) for p in people}
        # The biggest share of the places goes to whoever has least to do.
        parts = sorted(workplan.territories(rows, len(people)), key=len, reverse=True)
        for person, part in zip(sorted(people, key=lambda p: (load[p], people.index(p))), parts):
            days = _field_days_after(after)
            day = next(days)
            for row in workplan.tour(part):
                while busy[(person, day)] >= cap:
                    day = next(days)
                busy[(person, day)] += 1
                out.append({"household_id": row["id"], "enumerator": person, "date": day})
    return out


def _measured(days: dict[tuple[str, int], list[str]], points: dict[str, dict], thresholds: dict) -> dict:
    """A work plan (``workplan.plan_batch``'s shape) from who goes where on which day."""
    made = {"assignments": [], "days": []}
    for (name, day), ids in sorted(days.items()):
        pts = [(float(points[h]["lat"]), float(points[h]["lon"])) for h in ids]
        made["days"].append(
            {
                "enumerator": name,
                "day": day,
                "households": list(ids),
                **workplan.day_measures(pts, len(ids), thresholds),
                "path": [[round(p[1], 6), round(p[0], 6)] for p in pts],
            }
        )
        for order, h in enumerate(ids, start=1):
            made["assignments"].append({"household_id": h, "enumerator": name, "day": day, "order": order})
    made["assignments"].sort(key=lambda a: a["household_id"])
    made["enumerators"] = [
        {
            "enumerator": name,
            "households": sum(len(d["households"]) for d in made["days"] if d["enumerator"] == name),
            "days": max(d["day"] for d in made["days"] if d["enumerator"] == name),
            "route_km": round(sum(d["route_km"] for d in made["days"] if d["enumerator"] == name), 2),
        }
        for name in sorted({name for name, _ in days})
    ]
    return {
        **made,
        "thresholds": thresholds,
        "threshold_source": workplan.THRESHOLD_SOURCE,
        "flagged_days": sum(1 for d in made["days"] if d["status"] == "flag"),
        "review_days": sum(1 for d in made["days"] if d["status"] == "review"),
    }


def _entries(block: dict) -> list[tuple[dict, dict, bool]]:
    """``(batch, its work plan as it stands, unlocked?)``, in order, for every batch that has one."""
    recurring = block["recurring"]
    dealt = recurring.get("assignments") or {}
    planned = (recurring.get("full_plan") or {}).get("batches") or {}
    out = []
    for b in sorted(recurring.get("batches") or [], key=lambda b: int(b["number"])):
        n = str(int(b["number"]))
        entry = dealt.get(n) or (planned.get(n) if not b.get("issued_at") else None)
        if entry:
            out.append((b, entry, bool(b.get("issued_at"))))
    return out


def _busy(block: dict, without: str | None = None) -> Counter:
    busy = Counter()
    plans = [(_base(b, e), e["plan"]) for b, e, _ in _entries(block)]
    if redo_entry(block):
        plans.append((redo_entry(block)["starts_at"], redo_entry(block)["plan"]))
    for base, plan in plans:
        for d in plan["days"]:
            if not _same(d["enumerator"], without):
                busy[(d["enumerator"], rec._field_date(base, int(d["day"])).date())] += len(d["households"])
    return busy


def team(block: dict) -> list[str]:
    """Everybody with interviews planned who is still on the study."""
    gone = off(block)
    names = dict.fromkeys(d["enumerator"] for _, e, _ in _entries(block) for d in e["plan"]["days"])
    return [n for n in names if not any(_same(n, g) for g in gone)]


def known(block: dict, enumerator, visits: list[dict] = ()) -> str:
    """The enumerator's name as the study has it: in its work plan, or on its visits (an organisation may
    assign in Connect itself, and then Labs has no plan)."""
    name = str(enumerator or "").strip()
    if not name:
        raise TeamError("Say which enumerator.")
    everybody = {d["enumerator"] for _, e, _ in _entries(block) for d in e["plan"]["days"]} | set(status(block))
    everybody |= {str(v["enumerator"]) for v in visits if v.get("enumerator")}
    found = next((n for n in everybody if _same(n, name)), None)
    if found is None:
        raise TeamError(
            f"{name} has no interviews planned or done on this study. It has: "
            f"{', '.join(sorted(everybody)) or 'nobody yet'}."
        )
    return found


def _receivers(block: dict, name: str, people: list[str] | None) -> list[str]:
    chosen = list(dict.fromkeys(str(p).strip() for p in people or [] if str(p).strip()))
    chosen = chosen or [n for n in team(block) if not _same(n, name)]
    gone = off(block)
    bad = [p for p in chosen if _same(p, name) or any(_same(p, g) for g in gone)]
    if bad:
        raise TeamError(f"{', '.join(bad)} cannot take these households: they are off the study or being taken off.")
    if not chosen:
        raise TeamError("Nobody is left to take these households: name somebody (`enumerators`).")
    return chosen


# --- taking somebody off ------------------------------------------------------------------------------


#: The interviews to do again, among the batches in a handover.
REDO = "redo"


def plan_handover(
    block: dict,
    visits: list[dict],
    enumerator,
    people: list[str] | None,
    at: datetime,
    visited_in_connect: set[str] = frozenset(),
) -> dict:
    """Who takes over ``enumerator``'s households that nobody has visited, the ones they were to interview
    again among them. Changes nothing.

    Returns ``{enumerator, people, moved, unlocked (the ones already on a phone), entries: {batch number:
    new work plan entry}, rows + entry (the redo ones, when they had some), last_day}``."""
    name = known(block, enumerator, visits)
    if name in off(block):
        raise TeamError(f"{name} is already off the study.")
    visited = {v.get("household_id") for v in visits} | set(visited_in_connect)
    points = {r["id"]: r for r in [*(block.get("key") or []), *redo_rows(block)]}
    entries = [(int(b["number"]), {**e, "starts_at": _base(b, e)}, e, unlocked) for b, e, unlocked in _entries(block)]
    if redo_entry(block):
        entries.append((REDO, redo_entry(block), redo_entry(block), True))
    theirs = [a for _, e, _, _ in entries for a in e["plan"]["assignments"] if _same(a["enumerator"], name)]
    # Somebody with nothing left to visit needs nobody to take over.
    left = any(a["household_id"] not in visited for a in theirs)
    people = _receivers(block, name, people) if left or people else []
    groups, batch_of = [], {}
    for number, entry, _, _ in entries:
        ids = [
            a["household_id"]
            for a in entry["plan"]["assignments"]
            if _same(a["enumerator"], name) and a["household_id"] not in visited
        ]
        # Not before the day after the decision, nor before the batch opens.
        opens = rec._field_date(entry["starts_at"], 1).date() - timedelta(days=1)
        groups.append((max(at.date(), opens), [points[h] for h in ids if h in points]))
        batch_of.update({h: number for h in ids})
    cap = workplan.THRESHOLDS["interviews_per_day"]
    dealt = deal(groups, people, _busy(block, without=name), cap)
    given = {a["household_id"]: a for a in dealt}
    new_entries = {}
    for number, entry, kept, _ in entries:
        mine = [a for a in dealt if batch_of[a["household_id"]] == number]
        if not mine:
            continue
        days: dict[tuple[str, int], list[str]] = defaultdict(list)
        for d in entry["plan"]["days"]:
            keep = [h for h in d["households"] if h not in given]
            if keep:
                days[(d["enumerator"], int(d["day"]))] += keep
        for a in mine:
            days[(a["enumerator"], _day_of(entry["starts_at"], a["date"]))].append(a["household_id"])
        new_entries[str(number)] = {
            **kept,
            "enumerators": list(dict.fromkeys([*(kept.get("enumerators") or []), *people])),
            "plan": _measured(days, points, kept["plan"].get("thresholds") or workplan.THRESHOLDS),
        }
    again = new_entries.pop(REDO, None)
    open_now = {number for number, _, _, unlocked in entries if unlocked}
    return {
        **({"rows": _labelled(redo_rows(block), dealt), "entry": again} if again else {}),
        "enumerator": name,
        "people": people,
        "moved": len(dealt),
        "unlocked": [h for h in given if batch_of[h] in open_now],
        "entries": new_entries,
        "shares": dict(Counter(a["enumerator"] for a in dealt)),
        "last_day": max((a["date"] for a in dealt), default=None),
        "assignments": dealt,
    }


def _labelled(rows: list[dict], dealt: list[dict]) -> list[dict]:
    """Redo ``rows`` with the visit day a person reads in Connect, for the ones just dealt."""
    when = {a["household_id"]: a["date"] for a in dealt}
    return [
        {**r, "visit_label": f"{when[r['id']]:%Y-%m-%d %a}, interview again"} if r["id"] in when else r for r in rows
    ]


def to_send_again(
    block: dict, action: str, enumerator, visits: list[dict], visited_in_connect: set[str]
) -> list[dict]:
    """The assignments an earlier ``action`` about ``enumerator`` made that somebody still has to visit, as
    they stand now: what to send when Connect did not take them the first time."""
    ids = {
        h
        for e in team_log(block)
        if e.get("action") == action and _same(e.get("enumerator"), enumerator)
        for h in e.get("households") or []
    } - ({v.get("household_id") for v in visits} | set(visited_in_connect))
    plans = [(_base(b, e), e["plan"]) for b, e, unlocked in _entries(block) if unlocked]
    if redo_entry(block):
        plans.append((redo_entry(block)["starts_at"], redo_entry(block)["plan"]))
    return [
        {**a, "date": rec._field_date(base, int(a["day"])).date()}
        for base, plan in plans
        for a in plan["assignments"]
        if a["household_id"] in ids
    ]


# --- redoing interviews -------------------------------------------------------------------------------


def confirmed_interviews(block: dict, survey_visits: list[dict], backcheck_visits: list[dict]) -> set[str]:
    """Households where a back check heard that the interview happened and every fact matched. On a form
    that does not ask whether anybody came, every answer must match."""
    first = rec.latest_visits(survey_visits)
    done = rec.latest_visits(backcheck_visits)
    out = set()
    for row in rec.live_backcheck_rows(block.get("backcheck_key") or []):
        bc = (done.get(row["id"]) or {}).get("answers") or {}
        was = (first.get(row["household_id"]) or {}).get("answers") or {}
        if bc.get("reached") != survey.YES or row.get("why") == rec.MISSED:
            continue
        asked = rec.FACT_QUESTIONS
        if rec.INTERVIEWED not in bc:
            # An older form never asked whether anybody came: then everything it did ask must match.
            asked = [q for q, _ in rec.STABLE_QUESTIONS]
        elif bc[rec.INTERVIEWED] != survey.YES:
            continue
        both = [q for q in asked if rec._answered(was, q) and rec._answered(bc, q)]
        if both and all(was[q] == bc[q] for q in both):
            out.add(row["household_id"])
    return out


def plan_redo(
    block: dict,
    survey_visits: list[dict],
    backcheck_visits: list[dict],
    enumerator,
    people: list[str] | None,
    at: datetime,
) -> dict:
    """The new visits that would replace ``enumerator``'s unconfirmed interviews. Changes nothing.

    Returns ``{enumerator, people, interviews, confirmed (kept as they are), new (the new visits), rows
    (all of them so far), entry (their work plan), last_day}``."""
    name = known(block, enumerator, survey_visits)
    already = {r["household_id"] for r in redo_rows(block)}
    keep = confirmed_interviews(block, survey_visits, backcheck_visits)
    points = {r["id"]: r for r in block.get("key") or []}
    theirs = sorted(
        hid
        for hid, v in rec.latest_visits(survey_visits).items()
        if hid in points and _same(v.get("enumerator"), name) and (v.get("answers") or {}).get("reached") == survey.YES
    )
    wanted = [h for h in theirs if h not in keep and h not in already]
    if not wanted:
        raise TeamError(f"{name} has no interview left to redo.")
    people = _receivers(block, name, people)
    occupied = rec.occupied_cells([*(block.get("key") or []), *redo_rows(block)])
    rows = []
    for hid in wanted:
        home = points[hid]
        cell = rec.free_cell(home["lat"], home["lon"], occupied)
        occupied.add(cell)
        rows.append(
            {
                **{k: home.get(k) for k in ("quarter", "batch", "lat", "lon", "ward")},
                "id": f"{hid}{REDO_SUFFIX}",
                "household_id": hid,
                "enumerator": name,
                "cell": [int(cell[0]), int(cell[1])],
                "opened_at": at.isoformat(),
            }
        )
    cap = workplan.THRESHOLDS["interviews_per_day"]
    dealt = deal([(at.date(), rows)], people, _busy(block), cap)
    before = redo_entry(block)
    base = before.get("starts_at") or at.isoformat()
    days: dict[tuple[str, int], list[str]] = defaultdict(list)
    for d in (before.get("plan") or {}).get("days") or []:
        days[(d["enumerator"], int(d["day"]))] += d["households"]
    for a in dealt:
        days[(a["enumerator"], _day_of(base, a["date"]))].append(a["household_id"])
    rows = _labelled(rows, dealt)
    everything = {r["id"]: r for r in [*redo_rows(block), *rows]}
    return {
        "enumerator": name,
        "people": people,
        "interviews": len(theirs),
        "confirmed": len([h for h in theirs if h in keep]),
        "new": rows,
        "rows": list(everything.values()),
        "entry": {"starts_at": base, "plan": _measured(days, everything, dict(workplan.THRESHOLDS))},
        "last_day": max(a["date"] for a in dealt),
        "assignments": dealt,
    }


def effective(block: dict, survey_visits: list[dict]) -> dict:
    """The interviews the results stand on, once some were redone.

    Returns ``{first, visits, doubtful, redone, refused}``: ``first`` the visits as first recorded (no
    redone ones); ``visits`` with each redone interview in its first one's place; ``doubtful`` the
    households whose interview is in doubt and has not been replaced, ``tried`` those of them where the
    second visit found nobody or was refused."""
    home_of = {r["id"]: r["household_id"] for r in redo_rows(block)}
    first = [v for v in survey_visits if v.get("household_id") not in home_of]
    again = {home_of[hid]: v for hid, v in rec.latest_visits(survey_visits).items() if hid in home_of}
    good = {h: v for h, v in again.items() if (v.get("answers") or {}).get("reached") == survey.YES}
    visits = [v for v in first if v.get("household_id") not in good]
    visits += [{**v, "household_id": h, "redone": True} for h, v in good.items()]
    doubtful = set(home_of.values()) - set(good)
    return {
        "first": first,
        "visits": visits,
        "doubtful": doubtful,
        "redone": set(good),
        "tried": {h for h in again if h in doubtful},
    }


def summary(block: dict, survey_visits: list[dict]) -> dict:
    """What the monitor shows about the people acted on: who, when, why, and how the redoing goes."""
    done = effective(block, survey_visits)
    rows = redo_rows(block)
    return {
        "log": [{k: v for k, v in e.items() if k not in ("before", "households")} for e in team_log(block)],
        "status": status(block),
        "redo": (
            {
                "opened": len(rows),
                "redone": len(done["redone"]),
                "not_possible": len(done["tried"]),
                "to_go": len(rows) - len(done["redone"]) - len(done["tried"]),
            }
            if rows
            else None
        ),
    }
