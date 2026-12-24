"""A follow-up study's fieldwork, checked the way a gold-standard household survey is checked.

The high-frequency checks DHS, MICS, IPA, J-PAL and the World Bank's DIME run on a survey in the
field, daily and weekly (ACE research note "RUTF follow-up survey: gold-standard monitoring and
enumerator workload", 9 Dec 2026):

* progress against the plan: interviews completed per day against the work plan's target;
* response: completed / (completed + not at home + refused + not found), DHS's household response
  rate, by group, and the difference between groups (differential non-response; the What Works
  Clearinghouse's cautious boundary is 6.3 points at 10% overall attrition);
* interview length and speeding, GPS distance from the household, time of day, interviews per day,
  "don't know" answers: per enumerator, flagged against peers with IPA's 1.5 x IQR rule;
* back-check disagreement per enumerator (over 10% is J-PAL's and IPA's red flag);
* the walk: each enumerator-day's planned route and the route the GPS points actually trace,
  flagged against the work plan's thresholds (``workplan.THRESHOLDS``).

The per-enumerator speed, GPS-clustering and outcome-rate screens are the SAME algorithms the
rooftop verified-monitoring dashboard uses (``labs.synthetic.generator.core.survey_quality``), fed
this study's visits in that library's record shape.

Pure: everything comes in as plain rows; ``service.recurring_monitor`` calls ``fieldwork``.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median

from connect_labs.microplans.followup import recurring, survey, workplan

#: GPS more than this many metres from the household counts as "away". The rooftop monitoring
#: library uses 15 m (``gps_within_15m``); no published survey threshold exists (research note §a).
GPS_AWAY_M = 15.0
#: An interview shorter than this is "too short" whatever its peers do (the rooftop library's floor
#: is 4 minutes for a shorter instrument; this one is about 30).
SHORT_FLOOR_MIN = 10.0
#: Differential non-response worth a look, in points (WWC cautious boundary at 10% attrition).
DIFFERENTIAL_POINTS = 6.3
#: Back checks that disagree on more than this share flag the enumerator (J-PAL: over 10% is a red flag).
BACKCHECK_RED_FLAG = recurring.BACKCHECK_FLAG_DISAGREEMENT

NON_RESPONSE = ("not_home", "refused", "not_found")


def _dt(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    from django.utils.dateparse import parse_date, parse_datetime

    text = str(value)
    parsed = parse_datetime(text)
    if parsed is None:
        try:
            day = parse_date(text[:10])
        except ValueError:
            day = None
        parsed = datetime(day.year, day.month, day.day) if day else None
    if parsed is not None and parsed.tzinfo is None:
        # Connect's visit_date comes without a zone and its form's timeStart with one: read a bare
        # time as UTC so the two can be compared (found live on the RUTF study, 9 Dec).
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _minutes(v: dict) -> float | None:
    start, end = _dt(v.get("started_at")), _dt(v.get("visited_at"))
    if not start or not end or end <= start:
        return None
    return (end - start).total_seconds() / 60.0


def _offset_m(v: dict, row: dict | None) -> float | None:
    if not row or v.get("lat") is None or v.get("lon") is None:
        return None
    return 1000.0 * workplan.haversine_km((float(v["lat"]), float(v["lon"])), (float(row["lat"]), float(row["lon"])))


def _iqr_fences(values: list[float]) -> tuple[float | None, float | None]:
    vals = sorted(v for v in values if v is not None)
    if len(vals) < 4:
        return None, None
    q1 = vals[len(vals) // 4]
    q3 = vals[(3 * len(vals)) // 4]
    iqr = q3 - q1
    return q1 - 1.5 * iqr, q3 + 1.5 * iqr


def _share(n: int, d: int) -> float | None:
    return (n / d) if d else None


def _dk_counts(answers: dict) -> tuple[int, int]:
    asked = [q for q in survey.QUESTION_IDS if q in answers and survey.asked(q, answers)]
    return sum(1 for q in asked if answers[q] == survey.DONT_KNOW), len(asked)


def _outcome(v: dict) -> str:
    a = v.get("answers") or {}
    if a.get("reached") == survey.YES:
        return "completed"
    return a.get("not_reached") or "not_home"


def planned_dates(batches: list[dict], assignments: dict) -> dict:
    """household id -> the date its work plan schedules it (field days skip Sundays). A batch of a
    confirmed full plan keeps the plan's own dates (``starts_at``), so a late unlock shows as late."""
    from connect_labs.microplans.followup.recurring import _field_date

    out = {}
    for b in batches:
        entry = assignments.get(str(int(b["number"])))
        start = (entry or {}).get("starts_at") or b.get("issued_at")
        if not entry or not start:
            continue
        for a in (entry.get("plan") or {}).get("assignments") or []:
            out[a["household_id"]] = _field_date(start, int(a["day"])).date()
    return out


def _quality_records(visits: list[dict], by_id: dict) -> list[dict]:
    """This study's visits in the rooftop survey_quality library's record shape."""
    out = []
    for v in visits:
        a = v.get("answers") or {}
        if a.get("reached") != survey.YES:
            continue
        row = by_id.get(v["household_id"]) or {}
        out.append(
            {
                "record_id": v["household_id"],
                "form_type": "primary",
                "household_id": v["household_id"],
                "enumerator_id": v.get("enumerator") or "",
                "lat": v.get("lat"),
                "lon": v.get("lon"),
                "assigned_lat": row.get("lat"),
                "assigned_lon": row.get("lon"),
                "gps_offset_m": _offset_m(v, row),
                "start_ts": v.get("started_at"),
                "end_ts": v.get("visited_at"),
                "duration_min": _minutes(v),
                "vitamin_a_received": a.get("received_rutf") == survey.YES,
                "eligible": a.get("child_under5") == survey.YES,
            }
        )
    return out


def quality_screens(visits: list[dict], by_id: dict) -> dict:
    """The rooftop dashboard's quality metrics over these visits (survey_quality.run_metrics)."""
    from connect_labs.labs.synthetic.generator.core.survey_quality import run_metrics

    records = _quality_records(visits, by_id)
    if not records:
        return {}
    keys = [
        "gps_within_15m",
        "duration_plausibility",
        "enum_speed_outlier",
        "enum_gps_cluster",
        "enum_yes_rate_outlier",
    ]
    cfg = {"quality": {"duration_min": {"floor": SHORT_FLOOR_MIN}}}
    out = {}
    for r in run_metrics(records, keys=keys, config=cfg):
        d = r.to_dict()
        d["label"] = d["label"].replace("vitamin-A", "RUTF")
        out[r.key] = d
    return out


def _plan_view(full_plan, batches, assignments, rows, latest, planned_days) -> dict | None:
    """The confirmed plan, one row per week (or month): what it asks for and how far it has got."""
    if not full_plan:
        return None
    by_batch = defaultdict(list)
    for r in rows:
        by_batch[int(r.get("quarter") or 0), int(r.get("batch") or 0)].append(r)
    weeks = []
    for b in batches:
        n = int(b["number"])
        entry = assignments.get(str(n)) or {}
        days = [d for d in planned_days if d["batch"] == n]
        mine = by_batch[int(b["quarter"]), int(b["batch"])]
        seen = [latest[r["id"]] for r in mine if r["id"] in latest]
        dates = sorted(d["date"] for d in days)
        weeks.append(
            {
                "number": n,
                "unlocks": str(entry.get("starts_at") or b.get("issued_at") or "")[:10] or None,
                "unlocked_at": b.get("issued_at"),
                "first_day": dates[0] if dates else None,
                "last_day": dates[-1] if dates else None,
                "households": len(mine),
                "attempted": len(seen),
                "completed": sum(1 for v in seen if _outcome(v) == "completed"),
                "enumerator_days": len(days),
                "enumerator_days_available": int(entry.get("days_available") or 0)
                * len(entry.get("enumerators") or []),
                "flagged_days": sum(1 for d in days if d["status"] == "flag"),
            }
        )
    waiting = [w for w in weeks if not w["unlocked_at"]]
    return {
        "confirmed_at": full_plan.get("confirmed_at"),
        "enumerators": list(full_plan.get("enumerators") or []),
        "weeks": weeks,
        "next": waiting[0]["number"] if waiting else None,
        **{
            k: sum(w[k] for w in weeks)
            for k in (
                "households",
                "attempted",
                "completed",
                "enumerator_days",
                "enumerator_days_available",
                "flagged_days",
            )
        },
        "first_day": min((w["first_day"] for w in weeks if w["first_day"]), default=None),
        "last_day": max((w["last_day"] for w in weeks if w["last_day"]), default=None),
    }


def fieldwork(
    key_rows: list[dict],
    batches: list[dict],
    assignments: dict,
    survey_visits: list[dict],
    backcheck_rows: list[dict],
    backcheck_visits: list[dict],
    backcheck_agreement: dict,
    *,
    cadence: str = "month",
    groups_labels: dict | None = None,
    full_plan: dict | None = None,
    doubtful: set | None = None,
    redone: set | None = None,
    people: dict | None = None,
) -> dict:
    """Everything the monitor's daily and weekly views draw, from the study's rows.

    With a confirmed ``full_plan`` the targets, the map and the walks cover every planned batch, the
    ones not yet unlocked too: progress is read against one plan from the first day.

    ``survey_visits`` are the interviews as first made, so each person's row stays about their own work.
    ``doubtful`` and ``redone`` (household ids) mark on the map the ones to redo and the ones redone
    since; ``people`` is who is being watched or was taken off (``team.status``)."""
    from connect_labs.microplans.followup.recurring import latest_visits

    by_id = {r["id"]: r for r in key_rows}
    issued = sorted((b for b in batches if b.get("issued_at")), key=lambda b: int(b["number"]))
    issued_keys = {(int(b["quarter"]), int(b["batch"])) for b in issued}
    assigned_rows = [r for r in key_rows if (int(r.get("quarter") or 0), int(r.get("batch") or 0)) in issued_keys]
    assigned_ids = {r["id"] for r in assigned_rows}
    latest = {hid: v for hid, v in latest_visits(survey_visits).items() if hid in by_id}
    visits = sorted(latest.values(), key=lambda v: str(v.get("visited_at") or ""))
    # What is planned: the confirmed plan's batches, then each unlocked batch as it was assigned.
    assignments = {**((full_plan or {}).get("batches") or {}), **assignments}
    batches = sorted(batches, key=lambda b: int(b["number"]))
    planned_batches = [b for b in batches if b.get("issued_at") or str(int(b["number"])) in assignments]
    planned_keys = {(int(b["quarter"]), int(b["batch"])) for b in planned_batches}
    planned_rows = [r for r in key_rows if (int(r.get("quarter") or 0), int(r.get("batch") or 0)) in planned_keys]
    plan_dates = planned_dates(planned_batches, assignments)
    planned_enum = {}
    for entry in assignments.values():
        for a in (entry.get("plan") or {}).get("assignments") or []:
            planned_enum[a["household_id"]] = a["enumerator"]

    # --- daily -----------------------------------------------------------------------------------
    first_issue = _dt(issued[0]["issued_at"]).date() if issued else None
    if full_plan and planned_batches:
        opening = assignments.get(str(int(planned_batches[0]["number"]))) or {}
        planned_start = _dt(opening.get("starts_at") or planned_batches[0].get("issued_at")).date()
        first_issue = min(first_issue, planned_start) if first_issue else planned_start
    visit_days = sorted({_dt(v["visited_at"]).date() for v in visits if _dt(v.get("visited_at"))})
    last = max([*visit_days, *plan_dates.values()] or [first_issue] if first_issue else [None])
    days = []
    if first_issue and last:
        d = first_issue
        while d <= last:
            days.append(d)
            d += timedelta(days=1)
    by_day = defaultdict(list)
    for v in visits:
        when = _dt(v.get("visited_at"))
        if when:
            by_day[when.date()].append(v)
    target_by_day = Counter(plan_dates.values())
    daily, cum_done, cum_target = [], 0, 0
    for d in days:
        items = by_day.get(d, [])
        outcomes = Counter(_outcome(v) for v in items)
        done = outcomes["completed"]
        cum_done += done
        cum_target += target_by_day.get(d, 0)
        durs = [m for v in items if _outcome(v) == "completed" and (m := _minutes(v)) is not None]
        offs = [o for v in items if (o := _offset_m(v, by_id.get(v["household_id"]))) is not None]
        dk = [_dk_counts(v.get("answers") or {}) for v in items]
        dk_n, dk_d = sum(x for x, _ in dk), sum(y for _, y in dk)
        attempted = len(items)
        daily.append(
            {
                "date": d.isoformat(),
                "weekday": d.strftime("%a"),
                "attempted": attempted,
                "completed": done,
                "not_home": outcomes["not_home"],
                "refused": outcomes["refused"],
                "not_found": outcomes["not_found"],
                "planned": target_by_day.get(d, 0),
                "cumulative_completed": cum_done,
                "cumulative_planned": cum_target,
                "response_rate": _share(done, attempted),
                "median_minutes": round(median(durs), 1) if durs else None,
                "short_share": _share(sum(1 for m in durs if m < SHORT_FLOOR_MIN), len(durs)),
                "gps_away_share": _share(sum(1 for o in offs if o > GPS_AWAY_M), len(offs)),
                "dont_know_share": _share(dk_n, dk_d),
                "enumerators_working": len({v.get("enumerator") for v in items}),
            }
        )

    # --- weekly (study week 1 = the week of the first issue) -------------------------------------
    weekly = []
    if days:
        for w in range(0, (len(days) + 6) // 7):
            chunk = daily[w * 7 : w * 7 + 7]
            att = sum(x["attempted"] for x in chunk)
            done = sum(x["completed"] for x in chunk)
            weekly.append(
                {
                    "week": w + 1,
                    "from": chunk[0]["date"],
                    "to": chunk[-1]["date"],
                    "attempted": att,
                    "completed": done,
                    "planned": sum(x["planned"] for x in chunk),
                    "refused": sum(x["refused"] for x in chunk),
                    "not_home": sum(x["not_home"] for x in chunk),
                    "not_found": sum(x["not_found"] for x in chunk),
                    "response_rate": _share(done, att),
                    "cumulative_completed": chunk[-1]["cumulative_completed"],
                    "cumulative_planned": chunk[-1]["cumulative_planned"],
                }
            )

    # --- response by group, and the differences between groups ------------------------------------
    groups = []
    for g in ("treated", "screened_not_treated", "intervention_area", "comparison_area"):
        rows = [r for r in assigned_rows if r["group"] == g]
        vs = [latest[r["id"]] for r in rows if r["id"] in latest]
        oc = Counter(_outcome(v) for v in vs)
        groups.append(
            {
                "group": g,
                "label": (groups_labels or {}).get(g, g),
                "assigned": len(rows),
                "attempted": len(vs),
                "completed": oc["completed"],
                "not_home": oc["not_home"],
                "refused": oc["refused"],
                "not_found": oc["not_found"],
                "response_rate": _share(oc["completed"], len(vs)),
                "to_go": len(rows) - len(vs),
            }
        )
    rr = {g["group"]: g["response_rate"] for g in groups}

    def diff(a, b):
        if rr.get(a) is None or rr.get(b) is None:
            return None
        return round(100 * (rr[a] - rr[b]), 1)

    total_att = sum(g["attempted"] for g in groups)
    total_done = sum(g["completed"] for g in groups)
    attrition = {
        "overall_nonresponse": _share(total_att - total_done, total_att),
        "pairs": [
            {"label": "Intervention ward vs comparison ward", "points": diff("intervention_area", "comparison_area")},
            {"label": "Treated vs screened, not treated", "points": diff("treated", "screened_not_treated")},
        ],
        "review_over_points": DIFFERENTIAL_POINTS,
        "source": "What Works Clearinghouse v5.0, Table C.1: at 10% overall attrition, up to 6.3 points (cautious).",
    }
    for p in attrition["pairs"]:
        p["flag"] = p["points"] is not None and abs(p["points"]) > DIFFERENTIAL_POINTS

    # --- per enumerator ------------------------------------------------------------------------------
    by_enum = defaultdict(list)
    for v in visits:
        by_enum[v.get("enumerator") or ""].append(v)
    bc_by_enum = {e["enumerator"]: e for e in (backcheck_agreement.get("enumerators") or [])}
    enum_rows = []
    for name, items in sorted(by_enum.items()):
        done = [v for v in items if _outcome(v) == "completed"]
        durs = [m for v in done if (m := _minutes(v)) is not None]
        offs = [o for v in items if (o := _offset_m(v, by_id.get(v["household_id"]))) is not None]
        dk = [_dk_counts(v.get("answers") or {}) for v in items]
        worked = sorted({_dt(v["visited_at"]).date() for v in items if _dt(v.get("visited_at"))})
        hours = Counter(_dt(v["visited_at"]).hour for v in items if _dt(v.get("visited_at")))
        bc = bc_by_enum.get(name) or {}
        bc_share = (bc.get("overall") or {}).get("share")
        enum_rows.append(
            {
                "enumerator": name,
                "assigned": sum(1 for hid, e in planned_enum.items() if e == name and hid in assigned_ids),
                "attempted": len(items),
                "completed": len(done),
                "days_worked": len(worked),
                "per_day": round(len(items) / len(worked), 1) if worked else None,
                "median_minutes": round(median(durs), 1) if durs else None,
                "short_share": _share(sum(1 for m in durs if m < SHORT_FLOOR_MIN), len(durs)),
                "gps_median_m": round(median(offs), 1) if offs else None,
                "gps_away_share": _share(sum(1 for o in offs if o > GPS_AWAY_M), len(offs)),
                "dont_know_share": _share(sum(x for x, _ in dk), sum(y for _, y in dk)),
                "nonresponse_share": _share(len(items) - len(done), len(items)),
                "hours": {str(h): n for h, n in sorted(hours.items())},
                "status": ((people or {}).get(name) or {}).get("status"),
                "backcheck_refuted": bc.get("refuted") or 0,
                "backcheck_n": (bc.get("overall") or {}).get("n") or 0,
                "backcheck_disagreement": (1 - bc_share) if bc_share is not None else None,
                "flags": [],
            }
        )
    for key, label in (
        ("median_minutes", "interviews short vs peers"),
        ("per_day", "interviews per day unusual vs peers"),
        ("dont_know_share", "'don't know' high vs peers"),
        ("nonresponse_share", "non-response high vs peers"),
    ):
        lo, hi = _iqr_fences([e[key] for e in enum_rows if e[key] is not None])
        for e in enum_rows:
            v = e[key]
            if v is None or lo is None:
                continue
            if key == "median_minutes" and v < lo:
                e["flags"].append(label)
            elif key == "per_day" and (v < lo or v > hi):
                e["flags"].append(label)
            elif key in ("dont_know_share", "nonresponse_share") and v > hi:
                e["flags"].append(label)
    for e in enum_rows:
        if e["short_share"] and e["short_share"] > 0.2:
            e["flags"].append(f"over a fifth of interviews under {int(SHORT_FLOOR_MIN)} minutes")
        if e["gps_away_share"] and e["gps_away_share"] > 0.2:
            e["flags"].append(f"over a fifth of points more than {int(GPS_AWAY_M)} m from the household")
        # Both readings together: what families say, and what the phone recorded.
        bc = bc_by_enum.get(e["enumerator"]) or {}
        e["backcheck_stop"] = recurring.refuted_means_stop(
            e["backcheck_refuted"],
            bc.get("refuted_of") or 0,
            phone_signs=(e["short_share"] or 0) > 0.2 or (e["gps_away_share"] or 0) > 0.2,
        )
        if e["backcheck_refuted"]:
            n = e["backcheck_refuted"]
            e["flags"].append(f"{n} household{'s say' if n > 1 else ' says'} nobody came")
        if e["backcheck_disagreement"] is not None and e["backcheck_disagreement"] > BACKCHECK_RED_FLAG:
            few = e["backcheck_n"] < recurring.BACKCHECK_FEW_ANSWERS
            e["flags"].append("back checks disagree on over 10%" + (" (few answers so far)" if few else ""))

    # --- the map: every issued household, coloured by where it stands -----------------------------
    checked = {r["household_id"] for r in backcheck_rows}
    bc_done = {hid for hid, v in latest_visits(backcheck_visits).items() if (v.get("answers") or {}).get("reached")}
    bc_rows_by_id = {r["id"]: r for r in backcheck_rows}
    revisited = {bc_rows_by_id[h]["household_id"] for h in bc_done if h in bc_rows_by_id}
    points = []
    for r in planned_rows:
        v = latest.get(r["id"])
        if v is None:
            status = "to_go" if r["id"] in assigned_ids else "locked"
        elif _outcome(v) != "completed":
            status = "not_reached"
        elif r["id"] in (doubtful or ()):
            status = "redo"
        elif r["id"] in (redone or ()):
            status = "redone"
        elif r["id"] in revisited:
            status = "back_checked"
        elif r["id"] in checked:
            status = "back_check_due"
        else:
            status = "visited"
        points.append(
            {
                "id": r["id"],
                "lat": r["lat"],
                "lon": r["lon"],
                "group": r["group"],
                "batch": int(r.get("batch") or 0),
                "quarter": int(r.get("quarter") or 0),
                "status": status,
                "enumerator": (v or {}).get("enumerator") or planned_enum.get(r["id"]) or "",
                "planned": plan_dates[r["id"]].isoformat() if r["id"] in plan_dates else None,
                "visited": str((v or {}).get("visited_at") or "")[:10] or None,
            }
        )
    status_counts = Counter(p["status"] for p in points)

    # --- distance QA: the planned walk and the walked one ------------------------------------------
    planned_days = []
    for b in planned_batches:
        entry = assignments.get(str(int(b["number"])))
        if not entry:
            continue
        from connect_labs.microplans.followup.recurring import _field_date

        for d in (entry.get("plan") or {}).get("days") or []:
            planned_days.append(
                {
                    **{k: d[k] for k in d},
                    "batch": int(b["number"]),
                    "date": _field_date(entry.get("starts_at") or b["issued_at"], int(d["day"])).date().isoformat(),
                }
            )
    actual = workplan.actual_days(visits)
    plan_view = _plan_view(full_plan, planned_batches, assignments, planned_rows, latest, planned_days)
    return {
        "plan": plan_view,
        "cadence": cadence,
        "period_label": "Week" if cadence == "week" else "Month",
        "first_issue": first_issue.isoformat() if first_issue else None,
        "as_of": visit_days[-1].isoformat() if visit_days else None,
        "daily": daily,
        "weekly": weekly,
        "groups": groups,
        "attrition": attrition,
        "enumerators": enum_rows,
        "quality": quality_screens(visits, by_id),
        "map": {"points": points, "status_counts": dict(status_counts)},
        "distance": {
            "planned": planned_days,
            "actual": actual,
            "thresholds": workplan.THRESHOLDS,
            "source": workplan.THRESHOLD_SOURCE,
            "planned_flagged": sum(1 for d in planned_days if d["status"] == "flag"),
            "actual_flagged": sum(1 for d in actual if d["status"] == "flag"),
        },
        "backchecks": {
            "drawn": len(backcheck_rows),
            "revisited": len(revisited),
            "reached": backcheck_agreement.get("revisited") or 0,
            "completed_interviews": sum(1 for v in visits if _outcome(v) == "completed"),
            "share_drawn": _share(
                sum(1 for r in backcheck_rows if r.get("why", recurring.RANDOM) == recurring.RANDOM),
                sum(1 for v in visits if _outcome(v) == "completed"),
            ),
        },
        "totals": {
            "assigned": len(assigned_rows),
            "attempted": len(visits),
            "completed": sum(1 for v in visits if _outcome(v) == "completed"),
            "to_go": status_counts.get("to_go", 0),
        },
    }
