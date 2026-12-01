"""Audit reviews as an agent reads them (the ``workflow_run_reviews`` MCP tool).

A pure view over the world ``service.world`` answers the page: no database, no network.
Each review says who it is about (its ``subject``, with a key the other ``workflow_run_*``
tools take), what triggered it, where it stands, and what staff recorded on it.

Which opportunities a review is about (``opportunity_ids``) decides who may read it: the tool
keeps only reviews inside the run's opportunities and refuses one the visitor cannot access.
"""

from __future__ import annotations

from datetime import datetime, timezone

LEVELS = {"program": "program", "llo": "llo", "opportunity": "opportunity", "flw": "flw"}
#: Team event types an agent reads as the review's record (pins and owner changes are page furniture).
RECORD_TYPES = ("action", "comment")
#: ``status`` filter values beyond an exact status.
STATUS_GROUPS = {"open": ("open",), "closed": ("closed_improved", "closed_suspended", "closed_other")}


def iso(ms) -> str | None:
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def _int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def review_opportunity_ids(rv: dict, payload: dict) -> list[int]:
    """Every opportunity a review is about, before any scoping."""
    info = (payload.get("entityInfo") or {}).get(rv.get("ent")) or {}
    known = [o for o in ((payload.get("D") or {}).get("source") or {}).get("opportunities") or []]
    kind = rv.get("type")
    if kind == "opportunity":
        ids = [str(rv.get("ent") or "").split(":", 1)[-1]]
    elif kind == "flw":
        ids = list(info.get("opps") or [])
    elif kind == "llo":
        llo = info.get("name") or rv.get("llo") or str(rv.get("ent") or "").split(":", 1)[-1]
        ids = [o.get("id") for o in known if str(o.get("llo")) == str(llo)]
    else:  # program: every opportunity the report covers
        ids = [o.get("id") for o in known]
    return sorted({i for i in (_int(x) for x in ids) if i is not None})


def _subject(rv: dict, payload: dict, opp_ids: list[int]) -> dict:
    info = (payload.get("entityInfo") or {}).get(rv.get("ent")) or {}
    kind = rv.get("type")
    label = rv.get("name") or info.get("name") or rv.get("ent")
    out = {"level": LEVELS.get(kind, kind), "entity": rv.get("ent"), "label": label}
    if kind == "flw":
        username = info.get("username") or str(rv.get("ent") or "").split(":", 1)[-1]
        keys = [f"{o}::{username}" for o in opp_ids]
        out.update(
            {
                # The worker key workflow_run_cases / workflow_run_action take; one per opportunity.
                "key": keys[0] if keys else None,
                "worker_keys": keys,
                "username": username,
                "opportunity_ids": opp_ids,
                "llo": info.get("llo") or rv.get("llo"),
            }
        )
    elif kind == "opportunity":
        out.update({"key": opp_ids[0] if opp_ids else None, "opportunity_ids": opp_ids, "llo": rv.get("llo")})
    elif kind == "llo":
        out.update({"key": label, "opportunity_ids": opp_ids})
    else:
        out.update({"key": "program", "opportunity_ids": opp_ids})
    return out


def _metrics(rv: dict, payload: dict) -> list[dict]:
    """The metrics the review was opened for: band when it opened, band now, and the source run."""
    defs = (payload.get("D") or {}).get("metrics") or {}
    hist = (payload.get("history") or {}).get(rv.get("ent")) or {}
    runs = payload.get("runs") or []
    opened_ri = rv.get("openedRi")
    opened_changes = {}
    for ev in rv.get("events") or []:
        if ev.get("type") == "opened":
            opened_changes = {m.get("m"): m for m in (ev.get("payload") or {}).get("metrics") or []}
            break
    out = []
    for mid in rv.get("metrics") or []:
        series = hist.get(mid) or []
        at_open = next((h for h in series if h.get("ri") == opened_ri), None)
        latest = series[-1] if series else None
        latest_run = runs[latest["ri"]]["run_id"] if latest and 0 <= (latest.get("ri") or 0) < len(runs) else None
        ch = opened_changes.get(mid) or {}
        out.append(
            {
                "indicator": mid,
                "title": (defs.get(mid) or {}).get("title") or mid,
                "band": (at_open or {}).get("band") or ch.get("state"),
                "change": ch.get("change"),
                "value": (at_open or {}).get("value"),
                "n": (at_open or {}).get("n"),
                "source_run_id": rv.get("openedRunId"),
                "latest": (
                    {
                        "band": latest.get("band"),
                        "value": latest.get("value"),
                        "n": latest.get("n"),
                        "run_id": latest_run,
                    }
                    if latest
                    else None
                ),
            }
        )
    return out


def _record(rv: dict) -> list[dict]:
    out = []
    for ev in rv.get("events") or []:
        if ev.get("type") not in RECORD_TYPES:
            continue
        p = ev.get("payload") or {}
        entry = {
            "id": ev.get("id"),
            "type": ev.get("type"),
            "author": ev.get("actor") or p.get("by"),
            "at": iso(ev.get("t")),
            "text": p.get("text") if ev.get("type") == "comment" else p.get("note"),
        }
        if ev.get("type") == "action":
            entry["action"] = p.get("action")
            if p.get("fields"):
                entry["fields"] = p["fields"]
            if p.get("escalation"):
                entry["escalation"] = p["escalation"]
            if p.get("attachments"):
                entry["attachments"] = [a.get("name") for a in p["attachments"] if isinstance(a, dict)]
        out.append(entry)
    return out


def status_matches(status: str, wanted: str | None) -> bool:
    if not wanted:
        return True
    return status in STATUS_GROUPS.get(wanted, (wanted,))


def reviews_in_run(payload: dict, run_opportunity_ids) -> list[tuple[dict, list[int]]]:
    """(review, its opportunities inside the run) for every review about at least one of them."""
    inside = {int(o) for o in run_opportunity_ids}
    out = []
    for rv in payload.get("reviews") or []:
        opps = [o for o in review_opportunity_ids(rv, payload) if o in inside]
        if opps:
            out.append((rv, opps))
    return out


def for_agent(rv: dict, payload: dict, opp_ids: list[int]) -> dict:
    return {
        "id": rv.get("id"),
        "subject": _subject(rv, payload, opp_ids),
        "status": rv.get("status"),
        "opened_at": iso(rv.get("openedAt")),
        "opened_by": rv.get("openedBy"),
        "closed_at": iso(rv.get("closedAt")),
        "previous_review_id": rv.get("prevId"),
        "owner": (rv.get("owner") or {}).get("name") or None,
        "metrics": _metrics(rv, payload),
        "record": _record(rv),
    }
