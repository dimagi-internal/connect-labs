"""The follow-up study's fieldwork actions: plan it all, unlock each week, draw and assign back checks.

The whole study is planned ONCE, before fieldwork (``confirm_plan``): every batch's households are
dealt to the enumerators and cut into days, the plan is checked to fit the team's field days, and on
confirming it every household goes to Connect as a work area, assigned to nobody. Then each week (or
month) ``unlock_batch`` assigns that batch's work areas to the enumerators the plan names, which is
what makes them appear in their app. Nothing is re-planned at an unlock, so progress is read against
one plan. ``issue_batch`` + ``assign`` are the older way, a batch planned at a time; a study already
running that way keeps it.

One code path for every door: the monitor workflow's buttons (``followup/action/`` views, through
the workflow sandbox, which asks the person before a ``run``) and the MCP tools. Each action is two
calls, like a workflow action: ``preview`` says exactly what would happen and changes nothing (it may
READ Connect to say so); ``run`` does it.

Labs keeps the study: issuing a batch, the work plan (which enumerator visits which household on
which day, with its distance checks) and the back-check draw are all done here. Connect holds the
work areas the field team sees, and has a token API for them (``followup/connect_work_areas.py``):
Back checks are different on purpose. Labs draws them (the organisation has no say in which), and the
organisation decides who goes: any of its people except the enumerator who did the interview. It gets
the draw as a list that names the one person not to send (``org_csv``) and assigns in Connect.
``assign_backchecks`` only suggests who, unless ``assign_in_connect`` asks labs to assign for it, and
never lets the original enumerator through; ``check_backcheck_assignment`` reads what the organisation
assigned and takes back any that went to the original enumerator; and a visit they make anyway is not
counted (``recurring.split_backcheck_visits``) and is drawn again.

When the study's Connect opportunity is set, ``run`` uploads an issued batch's (or a back-check
draw's) work areas to it and assigns them to the workers' usernames, as the person acting (their
Connect token). Assigning needs each username's Connect access id: Connect's audit entries give it
for workers who have one, and the caller supplies the rest (``access_ids``; ACE reads them with
ace-connect ``connect_list_microplanning_assignees``), kept on the study per opportunity for next
time. When Connect cannot be used (no opportunity set, a labs-only or dated simulation, no sign-in,
a refusal, a username with no access id), the action falls back to the hand-off it always had: the
exact files (``work_areas_csv`` for Connect's upload; ``assignment_csv``, one row per work area and
username) and the Connect pages where a person does it (``connect_pages``), and it says why.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from connect_labs.microplans.followup import connect_work_areas as cwa
from connect_labs.microplans.followup import recurring as rec
from connect_labs.microplans.followup import service, team

ACTIONS = (
    "confirm_plan",
    "unlock_batch",
    "issue_batch",
    "assign",
    "draw_backchecks",
    "assign_backchecks",
    "check_backcheck_assignment",
    "watch_enumerator",
    "take_off_enumerator",
    "redo_interviews",
    "close_fieldwork",
)

LABELS = {
    "confirm_plan": "Confirm the full plan",
    "unlock_batch": "Unlock the next batch",
    "issue_batch": "Issue the next batch",
    "assign": "Assign work areas to enumerators",
    "draw_backchecks": "Draw back checks",
    "assign_backchecks": "Suggest who goes",
    "check_backcheck_assignment": "Check who was assigned",
    "watch_enumerator": "Check more of somebody's work",
    "take_off_enumerator": "Take somebody off the study",
    "redo_interviews": "Redo somebody's interviews",
    "close_fieldwork": "Close fieldwork",
}

#: The steps about one person: what the study does when the monitor or the back checks doubt their work.
TEAM_ACTIONS = ("watch_enumerator", "take_off_enumerator", "redo_interviews")

#: Steps that go by the visits as they are now, never a kept copy of them.
READS_NOW = ("draw_backchecks", *TEAM_ACTIONS)

ASSIGNEES_HINT = "pass access_ids (ACE: connect_list_microplanning_assignees) or assign in Connect"


class ActionError(ValueError):
    pass


@dataclass
class ConnectAccess:
    """How an action reaches Connect as the person acting: ``token()`` returns their Connect OAuth
    token (or raises, which is reported as the reason nothing was sent).

    Whether to write is decided by the study's TARGET opportunity, not by the programme that holds
    the study: a study kept in a labs-only synthetic programme can point at a real Connect
    opportunity (``microplans_followup_set_connect``; the RUTF study, programme 10242 -> opportunity
    2554), and then it acts in Connect. A labs-only opportunity and a dated simulation (``at``)
    never do."""

    token: Callable[[], str] | None = None


def connect_pages(block: dict, which: str) -> list[dict]:
    """The Connect pages a person uses for this step, as Labs links that redirect to Connect
    through the viewer's own organization (``workflow/connect_links.py``)."""
    connect = service.connect_config(block)
    opp = connect.get("backcheck_opportunity_id" if which == "backcheck" else "survey_opportunity_id")
    if not opp:
        return []
    base = f"/labs/workflow/connect/opportunity-page/?opportunity_id={int(opp)}&page="
    team = "back-check" if which == "backcheck" else "survey"
    return [
        {"label": f"Upload and assign work areas ({team} opportunity {opp})", "url": base + "work_areas"},
        {"label": f"Each worker's work areas ({team} opportunity {opp})", "url": base + "worker_work_areas"},
        {"label": f"Visits as they arrive ({team} opportunity {opp})", "url": base + "visits"},
    ]


def _names(raw) -> list[str] | None:
    if raw in (None, "", []):
        return None
    if isinstance(raw, str):
        raw = raw.replace("\n", ",").split(",")
    names = [str(n).strip() for n in raw if str(n).strip()]
    return names or None


def access_ids(raw) -> dict[str, int]:
    """A caller's username -> Connect access id mapping: ``[{username, access_id}]`` or ``{username: id}``."""
    if raw in (None, "", [], {}):
        return {}
    pairs = []
    if isinstance(raw, dict):
        pairs = list(raw.items())
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict) or "username" not in item or "access_id" not in item:
                raise ActionError("access_ids items are {username, access_id}.")
            pairs.append((item["username"], item["access_id"]))
    else:
        raise ActionError("access_ids is a list of {username, access_id} or a {username: access_id} object.")
    out = {}
    for username, access in pairs:
        try:
            out[str(username).strip()] = int(access)
        except (TypeError, ValueError):
            raise ActionError(f"access_ids: {access!r} for {username!r} is not an access id.")
    return {k: v for k, v in out.items() if k}


def _share(args: dict, name: str = "share") -> float | None:
    """The ``share`` of interviews (or ``missed_share`` of the visits that found nobody) to back-check that
    the caller gave, or None."""
    raw = args.get(name)
    if raw in (None, ""):
        return None
    try:
        share = float(raw)
    except (TypeError, ValueError):
        share = -1.0
    if not 0 < share <= 1:
        raise ActionError(f"`{name}` is the part of the visits to back-check, above 0 and up to 1 (0.2 is 20%).")
    return share


def _summary_days(plan: dict) -> list[dict]:
    return [{k: d[k] for k in d if k != "path"} for d in plan["days"]]


def _listed(names, limit=10) -> str:
    names = list(names)
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


# --- whether, and as whom, an action reaches Connect -----------------------------------------------


def _opportunity(block: dict, which: str):
    connect = service.connect_config(block)
    return connect["backcheck_opportunity_id" if which == "backcheck" else "survey_opportunity_id"]


def _gate(block: dict, which: str, *, at: datetime | None, connect: ConnectAccess | None):
    """``(opportunity_id, token, reason)``: a token when the action may act in Connect, else the reason."""
    opp = _opportunity(block, which)
    team = "back-check" if which == "backcheck" else "survey"
    if not opp:
        return None, None, f"No {team} Connect opportunity is set on this study (microplans_followup_set_connect)."
    if at is not None:
        return opp, None, "A dated simulation (`at`) is labs-only: nothing is sent to Connect."
    from connect_labs.labs.synthetic.local_records_backend import is_labs_only_opportunity_id

    if is_labs_only_opportunity_id(int(opp)):
        return opp, None, f"Opportunity {opp} is labs-only: nothing is sent to Connect."
    if connect is None or connect.token is None:
        return opp, None, "No Connect sign-in to act with here."
    try:
        token = connect.token()
    except Exception as e:  # noqa: BLE001 -- any failure to get a token is a reason to hand off
        return opp, None, f"No Connect sign-in to act with: {e}"
    if not token:
        return opp, None, "No Connect sign-in to act with: sign in to Connect again."
    return opp, token, None


def _upload_items(plan, rows: list[dict]):
    items, missing = service.connect_items(plan, rows)
    if missing:
        return items, f"The work areas have no {' or '.join(missing)} (Connect requires both)."
    return items, None


def _upload(plan, block, which, rows, *, at, connect) -> dict:
    """Upload ``rows``' work areas to the study's ``which`` opportunity, or say why not."""
    opp, token, reason = _gate(block, which, at=at, connect=connect)
    if reason:
        return {"opportunity_id": opp, "skipped": reason}
    items, reason = _upload_items(plan, rows)
    if reason:
        return {"opportunity_id": opp, "sent": 0, "error": reason}
    try:
        return cwa.upload(token, opp, items)
    except cwa.ConnectWorkAreaError as e:
        return {"opportunity_id": int(opp), "sent": 0, "result": None, "work_areas": [], "error": str(e)}


def _upload_preview(plan, block, which, rows, *, at, connect) -> dict:
    opp, token, reason = _gate(block, which, at=at, connect=connect)
    if reason:
        return {"path": "handoff", "opportunity_id": opp, "reason": reason}
    if rows is None:
        return {
            "path": "connect",
            "opportunity_id": opp,
            "detail": f"run uploads the draw's new work areas to opportunity {opp} in Connect, as you.",
        }
    items, reason = _upload_items(plan, rows)
    if reason:
        return {"path": "handoff", "opportunity_id": opp, "reason": reason}
    try:
        existing = cwa.list_work_areas(token, opp)
    except cwa.ConnectWorkAreaError as e:
        return {"path": "handoff", "opportunity_id": opp, "reason": str(e)}
    clash = cwa.foreign_slugs({str(i["slug"]): i.get("centroid") for i in items}, existing)
    if clash:
        return {"path": "handoff", "opportunity_id": opp, "reason": cwa.collision_message(opp, clash)}
    have = {str(w.get("slug")) for w in existing}
    new = [i for i in items if str(i["slug"]) not in have]
    moves = len(cwa.day_changes(items, existing))
    return {
        "path": "connect",
        "opportunity_id": opp,
        "would_send": len(new),
        "already_in_connect": len(items) - len(new),
        "would_move": moves,
        "detail": f"run uploads {len(new)} work area(s) to opportunity {opp} in Connect, as you."
        + (f" {moves} already there move to their new visit day." if moves else ""),
    }


def _expected_points(plan, block, which) -> dict[str, str]:
    """Slug -> the centroid this study uploads for it (the same items ``issue_batch`` sends)."""
    if which == "backcheck":
        rows = service.backcheck_work_rows(block, service.backcheck_rows(block))
    else:
        rows = [*(block.get("key") or []), *team.redo_rows(block)]
    rows = [r for r in rows if r.get("cell")]  # a row without its grid cell has no place to compare
    items, _missing = service.connect_items(plan, rows) if rows else ([], [])
    return {str(i["slug"]): i.get("centroid") for i in items}


def _take_back(plan, block, *, at, connect) -> dict:
    """Closing: take the unvisited work areas off the enumerators' phones, in each opportunity the
    study has. ``{which: {opportunity_id, taken_back}}``, or its ``error`` / ``skipped`` reason."""
    out = {}
    for which in ("survey", "backcheck"):
        opp, token, reason = _gate(block, which, at=at, connect=connect)
        if not opp:
            continue
        out[which] = {"opportunity_id": opp}
        if reason:
            out[which]["skipped"] = reason
            continue
        try:
            out[which]["taken_back"] = cwa.take_back(token, opp, _expected_points(plan, block, which))
        except cwa.ConnectWorkAreaError as e:
            out[which]["error"] = str(e)
    return out


def _names_by_username(block, *, at, connect) -> dict[str, str]:
    """Workers' names, when Connect can be read as the person acting."""
    _opp, token, reason = _gate(block, "survey", at=at, connect=connect)
    return {} if reason else service.worker_names(block, token)


#: What a person reads beside each back check in ``check_backcheck_assignment``.
ASSIGNED_OK, ASSIGNED_ORIGINAL, UNASSIGNED, NOT_IN_CONNECT = "ok", "original", "unassigned", "not_in_connect"


def _backcheck_assignment(plan, block, args, *, at, connect) -> dict:
    """Who the organisation assigned each back check to in Connect: ``{opportunity_id, token, rows, take_back}``.
    Reads only. ``take_back`` are the slugs still to visit that went to the original enumerator."""
    rows = rec.live_backcheck_rows(service.backcheck_rows(block))
    if args.get("draw") is not None:
        rows = [r for r in rows if int(r.get("draw") or 0) == int(args["draw"])]
    if not rows:
        raise ActionError("No back checks are drawn yet.")
    opp, token, reason = _gate(block, "backcheck", at=at, connect=connect)
    if reason:
        raise ActionError(f"Cannot read who was assigned: {reason}")
    try:
        areas = cwa.list_work_areas(token, opp)
    except cwa.ConnectWorkAreaError as e:
        raise ActionError(str(e)) from e
    expected = _expected_points(plan, block, "backcheck")
    foreign = set(cwa.foreign_slugs(expected, areas))
    by_slug = {str(w.get("slug")): w for w in areas if str(w.get("slug")) not in foreign}
    names = service.worker_names(block, token)
    interviewers = service.survey_team(block)
    shown, take_back = [], []
    for r, org in zip(rows, service.backcheck_org_rows(rows, names)):
        area = by_slug.get(r["id"])
        who = str((area or {}).get("username") or "")
        state = str((area or {}).get("status") or "").upper()
        to_visit = state == "NOT_VISITED"
        if area is None:
            status = NOT_IN_CONNECT
        elif not who:
            status = UNASSIGNED
        elif rec.same_person(who, r.get("enumerator")):
            status = ASSIGNED_ORIGINAL
            if to_visit:
                take_back.append(r["id"])
        else:
            status = ASSIGNED_OK
        shown.append(
            {
                "id": r["id"],
                "do_not_send": org["do_not_send"],
                "assigned_to": names.get(who) or who,
                "visited": state not in ("", "NOT_STARTED", "UNASSIGNED", "NOT_VISITED"),
                "do_by": org["do_by"],
                "status": status,
                "also_interviews": status == ASSIGNED_OK and who.strip().casefold() in interviewers,
            }
        )
    return {"opportunity_id": opp, "token": token, "rows": shown, "take_back": take_back, "expected": expected}


def _assignment_summary(found: dict) -> str:
    counts = {s: sum(1 for r in found["rows"] if r["status"] == s) for s in (ASSIGNED_OK, UNASSIGNED, NOT_IN_CONNECT)}
    text = f"{counts[ASSIGNED_OK]} of {len(found['rows'])} back checks are with somebody else, as they should be"
    if counts[UNASSIGNED]:
        text += f"; {counts[UNASSIGNED]} not assigned yet"
    if counts[NOT_IN_CONNECT]:
        text += f"; {counts[NOT_IN_CONNECT]} not in Connect"
    wrong = [r["id"] for r in found["rows"] if r["status"] == ASSIGNED_ORIGINAL]
    if wrong:
        text += f"; {len(wrong)} went to the enumerator who did the interview ({_listed(wrong)})"
    mixed = sum(1 for r in found["rows"] if r.get("also_interviews"))
    if mixed:
        text += f"; {mixed} of them are with people who also do interviews. {service.ASK_FOR_BACKCHECKERS}"
        return text
    return text + "."


def _after_close(shown: dict, taken: dict):
    if not taken:
        return
    shown["connect_taken_back"] = taken
    count = sum(t.get("taken_back", 0) for t in taken.values())
    if count:
        shown["summary"] += f" {count} household(s) nobody visited were taken off the enumerators' phones."
    for t in taken.values():
        if problem := t.get("error") or t.get("skipped"):
            shown[
                "summary"
            ] += f" Unvisited households may still be on phones for opportunity {t['opportunity_id']}: {problem}"


def _resolve(block, which, rows, supplied, *, at, connect, expected=None) -> dict:
    """Whether an assignment can be made in Connect: ``{opportunity_id, token, items, reason, sources}``."""
    opp, token, reason = _gate(block, which, at=at, connect=connect)
    out = {"opportunity_id": opp, "token": token, "items": [], "reason": None, "sources": None}
    if reason:
        out["reason"] = f"Connect assignment skipped: {reason}"
        return out
    known = {**service.connect_access_ids(block, opp), **(supplied or {})}
    try:
        resolved = cwa.plan_assignment(token, opp, rows, known, expected)
    except cwa.ConnectWorkAreaError as e:
        out["reason"] = f"Connect assignment skipped: {e}"
        return out
    out["sources"] = resolved["sources"]
    problems = []
    if resolved["missing_usernames"]:
        problems.append(
            f"no access id for usernames {_listed(resolved['missing_usernames'])} — {ASSIGNEES_HINT}"
            + (f" (audit entries unreadable: {resolved['audit_error']})" if resolved["audit_error"] else "")
        )
    if resolved["missing_slugs"]:
        problems.append(
            f"work areas {_listed(resolved['missing_slugs'])} are not in opportunity {opp} yet "
            "(confirm_plan, unlock_batch and issue_batch upload them; or upload them in Connect)"
        )
    if problems:
        out["reason"] = "Connect assignment skipped: " + "; ".join(problems) + "."
    else:
        out["items"] = resolved["items"]
    return out


def _assign_in_connect(block, which, rows, supplied, *, at, connect, expected=None) -> dict:
    resolved = _resolve(block, which, rows, supplied, at=at, connect=connect, expected=expected)
    if resolved["reason"]:
        return {
            "assigned_in_connect": False,
            "opportunity_id": resolved["opportunity_id"],
            "reason": resolved["reason"],
        }
    try:
        out = cwa.assign(resolved["token"], resolved["opportunity_id"], rows, resolved["items"])
    except cwa.ConnectWorkAreaError as e:
        return {
            "assigned_in_connect": False,
            "opportunity_id": resolved["opportunity_id"],
            "reason": f"Connect assignment failed: {e}",
        }
    out["access_id_sources"] = resolved["sources"]
    return out


def _assign_preview(block, which, rows, supplied, *, at, connect, expected=None) -> dict:
    resolved = _resolve(block, which, rows, supplied, at=at, connect=connect, expected=expected)
    if resolved["reason"]:
        return {"path": "handoff", "opportunity_id": resolved["opportunity_id"], "reason": resolved["reason"]}
    opp = resolved["opportunity_id"]
    return {
        "path": "connect",
        "opportunity_id": opp,
        "access_id_sources": resolved["sources"],
        "detail": f"run assigns {len(rows)} work area(s) to their usernames in opportunity {opp} in Connect, as you.",
    }


def _issued_batch(block: dict, number) -> dict | None:
    """The study's batch ``number`` when it is already issued, else None. ``issue_batch`` with an
    issued ``batch`` issues nothing and re-sends that batch's work areas Connect lacks; with no
    ``batch``, or the next unissued one (the monitor's Run button sends the previewed number), it
    issues the next batch as before."""
    if number is None:
        return None
    try:
        number = int(number)
    except (TypeError, ValueError):
        raise ActionError(f"batch: {number!r} is not a batch number.")
    found = next((b for b in service.batches(block) if int(b["number"]) == number), None)
    if found is None:
        raise ActionError(f"This study has no batch {number}.")
    return found if found.get("issued_at") else None


def _kept(result: dict) -> dict:
    """What a saved work plan keeps of the Connect assignment."""
    return {k: result[k] for k in ("assigned_in_connect", "opportunity_id", "assigned", "reason") if k in result}


# --- the full plan, and unlocking it a batch at a time -------------------------------------------------


def _day(iso: str) -> str:
    d = datetime.fromisoformat(iso)
    return f"{d:%a} {d.day} {d:%b}"


def _made_plan(plan, args, at):
    return service.make_full_plan(
        plan, enumerators=_names(args.get("enumerators")), start=args.get("start") or None, at=at
    )


def _first_problem(problems: list[str]) -> str:
    more = len(problems) - 1
    return problems[0] + (f" {more} more like it: see the table." if more else "")


def _full_plan_rows(block, made) -> list[dict]:
    numbers = {e["batch"] for e in made["batches"]}
    return [r for b in service.batches(block) if int(b["number"]) in numbers for r in service.batch_key_rows(block, b)]


def _preview_confirm(plan, block, args, *, at) -> dict:
    made = _made_plan(plan, args, at)
    word = service.period_word(block)
    weeks, rows = [], []
    for e in made["batches"]:
        days = e["plan"]["days"]
        dates = {(d["enumerator"], d["day"]): rec._field_date(e["starts_at"], d["day"]).date() for d in days}
        weeks.append(
            {
                "batch": e["batch"],
                "label": f"{word.capitalize()} {e['batch']}",
                "unlocks": e["starts_at"][:10],
                "first_day": min(dates.values()).isoformat() if dates else None,
                "last_day": max(dates.values()).isoformat() if dates else None,
                "households": sum(len(d["households"]) for d in days),
                "enumerator_days": len(days),
                "days_available": e["days_available"],
                "flagged_days": e["plan"]["flagged_days"],
                "enumerators": e["plan"]["enumerators"],
            }
        )
        for a in e["plan"]["assignments"]:
            rows.append(
                {
                    word: e["batch"],
                    "date": dates[a["enumerator"], a["day"]].isoformat(),
                    "username": a["enumerator"],
                    "order": a["order"],
                    "work_area": a["household_id"],
                }
            )
    rows.sort(key=lambda r: (r["date"], r["username"], r["order"]))
    n = len(made["batches"])
    summary = (
        f"{made['households']} households over {n} {word}{'' if n == 1 else 's'} for {len(made['enumerators'])} "
        f"enumerators, {_day(made['first_day'])} to {_day(made['last_day'])}. It needs {made['enumerator_days']} of "
        f"{made['enumerator_days_available']} enumerator-days; {made['flagged_days']} day(s) have a long walk."
    )
    summary += (
        " It fits."
        if made["fits"]
        else " It does not fit: "
        + _first_problem(made["problems"])
        + f" It takes {made['enumerators_needed']} enumerators."
    )
    if made["overlap"]:
        summary += f" Careful: {made['overlap']}"
    keep = (
        "overlap",
        "households",
        "enumerators",
        "enumerator_days",
        "enumerator_days_available",
        "flagged_days",
        "review_days",
        "first_day",
        "last_day",
        "fits",
        "problems",
        "enumerators_needed",
    )
    return {
        **{k: made[k] for k in keep},
        "start": made["batches"][0]["starts_at"][:10],
        "start_chosen": bool(args.get("start")),
        "period": word,
        "weeks": weeks,
        "assignment_csv": service._csv_text([word, "date", "username", "order", "work_area"], rows),
        "summary": summary,
        "handoff": "Upload every household's work area in Connect, assigned to nobody.",
        "connect_pages": connect_pages(block, "survey"),
    }


def _preview_unlock(plan, block, args) -> dict:
    made = service.planned_unlock(plan, args.get("batch"))
    word, entry = service.period_word(block), made["entry"]
    days = entry["plan"]["days"]
    last = max((d["day"] for d in days), default=0)
    n = len(made["connect_rows"])
    text = f"{word.capitalize()} {made['batch']}: {n} households to {len(entry['enumerators'])} enumerators"
    if made["again"]:
        text = f"Already unlocked: nothing is unlocked again, its assignment is sent again. {text}."
    elif last:
        first_date, last_date = (rec._field_date(entry["starts_at"], d).date().isoformat() for d in (1, last))
        text += (
            f", planned {_day(first_date)} to {_day(last_date)}. They appear in the enumerators' app once assigned."
        )
    return {
        "label": f"Unlock {word} {made['batch']}",
        "batch": made["batch"],
        "again": made["again"],
        "enumerators": entry["enumerators"],
        "team": entry["plan"]["enumerators"],
        "days": _summary_days(entry["plan"]),
        "flagged_days": entry["plan"]["flagged_days"],
        "review_days": entry["plan"]["review_days"],
        "assignment_csv": service.assignment_csv(made["connect_rows"]),
        "summary": text,
        "handoff": "Assign each work area to its username in Connect (assignment_csv).",
        "connect_pages": connect_pages(block, "survey"),
        "connect_rows": made["connect_rows"],
    }


def _run_unlock(da, plan, block, args, shown, supplied, *, at, connect):
    made = service.planned_unlock(plan, args.get("batch"))
    batch = service.find_batch(block, made["batch"])
    # Normally all there since the plan was confirmed; whatever Connect lacks goes first.
    upload = _upload(plan, block, "survey", service.batch_key_rows(block, batch), at=at, connect=connect)
    result = _assign_in_connect(
        block,
        "survey",
        made["connect_rows"],
        supplied,
        at=at,
        connect=connect,
        expected=_expected_points(plan, block, "survey"),
    )
    service.save_unlock(
        da,
        plan,
        made,
        at=at,
        connect=_kept(result),
        opportunity_id=_opportunity(block, "survey"),
        access_ids=supplied,
    )
    if any(upload.get(k) for k in ("sent", "error", "days_moved", "days_error")):
        shown["connect_upload"] = upload
        _after_upload(shown)
    shown["connect_assignment"] = result
    _after_assignment(shown)
    shown["done"] = True


# --- acting on somebody's work --------------------------------------------------------------------------


def _shares(dealt: list[dict]) -> str:
    counts: dict[str, int] = {}
    for a in dealt:
        counts[a["enumerator"]] = counts.get(a["enumerator"], 0) + 1
    return ", ".join(f"{name} {n}" for name, n in counts.items())


def _by_day(dealt: list[dict]) -> list[dict]:
    """Who gets how many on which date, for the preview's table."""
    days: dict[tuple, int] = {}
    for a in dealt:
        key = (a["date"].isoformat(), a["enumerator"])
        days[key] = days.get(key, 0) + 1
    return [{"date": d, "enumerator": who, "households": n} for (d, who), n in sorted(days.items())]


def _team_rows(dealt: list[dict]) -> list[dict]:
    """The assignment, as Connect rows: each person's places in visit order."""
    order: dict[tuple, int] = {}
    rows = []
    for a in dealt:
        key = (a["enumerator"], a["date"])
        order[key] = order.get(key, 0) + 1
        rows.append(
            {
                "work_area": a["household_id"],
                "username": a["enumerator"],
                "day": a["date"].isoformat(),
                "order": order[key],
            }
        )
    return rows


#: Work-area states in Connect where nobody has been yet.
TO_VISIT = ("", "NOT_STARTED", "UNASSIGNED", "NOT_VISITED")


def _visited_in_connect(plan, block, *, at, connect) -> set[str]:
    """This study's work areas Connect already counts as visited. Read at the moment of the step: the
    visits Labs holds can be minutes old, and a household somebody has just finished must stay theirs."""
    opp, token, reason = _gate(block, "survey", at=at, connect=connect)
    if reason:
        return set()
    try:
        areas = cwa.list_work_areas(token, opp)
    except cwa.ConnectWorkAreaError as e:
        raise ActionError(f"Cannot see what is visited in Connect, so nothing is moved: {e}") from e
    ours = _expected_points(plan, block, "survey")
    return {
        str(w.get("slug"))
        for w in areas
        if str(w.get("slug")) in ours and str(w.get("status") or "").upper() not in TO_VISIT
    }


def _made_team_step(plan, block, action, args, visits, *, at, connect) -> dict:
    """What a step about one person would change (``team.py``). ``again``: the step is taken already, and
    this sends to Connect what it did not get the first time."""
    moment = at or datetime.now(timezone.utc)
    people = _names(args.get("enumerators"))
    in_connect = set()
    try:
        name = team.known(block, args.get("enumerator"), visits["survey"])
        if action == "watch_enumerator":
            if name in team.off(block):
                raise ActionError(f"{name} is off the study: there is no more work of theirs to check.")
            return {"enumerator": name, "assignments": []}
        in_connect = _visited_in_connect(plan, block, at=at, connect=connect)
        if action == "take_off_enumerator":
            return team.plan_handover(block, visits["survey"], name, people, moment, in_connect)
        return team.plan_redo(block, visits["survey"], visits["backcheck"], name, people, moment)
    except team.TeamError as e:
        _opp, _token, reason = _gate(block, "survey", at=at, connect=connect)
        if not reason:
            dealt = team.to_send_again(block, action, args.get("enumerator"), visits["survey"], in_connect)
            if dealt:
                return {
                    "again": True,
                    "enumerator": name,
                    "people": sorted({a["enumerator"] for a in dealt}),
                    "assignments": dealt,
                    "last_day": max(a["date"] for a in dealt),
                }
        raise ActionError(str(e)) from e


def _by_hand(block) -> bool:
    """Whether some unlocked batch has no work plan here, because the organisation assigns it in Connect."""
    planned = service.assignments(block)
    return any(str(int(b["number"])) not in planned for b in service.issued_batches(block))


def _preview_team(plan, block, action, args, visits, *, at, connect) -> dict:
    made = _made_team_step(plan, block, action, args, visits, at=at, connect=connect)
    name, dealt = made["enumerator"], made["assignments"]
    out = {"enumerator": name, "note": str(args.get("note") or "").strip()[:500]}
    if action == "watch_enumerator":
        out["summary"] = (
            f"Watch {name}: from the next draw, back checks cover {round(rec.WATCHED_SHARE * 100)}% of all their "
            "interviews. They go on working."
        )
        return out
    out.update(
        {
            "enumerators": made["people"],
            "by_day": _by_day(dealt),
            "assignment_csv": service.assignment_csv(_team_rows(dealt)) if dealt else None,
            "connect_pages": connect_pages(block, "survey"),
        }
    )
    until = f", the last on {made['last_day']:%-d %B}" if made["last_day"] else ""
    if made.get("again"):
        out["summary"] = (
            f"This was done before. Send {len(dealt)} households that still need a visit to Connect again "
            f"({_shares(dealt)}){until}."
        )
    elif action == "take_off_enumerator":
        out["moved"] = made["moved"]
        out["summary"] = f"Take {name} off the study. " + (
            f"The {made['moved']} households planned for them that nobody has visited go to other people "
            f"({_shares(dealt)}){until}. "
            f"{len(made['unlocked'])} of them are on {name}'s phone now and move to the new person's."
            if made["moved"]
            else "They have no household left to visit in the work plan."
        )
        if _by_hand(block):
            out[
                "summary"
            ] += " Households the organisation assigned in Connect itself are not in the plan: move those there."
    else:
        kept = made["confirmed"]
        out["to_redo"] = len(made["new"])
        out["summary"] = (
            f"Redo {len(made['new'])} of {name}'s {made['interviews']} interviews ({_shares(dealt)}){until}. "
            + (
                f"{kept} stand{'s' if kept == 1 else ''}, because a back check confirmed "
                f"{'it' if kept == 1 else 'them'}. "
                if kept
                else ""
            )
            + "The first answers are kept, and the new ones take their place in the results. An interview that "
            "cannot be redone is left out."
        )
    return out


def _run_team(da, plan, block, action, args, shown, supplied, visits, *, at, connect):
    made = _made_team_step(plan, block, action, args, visits, at=at, connect=connect)
    step = {"action": action, "enumerator": made["enumerator"], "note": shown["note"], "summary": shown["summary"]}
    if action == "watch_enumerator":
        step["status"] = team.WATCHED
    elif action == "take_off_enumerator":
        step["status"] = team.OFF
        step["moved"] = made.get("moved")
    elif not made.get("again"):
        step["to_redo"] = len(made["new"])
    step["households"] = [a["household_id"] for a in made["assignments"]]
    if not made.get("again"):
        service.save_team_step(da, plan, step, made, at=at, access_ids=supplied)
    shown["done"] = True
    if action == "watch_enumerator":
        return
    # Read back, so what goes to Connect carries the new people's days.
    plan = da.get_plan(int(plan.id))
    block = service.recurring_block(plan)
    dealt = made["assignments"]
    if "unlocked" in made:
        # A batch still locked is on nobody's phone: its new people get it when it is unlocked.
        dealt = [a for a in dealt if a["household_id"] in set(made["unlocked"])]
    if not dealt:
        return
    ids = {a["household_id"] for a in dealt}
    rows = [r for r in [*(block.get("key") or []), *team.redo_rows(block)] if r["id"] in ids]
    shown["connect_upload"] = _upload(plan, block, "survey", rows, at=at, connect=connect)
    result = _assign_in_connect(
        block,
        "survey",
        _team_rows(dealt),
        supplied,
        at=at,
        connect=connect,
        expected=_expected_points(plan, block, "survey"),
    )
    shown["connect_assignment"] = result
    if any(shown["connect_upload"].get(k) for k in ("sent", "error", "days_moved", "days_error")):
        _after_upload(shown)
    _after_assignment(shown)
    failed = shown["connect_upload"].get("error") or shown["connect_upload"].get("days_error")
    if _opportunity(block, "survey") and at is None and (failed or not result["assigned_in_connect"]):
        shown["summary"] += " It is saved here. Run the same step again to send it to Connect."


# --- the actions --------------------------------------------------------------------------------------


def preview(
    plan,
    action: str,
    args: dict | None = None,
    *,
    visits_loader=None,
    at: datetime | None = None,
    connect: ConnectAccess | None = None,
    check_connect: bool = True,
) -> dict:
    """What ``action`` would do now, including whether ``run`` would act in Connect (``connect_path``:
    ``path`` = ``connect`` or ``handoff``, with the reason). Writes nothing anywhere."""
    args = args or {}
    if action not in ACTIONS:
        raise ActionError(f"Unknown action {action!r}; one of {', '.join(ACTIONS)}.")
    block = service.recurring_block(plan)
    supplied = access_ids(args.get("access_ids"))
    out = {"action": action, "label": LABELS[action], "handoff": None}
    try:
        if action == "confirm_plan":
            out.update(_preview_confirm(plan, block, args, at=at))
            if check_connect and out["fits"]:
                made = _made_plan(plan, args, at)
                # With the days this plan would give, so the preview counts what would move.
                rows = service.visit_labels(service.with_full_plan(block, made, at), _full_plan_rows(block, made))
                out["connect_path"] = _upload_preview(plan, block, "survey", rows, at=at, connect=connect)
                if out["connect_path"]["path"] == "connect":
                    out["handoff"] = None
                    out["summary"] += " " + out["connect_path"]["detail"]
        elif action == "unlock_batch":
            out.update(_preview_unlock(plan, block, args))
            rows = out.pop("connect_rows")
            if check_connect:
                out["connect_path"] = _assign_preview(
                    block,
                    "survey",
                    rows,
                    supplied,
                    at=at,
                    connect=connect,
                    expected=_expected_points(plan, block, "survey"),
                )
                _note_path(out)
        elif action == "issue_batch" and (b := _issued_batch(block, args.get("batch"))):
            rows = service.batch_key_rows(block, b)
            out["batch"] = int(b["number"])
            out["households"] = len(rows)
            out["resend"] = True
            out["summary"] = (
                f"Batch {b['number']} is already issued: nothing is issued again, and its {len(rows)} work areas "
                "go to Connect (only the ones Connect lacks)."
            )
            out["handoff"] = "Upload the batch's work areas in Connect (file on the batch's download)."
            out["connect_pages"] = connect_pages(block, "survey")
            if check_connect:
                out["connect_path"] = _upload_preview(plan, block, "survey", rows, at=at, connect=connect)
                if out["connect_path"]["path"] == "connect":
                    out["handoff"] = None
                    out["summary"] += " " + out["connect_path"]["detail"]
        elif action == "issue_batch":
            pending = [b for b in service.batches(block) if not b.get("issued_at")]
            if not pending:
                out["summary"] = "Every batch of this round is issued: the next one draws a new round."
                out["batch"] = None
            else:
                b = pending[0]
                rows = service.batch_key_rows(block, b)
                out["batch"] = int(b["number"])
                out["households"] = len(rows)
                out["summary"] = f"Issue batch {b['number']}: {len(rows)} households become work areas."
                out["handoff"] = "Upload the batch's work areas in Connect (file on the batch's download)."
                out["connect_pages"] = connect_pages(block, "survey")
                if check_connect:
                    out["connect_path"] = _upload_preview(plan, block, "survey", rows, at=at, connect=connect)
                    if out["connect_path"]["path"] == "connect":
                        out["handoff"] = None
                        out["summary"] += " " + out["connect_path"]["detail"]
        elif action == "assign":
            made = service.plan_assignment(plan, batch=args.get("batch"), enumerators=_names(args.get("enumerators")))
            p = made["plan"]
            out.update(
                {
                    "batch": made["batch"],
                    "enumerators": made["enumerators"],
                    "team": p["enumerators"],
                    "days": _summary_days(p),
                    "flagged_days": p["flagged_days"],
                    "review_days": p["review_days"],
                    "thresholds": p["thresholds"],
                    "threshold_source": p["threshold_source"],
                    "assignment_csv": service.assignment_csv(made["connect_rows"]),
                    "summary": (
                        f"Batch {made['batch']}: {len(made['connect_rows'])} work areas to "
                        f"{len(made['enumerators'])} enumerators over {max((d['day'] for d in p['days']), default=0)} "
                        f"field days; {p['flagged_days']} day(s) flagged, {p['review_days']} to review."
                    ),
                    "handoff": "Assign each work area to its username in Connect (assignment_csv).",
                    "connect_pages": connect_pages(block, "survey"),
                }
            )
            if check_connect:
                out["connect_path"] = _assign_preview(
                    block,
                    "survey",
                    made["connect_rows"],
                    supplied,
                    at=at,
                    connect=connect,
                    expected=_expected_points(plan, block, "survey"),
                )
                _note_path(out)
        elif action == "draw_backchecks":
            share = _share(args)
            cfg = rec.recurring_config(block["recurring"].get("config"))
            if share is None:
                share = cfg["backcheck_share"]
            missed = _share(args, "missed_share")
            missed = cfg["missed_share"] if missed is None else missed
            watched = sorted(team.watched(block))
            visits = service.require_read(service.study_visits(plan, visits_loader), "survey")
            done = sum(
                1
                for v in rec.latest_visits(visits["survey"]).values()
                if (v.get("answers") or {}).get("reached") == "yes"
            )
            wrong = service.same_person_backchecks(block, visits)
            out.update(
                {
                    "share": share,
                    "completed": done,
                    "already_drawn": len(service.backcheck_rows(block)),
                    "to_redraw": len(wrong),
                    "summary": (
                        f"Draw back checks: a random {round(share * 100)}% of the interviews finished so far "
                        f"({done}), topping up what was drawn before, with everybody's work checked at least once "
                        f"a week. Draw every {rec.BACKCHECK_DRAW_EVERY_DAYS} days or sooner."
                        + (f" {len(wrong)} done by the original enumerator are drawn again." if wrong else "")
                        + (f" More of the work of {_listed(watched)}, who is being watched." if watched else "")
                        + (
                            f" And {round(missed * 100)}% of the visits that found nobody, to hear whether anybody "
                            "came."
                            if missed
                            else ""
                        )
                    ),
                    "handoff": "Upload the draw's work areas to the back-check opportunity in Connect.",
                    "connect_pages": connect_pages(block, "backcheck"),
                }
            )
            if check_connect:
                out["connect_path"] = _upload_preview(plan, block, "backcheck", None, at=at, connect=connect)
                if out["connect_path"]["path"] == "connect":
                    out["handoff"] = None
                    out["summary"] += " " + out["connect_path"]["detail"]
        elif action == "assign_backchecks":
            made = service.plan_backcheck_assignment(
                plan, draw=args.get("draw"), backcheckers=_names(args.get("backcheckers"))
            )
            p = made["plan"]
            out.update(
                {
                    "draw": made["draw"],
                    "backcheckers": made["backcheckers"],
                    "team": p["enumerators"],
                    "days": _summary_days(p),
                    "assignment_csv": service.assignment_csv(made["connect_rows"]),
                    "assign_in_connect": bool(args.get("assign_in_connect")),
                    "summary": (
                        f"Draw {made['draw']}: a suggestion for {len(made['connect_rows'])} back checks among "
                        f"{len(made['backcheckers'])} people, none to the enumerator who did the interview. "
                        "The organisation decides who goes."
                        + (
                            f" {_listed(made['also_interview'])} also do interviews. {service.ASK_FOR_BACKCHECKERS}"
                            if made["also_interview"]
                            else ""
                        )
                    ),
                    "handoff": "The organisation assigns its own people. Each back check can go to anyone except "
                    "the enumerator who did the interview.",
                    "connect_pages": connect_pages(block, "backcheck"),
                }
            )
            if check_connect and args.get("assign_in_connect"):
                out["connect_path"] = _assign_preview(
                    block,
                    "backcheck",
                    made["connect_rows"],
                    supplied,
                    at=at,
                    connect=connect,
                    expected=_expected_points(plan, block, "backcheck"),
                )
                _note_path(out)
        elif action == "check_backcheck_assignment":
            found = _backcheck_assignment(plan, block, args, at=at, connect=connect)
            wrong = found["take_back"]
            out.update(
                {
                    "opportunity_id": found["opportunity_id"],
                    "assignments": found["rows"],
                    "take_back": wrong,
                    "can_run": bool(wrong),
                    "label": f"Take back {len(wrong)}" if wrong else LABELS[action],
                    "summary": _assignment_summary(found)
                    + (
                        " Taking them back removes them from that person's phone, for the organisation to assign "
                        "to somebody else."
                        if wrong
                        else ""
                    ),
                    "connect_pages": connect_pages(block, "backcheck"),
                }
            )
        elif action in TEAM_ACTIONS:
            if (block.get("recurring") or {}).get("closed_at"):
                raise ActionError("Fieldwork is closed.")
            visits = service.require_read(service.study_visits(plan, visits_loader))
            out.update(_preview_team(plan, block, action, args, visits, at=at, connect=connect))
        elif action == "close_fieldwork":
            if (block.get("recurring") or {}).get("closed_at"):
                raise ActionError("Fieldwork is already closed.")
            pending = [b for b in service.batches(block) if not b.get("issued_at")]
            out["summary"] = "Close fieldwork: the dataset becomes final and no more batches are issued" + (
                f" ({len(pending)} batch(es) never issued)." if pending else "."
            )
            if team.redo_rows(block):
                stands = team.effective(block, service.study_visits(plan, visits_loader)["survey"])
                if stands["doubtful"]:
                    out["summary"] += (
                        f" {len(stands['doubtful'])} interviews in doubt were not redone and are left out of the "
                        "results."
                    )
            out["urls_after"] = "The final dataset and codebook download from the monitor."
    except service.FollowupFieldworkError as e:
        raise ActionError(str(e)) from e
    return out


def _note_path(out: dict):
    """An assignment preview's summary and hand-off, by the path run would take."""
    path = out["connect_path"]
    if path["path"] == "connect":
        out["handoff"] = None
        out["summary"] += " " + path["detail"]
    else:
        out["summary"] += " " + path["reason"]


def run(
    da,
    plan,
    action: str,
    args: dict | None = None,
    *,
    at: datetime | None = None,
    visits_loader=None,
    connect: ConnectAccess | None = None,
) -> dict:
    """Do ``action``. ``at`` dates it (a labs-only simulation; the MCP tool checks that) and never
    reaches Connect. ``connect`` is how the action acts in Connect as the person; without it the
    work areas and the assignment are the hand-off."""
    args = args or {}
    shown = preview(plan, action, args, visits_loader=visits_loader, at=at, connect=connect, check_connect=False)
    supplied = access_ids(args.get("access_ids"))
    block = service.recurring_block(plan)
    try:
        if action == "confirm_plan":
            made = _made_plan(plan, args, at)
            service.confirm_full_plan(da, plan, made, at=at)
            # Read back, so the work areas carry the day the plan just gave them.
            plan = da.get_plan(int(plan.id))
            block = service.recurring_block(plan)
            shown["connect_upload"] = _upload(
                plan, block, "survey", _full_plan_rows(block, made), at=at, connect=connect
            )
            shown["done"] = True
            _after_upload(shown)
        elif action == "unlock_batch":
            _run_unlock(da, plan, block, args, shown, supplied, at=at, connect=connect)
        elif action == "issue_batch" and (b := _issued_batch(block, args.get("batch"))):
            # Re-send an issued batch whose work areas never reached Connect: issued in a dated
            # simulation, before the study had an opportunity, or refused (e.g. the flag 404).
            rows = service.batch_key_rows(block, b)
            shown["connect_upload"] = _upload(plan, block, "survey", rows, at=at, connect=connect)
            shown["done"] = True
            _after_upload(shown)
        elif action == "issue_batch":
            issued = service.issue_next_batch(da, plan, at=at)
            shown["done"] = bool(issued)
            shown["batch"] = int(issued["number"]) if issued else None
            if issued:
                rows = service.batch_key_rows(block, issued)
                shown["connect_upload"] = _upload(plan, block, "survey", rows, at=at, connect=connect)
                _after_upload(shown)
        elif action == "assign":
            made = service.plan_assignment(plan, batch=args.get("batch"), enumerators=_names(args.get("enumerators")))
            result = _assign_in_connect(
                block,
                "survey",
                made["connect_rows"],
                supplied,
                at=at,
                connect=connect,
                expected=_expected_points(plan, block, "survey"),
            )
            service.save_assignment(
                da,
                plan,
                made,
                at=at,
                connect=_kept(result),
                opportunity_id=_opportunity(block, "survey"),
                access_ids=supplied,
            )
            shown["connect_assignment"] = result
            _after_assignment(shown)
            _write_days(
                da,
                plan,
                "survey",
                lambda b: service.batch_key_rows(b, service.find_batch(b, made["batch"])),
                shown,
                at=at,
                connect=connect,
            )
            shown["done"] = True
        elif action == "draw_backchecks":
            drawn = service.draw_backchecks(
                da,
                plan,
                visits_loader=visits_loader,
                share=_share(args),
                missed_share=_share(args, "missed_share"),
                at=at,
            )
            shown["redrawn"] = drawn["redrawn"]
            shown["summary"] = f"{len(drawn['rows'])} back check(s) drawn." + (
                f" {drawn['redrawn']} of them replace one the original enumerator did." if drawn["redrawn"] else ""
            )
            if drawn["rows"]:
                names = _names_by_username(block, at=at, connect=connect)
                shown["org_csv"] = service.backcheck_org_csv(drawn["rows"], names)
            shown["done"] = bool(drawn["rows"])
            shown["draw"] = drawn["draw"]
            shown["drawn"] = len(drawn["rows"])
            if drawn["rows"]:
                rows = service.backcheck_work_rows(block, drawn["rows"])
                shown["connect_upload"] = _upload(plan, block, "backcheck", rows, at=at, connect=connect)
                _after_upload(shown)
                shown["summary"] += (
                    " Send the organisation the list: it assigns each one in Connect to anybody except the person "
                    "named beside it."
                )
                if not service.named_backcheckers(block):
                    shown["summary"] += " " + service.ASK_FOR_BACKCHECKERS
        elif action == "assign_backchecks":
            made = service.plan_backcheck_assignment(
                plan, draw=args.get("draw"), backcheckers=_names(args.get("backcheckers"))
            )
            for_them = bool(args.get("assign_in_connect"))
            result = (
                _assign_in_connect(
                    block,
                    "backcheck",
                    made["connect_rows"],
                    supplied,
                    at=at,
                    connect=connect,
                    expected=_expected_points(plan, block, "backcheck"),
                )
                if for_them
                else {
                    "assigned_in_connect": False,
                    "opportunity_id": _opportunity(block, "backcheck"),
                    "reason": "Kept as a suggestion: the organisation assigns its own people in Connect.",
                }
            )
            service.save_backcheck_assignment(
                da,
                plan,
                made,
                at=at,
                connect=_kept(result),
                opportunity_id=_opportunity(block, "backcheck"),
                access_ids=supplied,
            )
            shown["connect_assignment"] = result
            _after_assignment(shown)
            _write_days(
                da,
                plan,
                "backcheck",
                lambda b: service.backcheck_work_rows(b, service.backcheck_rows(b, made["draw"])),
                shown,
                at=at,
                connect=connect,
            )
            shown["done"] = True
        elif action == "check_backcheck_assignment":
            found = _backcheck_assignment(plan, block, args, at=at, connect=connect)
            wrong = set(found["take_back"])
            try:
                taken = cwa.take_back(
                    found["token"],
                    found["opportunity_id"],
                    {slug: point for slug, point in found["expected"].items() if slug in wrong},
                )
            except cwa.ConnectWorkAreaError as e:
                raise ActionError(str(e)) from e
            shown["taken_back"] = taken
            shown["summary"] = (
                f"{taken} back check(s) taken back from the enumerator who did the interview. The organisation "
                "has to assign them to somebody else."
                if taken
                else _assignment_summary(found)
            )
            shown["done"] = True
        elif action in TEAM_ACTIONS:
            visits = service.require_read(service.study_visits(plan, visits_loader))
            _run_team(da, plan, block, action, args, shown, supplied, visits, at=at, connect=connect)
        elif action == "close_fieldwork":
            shown.update(service.close_fieldwork(da, plan, at=at))
            _after_close(shown, _take_back(plan, block, at=at, connect=connect))
            shown["done"] = True
    except service.FollowupFieldworkError as e:
        raise ActionError(str(e)) from e
    return shown


def _write_days(da, plan, which: str, rows_of, shown: dict, *, at, connect):
    """After an assignment is saved, put its days on the work areas in Connect (their group)."""
    if not shown["connect_assignment"].get("assigned_in_connect"):
        return
    plan = da.get_plan(int(plan.id))
    block = service.recurring_block(plan)
    up = _upload(plan, block, which, rows_of(block), at=at, connect=connect)
    shown["days_moved"] = up.get("days_moved", 0)
    problem = up.get("days_error") or up.get("error")
    if problem:
        shown["summary"] += f" The visit days could not be written in Connect: {problem}"


def _after_upload(shown: dict):
    up = shown["connect_upload"]
    if "skipped" in up:
        shown["summary"] += f" Not uploaded to Connect: {up['skipped']}"
    elif up.get("error"):
        shown["summary"] += f" Upload to Connect failed, so it is a hand-off: {up['error']}"
    else:
        shown["handoff"] = None
        shown["summary"] += (
            f" Uploaded to opportunity {up['opportunity_id']} in Connect: {up['sent']} sent, "
            f"{up['already_in_connect']} already there."
        )
        if up.get("days_moved"):
            shown["summary"] += f" {up['days_moved']} moved to their new visit day."
        if up.get("days_error"):
            shown["summary"] += f" The visit days could not be changed in Connect: {up['days_error']}"
        if up.get("not_in_connect"):
            shown["summary"] += f" Not found in Connect afterwards: {_listed(up['not_in_connect'])}."


def _after_assignment(shown: dict):
    result = shown["connect_assignment"]
    if result["assigned_in_connect"]:
        shown["handoff"] = None
        shown["summary"] += f" Assigned in Connect (opportunity {result['opportunity_id']}): {result['assigned']}."
    else:
        shown["summary"] += " " + result["reason"]
