"""Labs-side glue for a follow-up study's fieldwork: the awarded firm, its visits, the monitor.

``survey.py`` is pure; this module reads and writes the database. Callers check plan access
first (``ProgramPlanDataAccess`` does it): every function here takes an already-loaded plan.
"""

from __future__ import annotations

from datetime import datetime

from django.db import transaction
from django.utils.dateparse import parse_datetime

from connect_labs.microplans.followup import survey


class FollowupFieldworkError(ValueError):
    """Fieldwork that cannot go ahead, with a reason the owner can act on."""


# --- A dated simulation step: what had happened by a moment ------------------------------------
#
# A time-based simulation (ace-web docs/specs/2026-12-08-time-based-simulation-design.md) dates
# its steps: a back-check draw made "at" a moment sees only the visits and batches done by then.
# Earlier frames are NOT re-rendered from these filters: each frame is a saved run of the
# ``followup_monitor`` workflow, frozen when the simulation reached it.


def parse_as_of(value) -> datetime | None:
    """``"2026-11-16"`` (the END of that day, UTC) or an ISO date-time; None when blank.

    Raises ``FollowupFieldworkError`` for anything else, so a typo never silently shows today."""
    from datetime import time, timezone

    from django.utils.dateparse import parse_date

    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    try:
        day = parse_date(text) if len(text) == 10 else None
        when = None if day is not None else parse_datetime(text)
    except ValueError:
        day = when = None
    if day is not None:
        when = datetime.combine(day, time(23, 59, 59, 999999))
    if when is None:
        raise FollowupFieldworkError(f"as_of must be a date (YYYY-MM-DD) or an ISO date-time, not {text!r}")
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _stamp(value) -> datetime | None:
    """A record's timestamp as an aware datetime (a bare date is the start of that day)."""
    if value in (None, ""):
        return None
    try:
        return parse_as_of(str(value)[:10] + "T00:00:00" if len(str(value)) == 10 else value)
    except FollowupFieldworkError:
        return None


def at_or_before(value, as_of: datetime | None) -> bool:
    """True when ``value`` is on or before ``as_of`` (always True with no ``as_of``). A record
    with no timestamp cannot be placed in time, so an ``as_of`` view leaves it out."""
    if as_of is None:
        return True
    when = _stamp(value)
    return when is not None and when <= as_of


def visits_as_of(visits: list[dict], as_of: datetime | None) -> list[dict]:
    return [v for v in visits if at_or_before(v.get("visited_at"), as_of)]


def block_as_of(block: dict, as_of: datetime | None) -> dict:
    """A copy of a follow-up block as it stood at ``as_of``: batches issued later read as not yet
    issued, back-check draws made later are gone, and ``as_of`` is recorded on it."""
    if as_of is None or not block:
        return block
    out = dict(block)
    out["as_of"] = as_of.isoformat()
    if out.get("backcheck_key"):
        out["backcheck_key"] = [r for r in out["backcheck_key"] if at_or_before(r.get("drawn_at"), as_of)]
    recurring = out.get("recurring")
    if recurring:
        recurring = dict(recurring)
        recurring["batches"] = [
            {**b, "issued_at": b.get("issued_at") if at_or_before(b.get("issued_at"), as_of) else None}
            for b in recurring.get("batches") or []
        ]
        recurring["backcheck_draws"] = [
            d for d in recurring.get("backcheck_draws") or [] if at_or_before(d.get("drawn_at"), as_of)
        ]
        out["redo_key"] = [r for r in out.get("redo_key") or [] if at_or_before(r.get("opened_at"), as_of)]
        recurring["team_log"] = [e for e in recurring.get("team_log") or [] if at_or_before(e.get("at"), as_of)]
        # The whole-study plan did not exist before it was confirmed.
        if not at_or_before((recurring.get("full_plan") or {}).get("confirmed_at"), as_of):
            recurring.pop("full_plan", None)
        out["recurring"] = recurring
    return out


def stamp_iso(at: datetime | None = None) -> str:
    """``at`` (a simulated moment) or now, as ISO."""
    from connect_labs.microplans.followup import recurring as rec

    return at.isoformat() if at is not None else rec.now_iso()


def generated_block(plan) -> dict:
    """The plan's generated follow-up block (firm list + key), or ``FollowupFieldworkError``."""
    block = ((plan.data or {}).get("followup") or {}) if plan is not None else {}
    if plan is None or (plan.data or {}).get("mode") != "followup" or "key" not in block:
        raise FollowupFieldworkError("This plan is not a generated follow-up study.")
    return block


def awarded_firm(plan_id: int):
    """``(solicitation, response)`` for the awarded response on a call made from this plan, else None.

    The call is the one whose ``source_plan_ids`` names the plan; the newest awarded response wins."""
    from connect_labs.solicitations.local_models import Solicitation, SolicitationResponse

    calls = Solicitation.objects.filter(source_plan_ids__contains=[int(plan_id)]).order_by("-pk")
    for call in calls:
        awarded = [r for r in SolicitationResponse.objects.filter(solicitation=call).order_by("-pk") if r.is_awarded]
        if awarded:
            return call, awarded[0]
    return None


def firm_slug(response) -> str:
    org = getattr(response, "llo_entity", None)
    return getattr(org, "slug", "") or (response.llo_entity_name or response.org_name or "")


def plan_visits(plan_id: int) -> list[dict]:
    from connect_labs.microplans.models import FollowupVisit

    return [v.as_dict() for v in FollowupVisit.objects.filter(plan_id=int(plan_id)).order_by("visited_at", "pk")]


def record_visits(*, program_id: int, plan, firm: str, visits: list[dict], synthetic: bool) -> dict:
    """Record the firm's visits (one per household id; a repeat replaces the earlier one).

    Each visit is checked against the firm's own list, never the key. Returns
    ``{recorded, refused: [{household_id, reason}]}``."""
    from connect_labs.microplans.models import FollowupVisit

    block = generated_block(plan)
    firm_ids = [row["id"] for row in [*issued_firm_rows(block), *(block.get("redo_key") or [])]]
    recorded, refused = 0, []
    with transaction.atomic():
        for visit in visits:
            hid = str(visit.get("household_id") or "")
            try:
                answers = survey.validate_visit(firm_ids, hid, visit.get("answers") or {})
            except survey.VisitError as e:
                refused.append({"household_id": hid, "reason": str(e)})
                continue
            when = visit.get("visited_at")
            if isinstance(when, str):
                when = parse_datetime(when)
            if not isinstance(when, datetime):
                refused.append({"household_id": hid, "reason": "visited_at must be an ISO date-time"})
                continue
            started = visit.get("started_at")
            if isinstance(started, str):
                started = parse_datetime(started)
            FollowupVisit.objects.update_or_create(
                plan_id=int(plan.id),
                household_id=hid,
                defaults={
                    "program_id": int(program_id),
                    "firm": firm[:200],
                    "enumerator": str(visit.get("enumerator") or "")[:200],
                    "lat": visit.get("lat"),
                    "lon": visit.get("lon"),
                    "visited_at": when,
                    "started_at": started if isinstance(started, datetime) else None,
                    "answers": answers,
                    "synthetic": bool(synthetic),
                },
            )
            recorded += 1
    return {"recorded": recorded, "refused": refused}


def firm_view(plan) -> dict:
    """What the firm sees of its own work: its list and which ids are done. No key."""
    block = generated_block(plan)
    visits = [v for v in plan_visits(plan.id) if not v["household_id"].startswith("BC-")]
    return survey.firm_progress(issued_firm_rows(block), visits)


def owner_monitor(plan, visits_loader=None) -> dict:
    """The owner's monitor: the firm's visits joined to the key, per group. A recurring study adds
    the monthly batches, LQAS flags and back-check agreement (``recurring_monitor``), read from its
    Connect opportunities when they are set."""
    block = generated_block(plan)
    if is_recurring(block):
        result = recurring_monitor(plan, visits_loader)
        # The per-group tables read the rolling quarter.
        result.update({k: result["rolling"][k] for k in ("groups", "total", "unmatched", "last_visit_at")})
        result["recurring"] = True
    else:
        result = survey.monitor(block["key"], plan_visits(plan.id))
        result["recurring"] = False
    award = awarded_firm(plan.id)
    if award:
        call, response = award
        result["firm"] = {
            "name": getattr(response.llo_entity, "name", "")
            or response.llo_entity_name
            or response.org_name
            or firm_slug(response),
            "solicitation_id": call.public_id,
            "response_id": response.pk,
            "demonstration_award": bool(getattr(response, "demonstration_award", False)),
        }
    else:
        result["firm"] = None
    return result


# --- a recurring study: batches, back checks and Connect -----------------------------------------


def is_recurring(block: dict | None) -> bool:
    return bool((block or {}).get("recurring"))


def recurring_block(plan) -> dict:
    """The generated block of a RECURRING follow-up plan, or ``FollowupFieldworkError``."""
    block = generated_block(plan)
    if not is_recurring(block):
        raise FollowupFieldworkError("This follow-up study is a one-off draw, not a recurring one.")
    return block


def batches(block: dict) -> list[dict]:
    return sorted(((block.get("recurring") or {}).get("batches") or []), key=lambda b: int(b["number"]))


def issued_batches(block: dict) -> list[dict]:
    return [b for b in batches(block) if b.get("issued_at")]


def find_batch(block: dict, number: int | None) -> dict:
    """The batch with this study-wide number; ``None`` means the latest issued one."""
    issued = issued_batches(block)
    if number is None:
        if not issued:
            raise FollowupFieldworkError("No batch has been issued yet.")
        return issued[-1]
    for b in batches(block):
        if int(b["number"]) == int(number):
            return b
    raise FollowupFieldworkError(f"No batch {number} in this study.")


def batch_key_rows(block: dict, batch: dict) -> list[dict]:
    from connect_labs.microplans.followup import recurring as rec

    return rec.batch_rows(block.get("key") or [], batch["quarter"], batch["batch"])


def issued_key_rows(block: dict) -> list[dict]:
    if not is_recurring(block):
        return list(block.get("key") or [])
    out = []
    for b in issued_batches(block):
        out += batch_key_rows(block, b)
    return out


def full_plan(block: dict) -> dict | None:
    """The confirmed plan of every batch (``confirm_full_plan``), or None on a study without one."""
    return (block.get("recurring") or {}).get("full_plan") or None


def planned_entries(block: dict) -> dict:
    """``{"<batch number>": {batch, starts_at, days_available, enumerators, plan}}`` of the confirmed plan."""
    return dict((full_plan(block) or {}).get("batches") or {})


def connect_key_rows(block: dict) -> list[dict]:
    """The households that are work areas in Connect: every issued batch, and every batch of a
    confirmed plan (all sent at once; an enumerator sees one only when it is assigned)."""
    planned = planned_entries(block)
    if not is_recurring(block) or not planned:
        return issued_key_rows(block)
    out = []
    for b in batches(block):
        if is_planned(block, b):
            out += batch_key_rows(block, b)
    return visit_labels(block, out)


def is_planned(block: dict, batch: dict) -> bool:
    """Whether ``batch``'s households may be handed over: issued, or in the confirmed plan (Connect
    holds them all from the start)."""
    return bool(batch.get("issued_at")) or str(int(batch["number"])) in planned_entries(block)


def visit_labels(block: dict, rows: list[dict]) -> list[dict]:
    """``rows`` with the day the confirmed plan gives each (``visit_label``: "2026-11-10 Tue, week 1").
    The date leads so that the enumerator's list, which the app sorts by this text, runs in day order.
    A batch dealt again after its unlock carries its newer days; rows of batches outside a confirmed
    plan, and rows that carry a day already, come back as they are."""
    from connect_labs.microplans.followup import recurring as rec

    labels = {}
    word, dealt = period_word(block), assignments(block)
    for number, entry in planned_entries(block).items():
        made = dealt.get(number) or entry
        for a in made["plan"]["assignments"]:
            day = rec._field_date(entry["starts_at"], int(a["day"]))
            labels[a["household_id"]] = f"{day:%Y-%m-%d %a}, {word} {number}"
    return [
        {**r, "visit_label": labels[r["id"]]} if r["id"] in labels and not r.get("visit_label") else r for r in rows
    ]


def _labelled(plan, rows: list[dict]) -> list[dict]:
    return visit_labels((plan.data or {}).get("followup") or {}, rows)


def period_word(block: dict) -> str:
    """What one batch is called to a person: "week" or "month"."""
    from connect_labs.microplans.followup import recurring as rec

    return rec.recurring_config((block.get("recurring") or {}).get("config"))["cadence"]


def issued_firm_rows(block: dict) -> list[dict]:
    """The households a field team has been given so far: every issued batch, id and point only."""
    from connect_labs.microplans.followup import recurring as rec

    if not is_recurring(block):
        return list(block.get("firm") or [])
    return rec.firm_rows_for(issued_key_rows(block))


def work_areas_for(rows: list[dict]) -> list[dict]:
    """Connect work areas for key rows (households or back checks): grid cell + ward only."""
    from connect_labs.microplans.followup import recurring as rec

    return [rec.work_area_for(row, str(row.get("ward") or "")) for row in rows]


def _csv_text(fieldnames, rows) -> str:
    import csv
    import io

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(fieldnames), extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def backcheck_org_rows(rows: list[dict], names: dict | None = None) -> list[dict]:
    """What the organisation needs to pick who does each back check: its id and point, the one person
    it must not send (the original enumerator), and the last day. No answer, group or household id."""
    from connect_labs.microplans.followup import recurring as rec

    names = names or {}
    return [
        {
            "id": r["id"],
            "lat": r["lat"],
            "lon": r["lon"],
            "do_not_send": names.get(r.get("enumerator") or "") or r.get("enumerator") or "",
            "do_not_send_username": r.get("enumerator") or "",
            "do_by": f"{due:%Y-%m-%d}" if (due := rec.backcheck_due(r)) else "",
        }
        for r in rows
    ]


def backcheck_org_csv(rows: list[dict], names: dict | None = None) -> str:
    return _csv_text(
        ("id", "lat", "lon", "do_not_send", "do_not_send_username", "do_by"), backcheck_org_rows(rows, names)
    )


def worker_names(block: dict, token: str | None) -> dict[str, str]:
    """``{username: name}`` over the study's Connect opportunities, best effort: Connect usernames are
    opaque ids, and a missing name shows the id."""
    from connect_labs.workflow.snapshot_builders import worker_names as names_by_opportunity

    opps = [o for o in connect_config(block).values() if o]
    out = {}
    for names in names_by_opportunity(opps, access_token=token).values():
        out.update(names)
    return out


def households_csv(rows: list[dict]) -> str:
    """The blinded list a field team gets: ``id, lat, lon``."""
    return _csv_text(("id", "lat", "lon"), rows)


def connect_csv(plan, rows: list[dict]) -> tuple[str, list[str]]:
    """Connect's work-area import CSV for these rows, and the labels it is missing (LGA/State).

    Built from each row's id, point, cell and ward; LGA and State come from the plan."""
    from connect_labs.microplans.core import plan as plan_lib
    from connect_labs.microplans.core.workarea import CSV_HEADERS, to_csv_rows

    lga, state = plan_lib.derive_lga_state(plan.data or {})
    csv_rows = to_csv_rows(plan_lib.to_workarea_payloads(work_areas_for(_labelled(plan, rows)), lga=lga, state=state))
    missing = [k for k, v in (("LGA", lga), ("State", state)) if not v]
    return _csv_text(CSV_HEADERS.values(), csv_rows), missing


def connect_items(plan, rows: list[dict]) -> tuple[list[dict], list[str]]:
    """The same work areas as ``connect_csv``, as items for Connect's JSON work-area create
    (``followup/connect_work_areas.py``), and the labels they are missing (LGA/State)."""
    from connect_labs.microplans.core import plan as plan_lib
    from connect_labs.microplans.core.workarea import to_api_items

    lga, state = plan_lib.derive_lga_state(plan.data or {})
    items = to_api_items(plan_lib.to_workarea_payloads(work_areas_for(_labelled(plan, rows)), lga=lga, state=state))
    missing = [k for k, v in (("LGA", lga), ("State", state)) if not v]
    return items, missing


def backcheck_rows(block: dict, draw: int | None = None) -> list[dict]:
    rows = list(block.get("backcheck_key") or [])
    if draw is not None:
        rows = [r for r in rows if int(r.get("draw") or 0) == int(draw)]
    return rows


def backcheck_work_rows(block: dict, rows: list[dict]) -> list[dict]:
    """Back-check rows with the ward of the household they re-visit and the date the app shows
    (``visit_label``, as on the survey's work areas): the day to go once labs has assigned them in
    Connect, else the last day to do them, since the organisation decides who goes and when."""
    from connect_labs.microplans.followup import recurring as rec

    wards = {r["id"]: r.get("ward") for r in block.get("key") or []}
    labels = {r["id"]: f"{due:%Y-%m-%d %a}, back check due" for r in rows if (due := rec.backcheck_due(r))}
    for made in backcheck_assignments(block).values():
        if not (made.get("connect") or {}).get("assigned_in_connect"):
            continue
        for a in made["plan"]["assignments"]:
            day = rec._field_date(made["assigned_at"], int(a["day"]))
            labels[a["household_id"]] = f"{day:%Y-%m-%d %a}, back check"
    return [
        {
            **r,
            "ward": wards.get(r["household_id"]) or "",
            **({"visit_label": labels[r["id"]]} if r["id"] in labels else {}),
        }
        for r in rows
    ]


def connect_config(block: dict) -> dict:
    connect = dict((block or {}).get("connect") or {})
    return {
        "survey_opportunity_id": connect.get("survey_opportunity_id"),
        "backcheck_opportunity_id": connect.get("backcheck_opportunity_id"),
    }


def _local_visits(plan_id: int) -> tuple[list[dict], list[dict]]:
    """Simulated / labs-recorded visits, split into survey and back-check visits."""
    from connect_labs.microplans.models import FollowupVisit

    survey_visits, bc_visits = [], []
    for v in FollowupVisit.objects.filter(plan_id=int(plan_id)).order_by("visited_at", "pk"):
        row = v.as_dict()
        (bc_visits if v.household_id.startswith("BC-") else survey_visits).append(row)
    return survey_visits, bc_visits


def study_visits(plan, visits_loader=None) -> dict:
    """The study's survey and back-check visits: from its Connect opportunities when they are set
    (``visits_loader(opportunity_id)`` reads one as the caller), else the labs-recorded ones.

    Returns ``{source, survey, backcheck, errors}``."""
    from connect_labs.microplans.followup import connect_visits

    block = (plan.data or {}).get("followup") or {}
    connect = connect_config(block)
    if not (connect["survey_opportunity_id"] or connect["backcheck_opportunity_id"]):
        survey_visits, bc_visits = _local_visits(plan.id)
        return _checked_by_another(
            block, {"source": "labs", "survey": survey_visits, "backcheck": bc_visits, "errors": []}
        )
    if visits_loader is None:
        raise FollowupFieldworkError("Reading the Connect opportunities needs a Connect login.")
    out = {"source": "connect", "survey": [], "backcheck": [], "errors": [], "opportunities": connect}
    for which, opp, normalise in (
        ("survey", connect["survey_opportunity_id"], connect_visits.survey_visits),
        ("backcheck", connect["backcheck_opportunity_id"], connect_visits.backcheck_visits),
    ):
        if not opp:
            continue
        try:
            out[which] = normalise(visits_loader(int(opp)))
        except Exception as e:  # noqa: BLE001 -- one unreadable opportunity must not blank the other
            out["errors"].append(f"Could not read opportunity {opp}: {e}")
            out.setdefault("failed", {})[which] = f"Could not read opportunity {opp} from Connect: {e}."
    return _checked_by_another(block, out)


def _checked_by_another(block: dict, visits: dict) -> dict:
    """``visits`` with the back checks made by the original enumerator taken out of ``backcheck``
    (into ``backcheck_same_person``), so that nothing downstream counts one."""
    from connect_labs.microplans.followup import recurring as rec

    valid, same = rec.split_backcheck_visits(backcheck_rows(block), visits["backcheck"])
    return {**visits, "backcheck": valid, "backcheck_same_person": same}


def same_person_backchecks(block: dict, visits: dict) -> list[dict]:
    """The standing back checks whose only visit was by the original enumerator: each has to be done
    again by somebody else. ``{id, household_id, enumerator, visited_at}``."""
    from connect_labs.microplans.followup import recurring as rec

    done = {v.get("household_id") for v in visits["backcheck"]}
    same = rec.latest_visits(visits.get("backcheck_same_person") or [])
    return [
        {
            "id": r["id"],
            "household_id": r["household_id"],
            "enumerator": r.get("enumerator") or "",
            "visited_at": str(same[r["id"]].get("visited_at") or ""),
        }
        for r in rec.live_backcheck_rows(backcheck_rows(block))
        if r["id"] in same and r["id"] not in done
    ]


def require_read(visits: dict, *kinds: str) -> dict:
    """``visits`` (``study_visits``), refused when an opportunity could not be read: a draw or a final
    dataset made from it would say nobody was interviewed. ``kinds`` limits it to those reads."""
    failed = [e for k, e in visits.get("failed", {}).items() if not kinds or k in kinds]
    if failed:
        raise FollowupFieldworkError(" ".join(failed) + " Nothing was done; try again.")
    return visits


def recurring_monitor(plan, visits_loader=None) -> dict:
    from connect_labs.microplans.followup import recurring as rec
    from connect_labs.microplans.followup import team

    block = recurring_block(plan)
    visits = study_visits(plan, visits_loader)
    standing = rec.live_backcheck_rows(backcheck_rows(block))
    stands = team.effective(block, visits["survey"])
    # Answers in doubt say nothing until they are redone; what a back check is held against stays the
    # interview it was drawn from.
    result = rec.monitor(
        block.get("key") or [],
        batches(block),
        [v for v in stands["visits"] if v.get("household_id") not in stands["doubtful"]],
        standing,
        visits["backcheck"],
        first_visits=stands["first"],
    )
    result["team"] = team.summary(block, visits["survey"])
    result["backchecks"]["same_person"] = same_person_backchecks(block, visits)
    interviewers = survey_team(block, visits["survey"])
    result["backchecks"]["by_interviewers"] = sum(
        1
        for v in rec.latest_visits(visits["backcheck"]).values()
        if str(v.get("enumerator") or "").strip().casefold() in interviewers
    )
    if not block["recurring"].get("closed_at"):
        result["backchecks"]["next_draw"] = rec.next_draw(
            [
                v
                for v in rec.latest_visits(visits["survey"]).values()
                if (v.get("answers") or {}).get("reached") == survey.YES
            ],
            backcheck_rows(block),
        )
    from connect_labs.microplans.followup import fieldwork_monitor

    cfg = rec.recurring_config(block["recurring"].get("config"))
    result["fieldwork"] = fieldwork_monitor.fieldwork(
        block.get("key") or [],
        batches(block),
        assignments(block),
        stands["first"],
        standing,
        visits["backcheck"],
        result["backchecks"],
        cadence=cfg["cadence"],
        full_plan=full_plan(block),
        doubtful=stands["doubtful"],
        redone=stands["redone"],
        people=team.status(block),
    )
    seen = {e["enumerator"]: e for e in result["fieldwork"]["enumerators"]}
    for e in result["backchecks"]["enumerators"]:
        if (mine := seen.get(e["enumerator"])) is None:
            continue
        if mine["status"] == team.OFF:
            e["next_step"] = "Taken off the study"
        else:
            e["next_step"] = rec.backcheck_next_step(
                mine["backcheck_disagreement"], mine["backcheck_n"], e["refuted"], mine["backcheck_stop"]
            )
    result["cadence"] = cfg["cadence"]
    result["analysis"] = final_analysis(block, visits, result["fieldwork"])
    result["source"] = visits["source"]
    result["errors"] = visits["errors"]
    result["connect"] = connect_config(block)
    result["quarters"] = [
        {k: q.get(k) for k in ("quarter", "drawn_at", "notes")} for q in (block["recurring"].get("quarters") or [])
    ]
    result["batches"] = [
        {
            "number": int(b["number"]),
            "quarter": int(b["quarter"]),
            "batch": int(b["batch"]),
            "households": int(b.get("households") or 0),
            "issued_at": b.get("issued_at"),
        }
        for b in batches(block)
    ]
    return result


def final_dataset(
    block: dict, visits: dict, fieldwork: dict | None = None, *, as_first_recorded: bool = False
) -> dict:
    """The cleaned final dataset (``followup/analysis.py``) of a recurring study's issued households.
    ``as_first_recorded`` ignores redone interviews and doubts: what it would have been without them."""
    from connect_labs.microplans.followup import analysis, fieldwork_monitor
    from connect_labs.microplans.followup import recurring as rec
    from connect_labs.microplans.followup import team

    if fieldwork is None:
        fieldwork = {"enumerators": []}
    stands = team.effective(block, visits["survey"])
    flags = {
        e["enumerator"]: True
        for e in fieldwork.get("enumerators") or []
        if e.get("backcheck_disagreement") is not None
        and e["backcheck_disagreement"] > fieldwork_monitor.BACKCHECK_RED_FLAG
        or e.get("backcheck_stop")
    }
    keys = {(int(b["quarter"]), int(b["batch"])) for b in issued_batches(block)}
    return analysis.dataset(
        block.get("key") or [],
        keys,
        stands["first"] if as_first_recorded else stands["visits"],
        rec.live_backcheck_rows(backcheck_rows(block)),
        visits["backcheck"],
        flags,
        first_visits=stands["first"],
        doubtful=set() if as_first_recorded else stands["doubtful"],
    )


def final_analysis(block: dict, visits: dict, fieldwork: dict) -> dict | None:
    """The analysis of the final dataset, and how the dataset was cleaned. ``closed`` says whether
    fieldwork is closed (until then it is an interim reading)."""
    from collections import Counter

    from connect_labs.microplans.followup import analysis

    if not issued_batches(block):
        return None
    data = final_dataset(block, visits, fieldwork)
    rows = data["rows"]
    result = analysis.analyse(rows)
    outcomes = Counter(r["outcome"] for r in rows)
    interviews = [r for r in rows if r["outcome"] == "completed"]  # the flags are about interviews, not visits
    result["cleaning"] = {
        "households": len(rows),
        "outcomes": dict(outcomes),
        "flag_short": sum(1 for r in interviews if r["flag_short"] == "yes"),
        "flag_gps_far": sum(1 for r in interviews if r["flag_gps_far"] == "yes"),
        "flag_enumerator_backcheck": sum(1 for r in interviews if r["flag_enumerator_backcheck"] == "yes"),
        "backchecked": sum(1 for r in rows if r["backchecked"] == "yes"),
        "backcheck_disagree": sum(1 for r in rows if r["backcheck_agrees"] == "no"),
        "variables": len(data["codebook"]),
    }
    result["cleaning"]["redone"] = sum(1 for r in rows if r["redone"] == "yes")
    result["cleaning"]["left_out"] = outcomes.get("doubtful", 0)
    if block.get("redo_key"):
        # Beside the result: the same estimates had nobody acted, so the difference it made is in view.
        first = analysis.analyse(final_dataset(block, visits, fieldwork, as_first_recorded=True)["rows"])
        result["as_first_recorded"] = {k: first[k] for k in ("estimates", "comparison", "interviewed")}
    result["codebook"] = data["codebook"]
    closed = (block.get("recurring") or {}).get("closed_at")
    result["closed"] = bool(closed)
    result["closed_at"] = closed
    result["summary"] = (
        "Final" if closed else "Interim"
    ) + f": {result['interviewed']} of {result['issued']} issued households interviewed."
    return result


def close_fieldwork(da, plan, at: datetime | None = None) -> dict:
    """Close the study's fieldwork: no more batches; the dataset is final from here."""
    block = dict(recurring_block(plan))
    block["recurring"] = dict(block["recurring"])
    if block["recurring"].get("closed_at"):
        raise FollowupFieldworkError("Fieldwork is already closed.")
    block["recurring"]["closed_at"] = stamp_iso(at)
    _save_followup(da, plan, block)
    return {"closed_at": block["recurring"]["closed_at"]}


def rewind(da, plan, to: datetime) -> dict:
    """Put a SIMULATED recurring study back to how it stood at ``to``, keeping its households.

    Batches issued later are unissued; later work plans, back-check draws and the close are undone;
    simulated visits finished later are deleted. A same-seed regenerate is not a substitute: the
    building data behind the area samples changes, so it can draw different households.

    Refused for a study whose Connect opportunity is set (its visits are real), and for a moment
    before a quarter of its households was drawn."""
    from connect_labs.microplans.models import FollowupVisit

    block = recurring_block(plan)
    if any(connect_config(block).values()):
        raise FollowupFieldworkError("This study reads a Connect opportunity; only a simulated one can be rewound.")
    late = [q for q in block["recurring"].get("quarters") or [] if not at_or_before(q.get("drawn_at"), to)]
    if late:
        raise FollowupFieldworkError(
            f"Quarter {late[0].get('quarter')}'s households were drawn after {to.isoformat()}; pick a later moment."
        )
    if FollowupVisit.objects.filter(plan_id=int(plan.id), synthetic=False).exists():
        raise FollowupFieldworkError("This study has real visits; only a simulated one can be rewound.")
    before = {
        "issued_batches": len(issued_batches(block)),
        "assigned_batches": len(assignments(block)),
        "backchecks": len(backcheck_rows(block)),
        "closed_at": block["recurring"].get("closed_at"),
    }
    late_steps = [e for e in block["recurring"].get("team_log") or [] if not at_or_before(e.get("at"), to)]
    block = block_as_of(block, to)
    block.pop("as_of", None)
    recurring = block["recurring"]
    # A handover rewrites the work plans in place, so undoing it puts back the ones it replaced. The
    # earliest step undone holds how things stood before any of them.
    for step in reversed(late_steps):
        for name, kept in (step.get("before") or {}).items():
            if name == "full_plan" and not at_or_before((kept or {}).get("confirmed_at"), to):
                continue
            if kept is None:
                recurring.pop(name, None)
            else:
                recurring[name] = kept
    for name in ("assignments", "backcheck_assignments"):
        recurring[name] = {
            k: v for k, v in (recurring.get(name) or {}).items() if at_or_before(v.get("assigned_at"), to)
        }
    if not at_or_before(recurring.get("closed_at"), to):
        recurring.pop("closed_at", None)
    recurring["next_backcheck"] = len(backcheck_rows(block)) + 1
    with transaction.atomic():
        deleted, _ = FollowupVisit.objects.filter(plan_id=int(plan.id), synthetic=True, visited_at__gt=to).delete()
        _save_followup(da, plan, block)
    return {
        "rewound_to": to.isoformat(),
        "before": before,
        "after": {
            "issued_batches": len(issued_batches(block)),
            "assigned_batches": len(assignments(block)),
            "backchecks": len(backcheck_rows(block)),
            "closed_at": recurring.get("closed_at"),
        },
        "visits_deleted": deleted,
    }


def _save_followup(da, plan, block: dict):
    """Write the follow-up block back, with the plan's work areas = every household Connect holds."""
    return da.update_followup(
        int(plan.id),
        followup=block,
        work_areas=work_areas_for(connect_key_rows(block)) if is_recurring(block) else None,
        base_revision=(plan.data or {}).get("revision"),
    )


def issue_next_batch(da, plan, at: datetime | None = None) -> dict | None:
    """Issue the next batch of the current quarter. Returns it, or None when the quarter's batches
    are all out (draw the next quarter). ``at`` dates the issue at a simulated moment."""
    block = dict(recurring_block(plan))
    block["recurring"] = dict(block["recurring"])
    if block["recurring"].get("closed_at"):
        raise FollowupFieldworkError("Fieldwork is closed: no more batches are issued.")
    all_batches = [dict(b) for b in batches(block)]
    pending = [b for b in all_batches if not b.get("issued_at")]
    if not pending:
        return None
    if str(int(pending[0]["number"])) in planned_entries(block):
        raise FollowupFieldworkError(
            f"The full plan is confirmed: unlock {period_word(block)} {pending[0]['number']} (unlock_batch) "
            "instead of issuing it."
        )
    pending[0]["issued_at"] = stamp_iso(at)
    block["recurring"]["batches"] = all_batches
    _save_followup(da, plan, block)
    return pending[0]


def survey_team(block: dict, survey_visits: list[dict] | None = None) -> set[str]:
    """Everybody who does (or is planned to do) the study's interviews, case-folded."""
    entries = [*assignments(block).values(), *planned_entries(block).values()]
    names = {str(e) for a in entries for e in a.get("enumerators") or []}
    names |= {str(v.get("enumerator") or "") for v in survey_visits or []}
    return {n.strip().casefold() for n in names if n.strip()}


#: What the organisation is asked for, while it has named nobody.
ASK_FOR_BACKCHECKERS = (
    "Ask the organisation to name one or two people who only do back checks. If it cannot, somebody outside its "
    "team should re-check a few."
)


def named_backcheckers(block: dict) -> list[str]:
    """The people the organisation named to do only back checks."""
    return list((block.get("recurring") or {}).get("backcheckers") or [])


def draw_backchecks(
    da,
    plan,
    *,
    visits_loader=None,
    share: float | None = None,
    missed_share: float | None = None,
    batch: int | None = None,
    at: datetime | None = None,
) -> dict:
    """Draw back checks from the survey visits completed so far (reached = yes), and draw again the ones
    the original enumerator did. Meant to be run every few days (``recurring.BACKCHECK_DRAW_EVERY_DAYS``):
    each draw tops every batch up to its share and gives everybody one a week. A ``share`` given here is
    kept for the study's later draws.

    Returns ``{draw, rows, redrawn, share}`` (rows = the new back-check key rows; an empty list when
    every batch already has its share and everybody was checked this week). People being watched
    (``team.py``) get extra ones, and ``missed_share`` of the visits that found nobody are re-visited."""
    from connect_labs.microplans.followup import recurring as rec
    from connect_labs.microplans.followup import team

    block = dict(recurring_block(plan))
    block["recurring"] = dict(block["recurring"])
    cfg = rec.recurring_config(block["recurring"].get("config"))
    keep_share = share is not None or missed_share is not None
    share = cfg["backcheck_share"] if share is None else max(0.0, min(1.0, float(share)))
    missed_share = cfg["missed_share"] if missed_share is None else max(0.0, min(1.0, float(missed_share)))
    if keep_share:
        block["recurring"]["config"] = {
            **(block["recurring"].get("config") or {}),
            "backcheck_share": share,
            "missed_share": missed_share,
        }
    visits = require_read(study_visits(plan, visits_loader), "survey")
    # A draw made at a simulated moment sees only the visits done by then.
    visits["survey"] = visits_as_of(visits["survey"], at)
    ready = issued_batches(block_as_of(block, at))
    if batch is not None:
        chosen = int(find_batch(block, int(batch))["number"])
        ready = [b for b in ready if int(b["number"]) == chosen]
    ready = {(int(b["quarter"]), int(b["batch"])) for b in ready}
    stands = team.effective(block, visits["survey"])
    latest = [
        v for v in rec.latest_visits(stands["visits"]).values() if v.get("household_id") not in stands["doubtful"]
    ]
    completed = [v for v in latest if (v.get("answers") or {}).get("reached") == survey.YES]
    already = backcheck_rows(block)
    draw = 1 + max([int(r.get("draw") or 0) for r in already] or [0])
    wrong = {
        r["id"]
        for r in same_person_backchecks(
            block,
            {
                "backcheck": visits_as_of(visits["backcheck"], at),
                "backcheck_same_person": visits_as_of(visits["backcheck_same_person"], at),
            },
        )
    }
    redo = [r for r in already if r["id"] in wrong and (int(r["quarter"]), int(r["batch"])) in ready]
    rows = rec.draw_backchecks(
        block.get("key") or [],
        completed,
        already,
        share=share,
        seed=int((block.get("config") or {}).get("seed") or 1) + 104729 * draw,
        start_number=int(block["recurring"].get("next_backcheck") or 1),
        occupied=rec.occupied_cells(already),
        draw=draw,
        now=at,
        batches=ready,
        redo=redo,
        watched=team.watched(block),
        missed=[v for v in latest if (v.get("answers") or {}).get("reached") != survey.YES],
        missed_share=missed_share,
    )
    if rows:
        for r in rows:
            r["drawn_at"] = stamp_iso(at)
        block["backcheck_key"] = already + rows
        block["recurring"]["next_backcheck"] = int(block["recurring"].get("next_backcheck") or 1) + len(rows)
        draws = list(block["recurring"].get("backcheck_draws") or [])
        draws.append({"draw": draw, "drawn_at": stamp_iso(at), "rows": len(rows), "source": visits["source"]})
        block["recurring"]["backcheck_draws"] = draws
    if rows or keep_share:
        _save_followup(da, plan, block)
    return {
        "draw": draw if rows else None,
        "rows": rows,
        "share": share,
        "redrawn": len(redo),
        "source": visits["source"],
        "errors": visits["errors"],
    }


def enumerator_names(prefix: str, n: int) -> list[str]:
    """Placeholder names for a team of ``n`` (``enumerator-1`` …) until real usernames are given."""
    return [f"{prefix}-{i}" for i in range(1, int(n) + 1)]


def assignments(block: dict) -> dict:
    """The work plans made so far: ``{"<batch number>": {...}}``."""
    return dict((block.get("recurring") or {}).get("assignments") or {})


def backcheck_assignments(block: dict) -> dict:
    """The back-check work plans made so far: ``{"<draw>": {...}}``."""
    return dict((block.get("recurring") or {}).get("backcheck_assignments") or {})


def plan_assignment(plan, *, batch: int | None = None, enumerators: list[str] | None = None) -> dict:
    """The work plan for an issued batch, WITHOUT saving it: territories, days and distance flags.

    ``batch`` defaults to the latest issued batch; ``enumerators`` to the study's team size as
    placeholder names. Returns ``{batch, enumerators, plan, connect_rows}``: ``connect_rows`` is the
    work-area-to-username assignment, made in Connect through its API (``actions.run``) or by a
    person from ``assignment_csv``."""
    from connect_labs.microplans.followup import recurring as rec
    from connect_labs.microplans.followup import workplan

    block = recurring_block(plan)
    issued = issued_batches(block)
    if not issued:
        raise FollowupFieldworkError("No batch is issued yet: issue a batch before assigning it.")
    chosen = find_batch(block, int(batch)) if batch is not None else issued[-1]
    if not chosen.get("issued_at"):
        raise FollowupFieldworkError(f"Batch {chosen['number']} is not issued yet.")
    cfg = rec.recurring_config(block["recurring"].get("config"))
    names = [str(e).strip() for e in (enumerators or []) if str(e).strip()] or enumerator_names(
        "enumerator", cfg["enumerators"]
    )
    rows = batch_key_rows(block, chosen)
    made = workplan.plan_batch(
        [{"id": r["id"], "lat": r["lat"], "lon": r["lon"]} for r in rows],
        names,
        max_days=(planned_entries(block).get(str(int(chosen["number"]))) or {}).get("days_available"),
    )
    return {
        "batch": int(chosen["number"]),
        "enumerators": names,
        "plan": made,
        "connect_rows": _connect_rows(made),
    }


def _connect_rows(made: dict) -> list[dict]:
    return [
        {"work_area": a["household_id"], "username": a["enumerator"], "day": a["day"], "order": a["order"]}
        for a in made["assignments"]
    ]


def make_full_plan(plan, *, enumerators: list[str] | None = None, start=None, at: datetime | None = None) -> dict:
    """The work plan of EVERY batch not yet out, WITHOUT saving it, and whether it fits.

    The first is unlocked at ``start`` (default: ``at``, else now) and the others a week (or month)
    apart. Each enumerator's households must fit in the field days before the next unlock; when they
    do not, ``problems`` says who and when, and ``enumerators_needed`` how many people it takes. A
    long walk is counted (``flagged_days``) but does not stop the plan: a far household is still in
    the sample.

    With no ``start``, a plan made while a batch is out begins once its enumerators have finished it.
    An explicit earlier ``start`` is allowed (they may be done early), and ``overlap`` says so.

    Returns ``{batches: [entry], enumerators, fits, problems, enumerators_needed, ...totals}``."""
    import math

    from connect_labs.microplans.followup import recurring as rec
    from connect_labs.microplans.followup import workplan

    block = recurring_block(plan)
    if block["recurring"].get("closed_at"):
        raise FollowupFieldworkError("Fieldwork is closed: there is nothing left to plan.")
    pending = [b for b in batches(block) if not b.get("issued_at")]
    if not pending:
        raise FollowupFieldworkError("Every batch is already out: there is nothing left to plan.")
    cfg = rec.recurring_config(block["recurring"].get("config"))
    word = cfg["cadence"]
    names = list(dict.fromkeys(str(e).strip() for e in (enumerators or []) if str(e).strip()))
    # Planned before: the same team, unless told otherwise. Never planned: placeholders to size it.
    names = names or list((full_plan(block) or {}).get("enumerators") or [])
    names = names or enumerator_names("enumerator", cfg["enumerators"])
    first = parse_as_of(str(start)[:10] + "T00:00:00") if start else (at or parse_as_of(rec.now_iso()))
    out = _planned_until(block, names)
    if out and not start and first.date() < out["day"]:
        first = first.replace(year=out["day"].year, month=out["day"].month, day=out["day"].day)
    # A batch starting on a day has its first visits the day after, so the same day is no overlap.
    overlap = (
        f"{word.capitalize()} {out['batch']} is already out and {out['enumerator']} has visits planned in it until "
        f"{out['day'].isoformat()}: starting before then gives them two days' work at once."
        if out and first.date() < out["day"]
        else None
    )
    starts = rec.period_starts(first, len(pending) + 1, word)
    cap = workplan.THRESHOLDS["interviews_per_day"]
    entries, problems, needed = [], [], 1
    for i, b in enumerate(pending):
        rows = batch_key_rows(block, b)
        available = rec.field_days(starts[i], starts[i + 1])
        made = workplan.plan_batch(
            [{"id": r["id"], "lat": r["lat"], "lon": r["lon"]} for r in rows], names, max_days=available
        )
        for e in made["enumerators"]:
            if e["days"] > available:
                problems.append(
                    f"{word.capitalize()} {b['number']}: {e['enumerator']} needs {e['days']} field days "
                    f"for {e['households']} households and has {available}."
                )
        needed = max(needed, math.ceil(len(rows) / (cap * available)))
        entries.append(
            {
                "batch": int(b["number"]),
                "starts_at": starts[i].isoformat(),
                "days_available": available,
                "enumerators": names,
                "plan": made,
            }
        )
    days = [d for e in entries for d in e["plan"]["days"]]
    last = max(
        (rec._field_date(e["starts_at"], d["day"]).date() for e in entries for d in e["plan"]["days"]), default=None
    )
    return {
        "batches": entries,
        "enumerators": names,
        "households": sum(len(d["households"]) for d in days),
        "enumerator_days": len(days),
        "enumerator_days_available": len(names) * sum(e["days_available"] for e in entries),
        "flagged_days": sum(1 for d in days if d["status"] == "flag"),
        "review_days": sum(1 for d in days if d["status"] == "review"),
        "first_day": rec._field_date(entries[0]["starts_at"], 1).date().isoformat(),
        "last_day": last.isoformat() if last else None,
        "fits": not problems,
        "problems": problems,
        "enumerators_needed": needed,
        "overlap": overlap,
    }


def _planned_until(block: dict, names: list[str]) -> dict | None:
    """The last planned visit day, in the batches already out, of anyone in ``names``:
    ``{day, batch, enumerator}``, or None when none of them has one."""
    from connect_labs.microplans.followup import recurring as rec

    kept, last = assignments(block), None
    for b in issued_batches(block):
        entry = kept.get(str(int(b["number"])))
        if not entry:
            continue
        # Nobody walks a batch before it is unlocked, so one unlocked late runs late.
        starts = [parse_as_of(x) for x in (entry.get("starts_at"), b["issued_at"]) if x]
        for d in entry["plan"]["days"]:
            day = rec._field_date(max(starts), d["day"]).date()
            if d["enumerator"] in names and (last is None or day > last["day"]):
                last = {"day": day, "batch": int(b["number"]), "enumerator": d["enumerator"]}
    return last


def with_full_plan(block: dict, made: dict, at: datetime | None = None) -> dict:
    """``block`` as it stands once ``made`` is the plan: the batches already out keep theirs."""
    entries = planned_entries(block)
    entries.update({str(e["batch"]): e for e in made["batches"]})
    full = {"confirmed_at": stamp_iso(at), "enumerators": made["enumerators"], "batches": entries}
    return {**block, "recurring": {**block["recurring"], "full_plan": full}}


def confirm_full_plan(da, plan, made: dict, at: datetime | None = None) -> dict:
    """Keep a plan made by ``make_full_plan`` as THE plan. Refused when it does not fit. Confirming
    again re-plans only the batches not yet unlocked; what is out stays as it was."""
    if not made["fits"]:
        raise FollowupFieldworkError(
            "The plan does not fit, so it cannot be confirmed. " + " ".join(made["problems"]) + " "
            f"It takes {made['enumerators_needed']} enumerators."
        )
    block = with_full_plan(recurring_block(plan), made, at)
    _save_followup(da, plan, block)
    return block["recurring"]["full_plan"]


def planned_unlock(plan, number: int | None = None) -> dict:
    """The next batch to unlock under the confirmed plan (or an unlocked ``number``, to send its
    assignment again): ``{batch, again, entry, connect_rows}``. Changes nothing."""
    block = recurring_block(plan)
    word, entries = period_word(block), planned_entries(block)
    if not entries:
        raise FollowupFieldworkError("Confirm the full plan first (confirm_plan): unlocking follows it.")
    if number is not None:
        chosen = find_batch(block, int(number))
    else:
        chosen = next((b for b in batches(block) if not b.get("issued_at")), None)
        if chosen is None:
            raise FollowupFieldworkError(f"Every {word} is already unlocked.")
    n = int(chosen["number"])
    if str(n) not in entries:
        raise FollowupFieldworkError(f"{word.capitalize()} {n} is not in the confirmed plan: confirm the plan again.")
    again = bool(chosen.get("issued_at"))
    if not again:
        if block["recurring"].get("closed_at"):
            raise FollowupFieldworkError(f"Fieldwork is closed: no more {word}s are unlocked.")
        earlier = [int(b["number"]) for b in batches(block) if int(b["number"]) < n and not b.get("issued_at")]
        if earlier:
            raise FollowupFieldworkError(f"Unlock {word} {earlier[0]} first.")
    # A batch re-dealt after it was unlocked (action ``assign``) keeps its newer assignment.
    entry = (assignments(block).get(str(n)) if again else None) or entries[str(n)]
    return {"batch": n, "again": again, "entry": entry, "connect_rows": _connect_rows(entry["plan"])}


def save_unlock(
    da,
    plan,
    unlock: dict,
    at: datetime | None = None,
    *,
    connect: dict | None = None,
    opportunity_id=None,
    access_ids: dict | None = None,
):
    """Record an unlock: the batch is out, with the assignment the confirmed plan gave it."""
    block = dict(recurring_block(plan))
    block["recurring"] = dict(block["recurring"])
    number = str(unlock["batch"])
    when = stamp_iso(at)
    if not unlock["again"]:
        block["recurring"]["batches"] = [
            {**b, "issued_at": when} if int(b["number"]) == unlock["batch"] else b for b in batches(block)
        ]
    kept = assignments(block)
    kept[number] = {
        **{k: v for k, v in unlock["entry"].items() if k != "connect"},
        "assigned_at": unlock["entry"].get("assigned_at") or when,
        **({"connect": connect} if connect else {}),
    }
    block["recurring"]["assignments"] = kept
    _keep_connect(block, opportunity_id, access_ids)
    _save_followup(da, plan, block)


def connect_access_ids(block: dict, opportunity_id) -> dict:
    """The username -> Connect OpportunityAccess id mapping kept for one opportunity (given to an
    action's ``access_ids`` before, and reused): ``{username: access_id}``."""
    if not opportunity_id:
        return {}
    kept = ((block.get("recurring") or {}).get("connect_access_ids") or {}).get(str(int(opportunity_id))) or {}
    return {str(k): int(v) for k, v in kept.items()}


def _keep_connect(block: dict, opportunity_id, access_ids: dict | None):
    """Merge a supplied username -> access id mapping into the block, per opportunity."""
    if not opportunity_id or not access_ids:
        return
    every = dict(block["recurring"].get("connect_access_ids") or {})
    key = str(int(opportunity_id))
    every[key] = {**(every.get(key) or {}), **{str(k): int(v) for k, v in access_ids.items()}}
    block["recurring"]["connect_access_ids"] = every


def save_assignment(
    da,
    plan,
    assignment: dict,
    at: datetime | None = None,
    *,
    connect: dict | None = None,
    opportunity_id=None,
    access_ids: dict | None = None,
) -> dict:
    """Keep a work plan made by ``plan_assignment`` on the study (replacing that batch's earlier one).

    ``connect`` is what happened in Connect (``connect_assignment``), kept with it; ``access_ids``
    (username -> Connect access id) are kept for ``opportunity_id`` so later assignments reuse them."""
    block = dict(recurring_block(plan))
    block["recurring"] = dict(block["recurring"])
    kept = assignments(block)
    planned = planned_entries(block).get(str(int(assignment["batch"]))) or {}
    kept[str(int(assignment["batch"]))] = {
        "batch": int(assignment["batch"]),
        # Re-dealing an unlocked batch keeps its dates in the confirmed plan.
        **{k: planned[k] for k in ("starts_at", "days_available") if k in planned},
        "assigned_at": stamp_iso(at),
        "enumerators": list(assignment["enumerators"]),
        "plan": assignment["plan"],
        **({"connect": connect} if connect else {}),
    }
    block["recurring"]["assignments"] = kept
    _keep_connect(block, opportunity_id, access_ids)
    _save_followup(da, plan, block)
    return kept[str(int(assignment["batch"]))]


def plan_backcheck_assignment(plan, *, draw: int | None = None, backcheckers: list[str] | None = None) -> dict:
    """Who could do a draw's back checks (default: the latest draw), by proximity: a suggestion for the
    organisation, which decides. By default the people it named to do only back checks; while it has
    named nobody, its enumerators check each other's work. Refused when a back check could only go to
    the enumerator whose interview it checks. Not saved."""
    from connect_labs.microplans.followup import recurring as rec
    from connect_labs.microplans.followup import team, workplan

    block = recurring_block(plan)
    rows = backcheck_rows(block)
    if not rows:
        raise FollowupFieldworkError("No back checks are drawn yet.")
    draw = int(draw) if draw is not None else max(int(r.get("draw") or 0) for r in rows)
    rows = [r for r in rows if int(r.get("draw") or 0) == draw]
    if not rows:
        raise FollowupFieldworkError(f"Draw {draw} has no back checks.")
    cfg = rec.recurring_config(block["recurring"].get("config"))
    gone = team.off(block)
    enumerators = sorted({str(e) for a in assignments(block).values() for e in a.get("enumerators") or [] if e})
    chosen = [str(e).strip() for e in (backcheckers or []) if str(e).strip()]
    refused = [n for n in chosen if any(rec.same_person(n, g) for g in gone)]
    if refused:
        raise FollowupFieldworkError(f"{', '.join(refused)} was taken off the study and cannot do back checks.")
    names = (
        chosen
        or [n for n in named_backcheckers(block) or enumerators if not any(rec.same_person(n, g) for g in gone)]
        or enumerator_names("backchecker", cfg["backcheckers"])
    )
    made = workplan.assign_backchecks(
        [{"id": r["id"], "lat": r["lat"], "lon": r["lon"], "enumerator": r.get("enumerator") or ""} for r in rows],
        names,
    )
    if made["conflicts"]:
        raise FollowupFieldworkError(
            f"{len(made['conflicts'])} back check(s) ({', '.join(made['conflicts'][:10])}) could only go to the "
            "enumerator who did the interview. A back check must be done by somebody else: add another person."
        )
    connect_rows = [
        {"work_area": a["household_id"], "username": a["enumerator"], "day": a["day"], "order": a["order"]}
        for a in made["assignments"]
    ]
    interviewers = survey_team(block)
    return {
        "draw": draw,
        "backcheckers": names,
        "named": bool(backcheckers),
        "also_interview": [n for n in names if n.casefold() in interviewers],
        "plan": made,
        "connect_rows": connect_rows,
    }


def save_backcheck_assignment(
    da,
    plan,
    assignment: dict,
    at: datetime | None = None,
    *,
    connect: dict | None = None,
    opportunity_id=None,
    access_ids: dict | None = None,
) -> dict:
    block = dict(recurring_block(plan))
    block["recurring"] = dict(block["recurring"])
    kept = backcheck_assignments(block)
    kept[str(int(assignment["draw"]))] = {
        "draw": int(assignment["draw"]),
        "assigned_at": stamp_iso(at),
        "backcheckers": list(assignment["backcheckers"]),
        "plan": assignment["plan"],
        **({"connect": connect} if connect else {}),
    }
    block["recurring"]["backcheck_assignments"] = kept
    if assignment.get("named"):
        block["recurring"]["backcheckers"] = list(assignment["backcheckers"])
    _keep_connect(block, opportunity_id, access_ids)
    _save_followup(da, plan, block)
    return kept[str(int(assignment["draw"]))]


def save_team_step(da, plan, step: dict, change: dict, *, at: datetime | None, access_ids: dict | None = None):
    """Keep one step taken about an enumerator (``team.py``) with what it changed.

    ``change`` may carry ``entries`` (batch number -> its new work plan), ``people`` (who takes over),
    ``rows`` + ``entry`` (every interview opened to be done again, and their plan)."""
    from connect_labs.microplans.followup import team

    block = dict(recurring_block(plan))
    block["recurring"] = recurring = dict(block["recurring"])
    before = {}

    def put(name, value):
        before[name] = recurring.get(name)
        recurring[name] = value

    if change.get("entries"):
        dealt, full = assignments(block), dict(recurring.get("full_plan") or {})
        planned = dict(full.get("batches") or {})
        for number, entry in change["entries"].items():
            # An unlocked batch's plan as confirmed stays, so progress is still read against it.
            (dealt if number in dealt else planned)[number] = entry
        put("assignments", dealt)
        if full:
            names = [n for n in full.get("enumerators") or [] if not team._same(n, step["enumerator"])]
            put(
                "full_plan",
                {**full, "batches": planned, "enumerators": list(dict.fromkeys([*names, *change["people"]]))},
            )
    if change.get("rows"):
        block["redo_key"] = change["rows"]
        put("redo_plan", change["entry"])
    recurring["team_log"] = [*team.team_log(block), {**step, "at": stamp_iso(at), "before": before}]
    _keep_connect(block, connect_config(block)["survey_opportunity_id"], access_ids)
    _save_followup(da, plan, block)


def assignment_csv(connect_rows: list[dict]) -> str:
    """The assignment as a CSV a person can follow in Connect: work area, username, day, order."""
    return _csv_text(["work_area", "username", "day", "order"], connect_rows)


def set_connect(da, plan, *, survey_opportunity_id=None, backcheck_opportunity_id=None):
    block = dict(generated_block(plan))
    connect = connect_config(block)
    if survey_opportunity_id is not None:
        connect["survey_opportunity_id"] = int(survey_opportunity_id) or None
    if backcheck_opportunity_id is not None:
        connect["backcheck_opportunity_id"] = int(backcheck_opportunity_id) or None
    block["connect"] = connect
    _save_followup(da, plan, block)
    return connect


#: The answers a back-check visit may carry, and their options.
BACKCHECK_OPTIONS = {
    "reached": (survey.YES, survey.NO),
    "interviewed": (survey.YES, survey.NO, survey.DONT_KNOW),
    "children_under5": survey._BY_ID["children_under5"]["options"],
    "child_under5": (survey.YES, survey.NO),
    "screened": (survey.YES, survey.NO, survey.DONT_KNOW),
    "received_rutf": (survey.YES, survey.NO, survey.DONT_KNOW),
}


def record_backcheck_visits(*, program_id: int, plan, firm: str, visits: list[dict], synthetic: bool) -> dict:
    """Record back-check visits (by BC id, checked against the drawn back checks only)."""
    from connect_labs.microplans.models import FollowupVisit

    block = recurring_block(plan)
    ids = {r["id"] for r in backcheck_rows(block)}
    recorded, refused = 0, []
    with transaction.atomic():
        for visit in visits:
            hid = str(visit.get("household_id") or "")
            answers = visit.get("answers") or {}
            bad = [q for q, v in answers.items() if v not in BACKCHECK_OPTIONS.get(q, ())]
            when = visit.get("visited_at")
            if isinstance(when, str):
                when = parse_datetime(when)
            if hid not in ids or bad or not isinstance(when, datetime) or "reached" not in answers:
                refused.append({"household_id": hid, "reason": "not a drawn back check, or answers not recognised"})
                continue
            FollowupVisit.objects.update_or_create(
                plan_id=int(plan.id),
                household_id=hid,
                defaults={
                    "program_id": int(program_id),
                    "firm": firm[:200],
                    "enumerator": str(visit.get("enumerator") or "")[:200],
                    "lat": visit.get("lat"),
                    "lon": visit.get("lon"),
                    "visited_at": when,
                    "answers": dict(answers),
                    "synthetic": bool(synthetic),
                },
            )
            recorded += 1
    return {"recorded": recorded, "refused": refused}


def backdate_synthetic_call(plan_id: int, fieldwork_start) -> dict:
    """Date a synthetic call made from this plan BEFORE its simulated fieldwork.

    Seeded responses are created after the visits are simulated, so they read as answered after the
    work was done. When every response on the call is synthetic, the call is published three weeks
    before fieldwork starts, responses arrive in the week after that, are scored, and the award
    lands three days before fieldwork. A call with any real response is never touched.
    Returns ``{solicitation_id, responses, changed}``."""
    import random
    from datetime import timedelta

    from connect_labs.solicitations.local_models import Solicitation, SolicitationResponse, SolicitationReview

    out = {"solicitation_id": None, "responses": 0, "changed": False}
    for call in Solicitation.objects.filter(source_plan_ids__contains=[int(plan_id)]).order_by("-pk"):
        responses = list(SolicitationResponse.objects.filter(solicitation=call).order_by("pk"))
        if not responses or not all(r.synthetic for r in responses):
            continue
        published = fieldwork_start - timedelta(days=21)
        rng = random.Random(int(call.pk))
        with transaction.atomic():
            Solicitation.objects.filter(pk=call.pk).update(
                published_on=published.date(),
                application_deadline=(fieldwork_start - timedelta(days=10)).date(),
                decision_on=(fieldwork_start - timedelta(days=3)).date(),
                expected_start_date=fieldwork_start.date(),
            )
            for response in responses:
                submitted = published + timedelta(days=2 + rng.randrange(8), minutes=rng.randrange(8 * 60, 18 * 60))
                fields = {"submission_date": submitted, "created_at": submitted}
                if response.awarded_at:
                    fields["awarded_at"] = fieldwork_start - timedelta(days=3)
                SolicitationResponse.objects.filter(pk=response.pk).update(**fields)
                SolicitationReview.all_versions.filter(response_id=response.pk).update(
                    review_date=fieldwork_start - timedelta(days=6, minutes=rng.randrange(600))
                )
        out.update({"solicitation_id": call.pk, "responses": len(responses), "changed": True})
        break
    return out
