"""LLO call notes: the points staff mean to raise on a call with an LLO, and what was said.

Decided with the program team (2026-12-01):

- Internal to Dimagi. Nothing here is sent to the LLO.
- One note per call. Usually a call a week, but any number per LLO.
- A point comes from a review: a team comment or action on its timeline, or one metric's figures in
  one week. Or it is typed on the note itself. A copy of what it showed is kept with the point, so the
  note reads the same after the review moves on.
- Marking a call held records, on every review with a discussed point, a Share feedback · Call with
  LLO action (option ``call_llo``) with the call's date and what was said. The note keeps the ids.
- Points not covered move to another call only when staff ask.

Which LLO a review's points go to: an LLO's review, that LLO; an opportunity's or an FLW's review, the
LLO above it (``entityInfo``'s parent, as Escalate finds it). A program review's points may go to any
LLO's call.
"""

from __future__ import annotations

import datetime as dt
import json

from django.db import transaction
from django.db.models import Max
from django.utils import timezone as dj_timezone

from connect_labs.audit_reviews import call_import, service
from connect_labs.audit_reviews.models import AuditSource, CallNote, CallNoteItem, TeamEvent
from connect_labs.audit_reviews.service import Refused, to_ms

MAX_TITLE = 200
MAX_ATTENDEES = 2_000
MAX_NOTES = 20_000
MAX_POINT = 4_000
MAX_OUTCOME = 4_000
MAX_ITEMS = 100
#: Notes listed for the page: every planned one, and the most recent held ones.
MAX_LISTED = 200
SHAREABLE = {"comment", "action"}
ITEM_STATUSES = {s for s, _ in CallNoteItem.STATUSES}


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def item_info(i: CallNoteItem) -> dict:
    return {
        "id": i.pk,
        "item_id": i.item_id,
        "kind": i.kind,
        "review": i.review_number,
        "review_key": i.review_key,
        "entity": i.entity,
        "entity_name": i.entity_name,
        "entity_type": i.entity_type,
        "event_id": i.event_id,
        "metric": i.metric,
        "snapshot": i.snapshot or {},
        "point": i.point,
        "status": i.status,
        "outcome": i.outcome,
        "position": i.position,
        "carried_from": i.carried_from_id,
        "recorded_event_id": i.recorded_event_id,
        "by": i.added_by,
        "at": to_ms(i.added_at),
    }


def note_info(n: CallNote, items=None) -> dict:
    items = list(n.items.all()) if items is None else items
    return {
        "id": n.pk,
        "number": n.number,
        "llo": n.llo,
        "llo_name": n.llo_name,
        "call_date": n.call_date.isoformat() if n.call_date else None,
        "title": n.title,
        "attendees": n.attendees,
        "notes": n.notes,
        "notes_doc_url": n.notes_doc_url,
        "status": n.status,
        "held_at": to_ms(n.held_at),
        "held_by": n.held_by,
        "version": n.version,
        "by": n.created_by,
        "at": to_ms(n.created_at),
        "updated_by": n.updated_by,
        "updated_at": to_ms(n.updated_at),
        "items": [item_info(i) for i in items],
    }


def list_notes(source: AuditSource) -> list[dict]:
    """Every planned call, and the most recent held ones, newest call first."""
    planned = list(source.call_notes.filter(status=CallNote.STATUS_PLANNED).prefetch_related("items"))
    held = list(
        source.call_notes.filter(status=CallNote.STATUS_HELD)
        .order_by("-call_date", "-number")
        .prefetch_related("items")[: max(0, MAX_LISTED - len(planned))]
    )
    notes = planned + held
    notes.sort(key=lambda n: (n.call_date or dt.date.max, n.number), reverse=True)
    return [note_info(n) for n in notes]


def llos(current: dict) -> list[dict]:
    """The LLOs the latest answer knows, by name: the ones a call can be with."""
    info = current.get("entityInfo") or {}
    out = [
        {"key": k, "name": (v or {}).get("name") or k.split(":", 1)[-1]}
        for k, v in info.items()
        if (v or {}).get("type") == "llo"
    ]
    return sorted(out, key=lambda x: str(x["name"]).lower())


def llo_of(current: dict, review: dict) -> str | None:
    """The LLO a review's points go to (None for the program's own review: any LLO)."""
    if review.get("type") == "program":
        return None
    if review.get("type") == "llo":
        return review.get("ent")
    parent = ((current.get("entityInfo") or {}).get(review.get("ent")) or {}).get("parent")
    return parent if isinstance(parent, str) and parent.startswith("llo:") else None


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def _text(value, limit: int, what: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise Refused(f"{what} must be text.")
    value = value.strip()
    if len(value) > limit:
        raise Refused(f"{what} is too long.")
    return value


def _date(value) -> dt.date | None:
    if value in (None, ""):
        return None
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise Refused("Give the call's date as YYYY-MM-DD.")


def _note(source: AuditSource, note_id, *, lock: bool = False) -> CallNote:
    if isinstance(note_id, bool) or not isinstance(note_id, int):
        raise Refused("Choose a call.")
    qs = source.call_notes.select_for_update() if lock else source.call_notes
    note = qs.filter(pk=note_id).first()
    if note is None:
        raise Refused("No such call.")
    return note


def _check_version(note: CallNote, version) -> None:
    if version is not None and version != note.version:
        raise Refused("Someone else changed this call. Reload it and try again.")


def _touch(note: CallNote, by: str, now) -> None:
    note.version += 1
    note.updated_by = by
    note.updated_at = now
    note.save(update_fields=["version", "updated_by", "updated_at"])


def _planned(note: CallNote) -> None:
    if note.status != CallNote.STATUS_PLANNED:
        raise Refused("This call is marked held. Move points to another call instead.")


def save_note(source: AuditSource, data: dict, *, user, by: str) -> CallNote:
    """Make a call (no ``id``) or change one's date, title, attendees or notes.

    The LLO is set once, when the call is made. A held call's text can still be corrected."""
    service._require_imported(source)
    now = dj_timezone.now()
    # Only what the request names: a save that leaves a field out keeps it as it was.
    readers = {
        "call_date": lambda v: _date(v),
        "title": lambda v: _text(v, MAX_TITLE, "The title"),
        "attendees": lambda v: _text(v, MAX_ATTENDEES, "Attendees"),
        "notes": lambda v: _text(v, MAX_NOTES, "The notes"),
        "notes_doc_url": lambda v: call_import.clean_doc_url(v),
    }
    fields = {k: read(data.get(k)) for k, read in readers.items() if k in data}
    with transaction.atomic():
        if data.get("id") is None:
            llo = data.get("llo")
            known = {x["key"]: x["name"] for x in llos(service.world(source, auto_apply=False))}
            if not isinstance(llo, str) or llo not in known:
                raise Refused("Choose the LLO the call is with.")
            AuditSource.objects.select_for_update().filter(pk=source.pk).first()
            number = (source.call_notes.aggregate(m=Max("number"))["m"] or 0) + 1
            return CallNote.objects.create(
                source=source,
                number=number,
                llo=llo,
                llo_name=str(known[llo])[:200],
                created_by=by,
                user=user if getattr(user, "pk", None) else None,
                created_at=now,
                updated_by=by,
                updated_at=now,
                **fields,
            )
        note = _note(source, data.get("id"), lock=True)
        _check_version(note, data.get("version"))
        for k, v in fields.items():
            setattr(note, k, v)
        note.version += 1
        note.updated_by = by
        note.updated_at = now
        note.save()
        return note


def _snapshot_event(source: AuditSource, review: dict, event_id) -> tuple[str, dict]:
    if not isinstance(event_id, str) or not event_id:
        raise Refused("Choose the comment or action to add.")
    ev = TeamEvent.objects.filter(source=source, event_id=event_id).first()
    if ev is None or not (ev.review_number == review.get("id") or ev.review_key == review.get("key")):
        raise Refused("That comment or action is not on this review.")
    if ev.type not in SHAREABLE:
        raise Refused("Only a comment or an action can be added to a call.")
    p = ev.payload or {}
    snap = {
        "type": ev.type,
        "text": p.get("text") if ev.type == "comment" else p.get("note") or "",
        "by": ev.created_by,
        "at": to_ms(ev.created_at),
    }
    if ev.type == "action":
        snap.update({k: p.get(k) for k in ("action", "option", "other", "metrics", "fields", "chatbot") if p.get(k)})
    return event_id, snap


BAD_STATES = {"yellow", "red", "data_gap"}


def _run_index(current: dict, run_id) -> int:
    runs = current.get("runs") or []
    if run_id is None:
        return current.get("latestRi")
    ri = next((i for i, r in enumerate(runs) if r.get("run_id") == run_id), None)
    if ri is None:
        raise Refused("That week is not one of the report's runs.")
    return ri


def _snapshot_metric(current: dict, review: dict, metric, run_id) -> tuple[str, dict]:
    hist = (
        ((current.get("history") or {}).get(review.get("ent")) or {}).get(metric) if isinstance(metric, str) else None
    )
    if not hist:
        raise Refused("That metric has no figures for this review.")
    runs = current.get("runs") or []
    ri = _run_index(current, run_id)
    cell = next((h for h in hist if h.get("ri") == ri), None)
    if cell is None:
        raise Refused("That metric has no figures for that week.")
    m = ((current.get("D") or {}).get("metrics") or {}).get(metric) or {}
    run = runs[ri] if ri is not None and 0 <= ri < len(runs) else {}
    return metric, {
        "metric": metric,
        "label": m.get("title") or metric,
        "unit": m.get("unit"),
        "value": cell.get("value"),
        "n": cell.get("n"),
        "band": cell.get("band"),
        "state": cell.get("state"),
        "change": cell.get("change"),
        "run_id": run.get("run_id"),
        "week": run.get("period_end"),
    }


def _snapshot_review(current: dict, review: dict, run_id) -> dict:
    """The whole review in one point: every metric under review (and the details under them) in that
    week, how many runs each has stayed yellow, red or a data gap, and the review's latest action."""
    ri = _run_index(current, run_id)
    runs = current.get("runs") or []
    run = runs[ri] if ri is not None and 0 <= ri < len(runs) else {}
    history = (current.get("history") or {}).get(review.get("ent")) or {}
    defs = (current.get("D") or {}).get("metrics") or {}
    cfg = (current.get("CFG") or {}).get("metrics") or {}
    main = [m for m in review.get("metrics") or [] if isinstance(m, str)]
    details = [m for m, c in cfg.items() if (c or {}).get("parent") in main and m not in main and m in history]
    rows = []
    for mid in main + details:
        hist = history.get(mid) or []
        cell = next((h for h in hist if h.get("ri") == ri), None)
        if cell is None:
            continue
        stayed = 0
        for h in sorted((h for h in hist if (h.get("ri") or 0) <= ri), key=lambda h: h.get("ri") or 0, reverse=True):
            if h.get("state") != cell.get("state") or cell.get("state") not in BAD_STATES:
                break
            stayed += 1
        m = defs.get(mid) or {}
        rows.append(
            {
                "metric": mid,
                "label": m.get("title") or mid,
                "unit": m.get("unit"),
                "detail": mid not in main,
                "value": cell.get("value"),
                "n": cell.get("n"),
                "state": cell.get("state"),
                "change": cell.get("change"),
                "runs": stayed,
            }
        )
    if not rows:
        raise Refused("This review has no figures for that week.")
    actions = [e for e in review.get("events") or [] if e.get("team") and e.get("type") == "action"]
    last = actions[-1] if actions else None
    lp = (last or {}).get("payload") or {}
    return {
        "name": review.get("name"),
        "type": review.get("type"),
        "status": review.get("status"),
        "opened_at": review.get("openedAt"),
        "run_id": run.get("run_id"),
        "week": run.get("period_end"),
        "metrics": rows,
        "actions": len(actions),
        "last_action": (
            {"action": lp.get("action"), "option": lp.get("option"), "at": last.get("t"), "by": last.get("actor")}
            if last
            else None
        ),
    }


def add_item(source: AuditSource, note_id, data: dict, *, user, by: str) -> CallNoteItem:
    """Add a point to a planned call: from a review (``kind`` event, metric, or review: the whole review)
    or typed (``point``). Adding the same ``item_id`` twice keeps the first."""
    item_id = data.get("item_id")
    if not isinstance(item_id, str) or not item_id or len(item_id) > 60:
        raise Refused("A point needs an id.")
    kind = data.get("kind")
    if kind not in (
        CallNoteItem.KIND_EVENT,
        CallNoteItem.KIND_METRIC,
        CallNoteItem.KIND_POINT,
        CallNoteItem.KIND_REVIEW,
    ):
        raise Refused("Unknown kind of point.")
    point = _text(data.get("point"), MAX_POINT, "The point")
    current = service.world(source, auto_apply=False)
    review = None
    if kind != CallNoteItem.KIND_POINT or data.get("review") is not None:
        number = data.get("review")
        if isinstance(number, bool) or not isinstance(number, int):
            raise Refused("Choose the review the point comes from.")
        review = next((r for r in current.get("reviews") or [] if r.get("id") == number), None)
        if review is None:
            raise Refused("No such review.")
    if kind == CallNoteItem.KIND_POINT and not point:
        raise Refused("Write the point to raise.")
    event_id, metric, snapshot = "", "", {}
    if kind == CallNoteItem.KIND_EVENT:
        event_id, snapshot = _snapshot_event(source, review, data.get("event_id"))
    elif kind == CallNoteItem.KIND_METRIC:
        metric, snapshot = _snapshot_metric(current, review, data.get("metric"), data.get("run_id"))
    elif kind == CallNoteItem.KIND_REVIEW:
        snapshot = _snapshot_review(current, review, data.get("run_id"))
    with transaction.atomic():
        note = _note(source, note_id, lock=True)
        _planned(note)
        if review is not None:
            want = llo_of(current, review)
            if want is not None and want != note.llo:
                raise Refused(f"This review's points go to calls with {want.split(':', 1)[-1]}.")
        existing = note.items.filter(item_id=item_id).first()
        if existing is not None:
            return existing
        if note.items.count() >= MAX_ITEMS:
            raise Refused(f"A call can hold at most {MAX_ITEMS} points.")
        now = dj_timezone.now()
        item = CallNoteItem.objects.create(
            note=note,
            item_id=item_id,
            kind=kind,
            review_number=review.get("id") if review else None,
            review_key=str(review.get("key") or "")[:320] if review else "",
            entity=str(review.get("ent") or "")[:300] if review else "",
            entity_name=str(review.get("name") or review.get("ent") or "")[:300] if review else "",
            entity_type=str(review.get("type") or "")[:20] if review else "",
            event_id=event_id,
            metric=metric[:120],
            snapshot=snapshot,
            point=point,
            position=(note.items.aggregate(m=Max("position"))["m"] or 0) + 1,
            added_by=by,
            user=user if getattr(user, "pk", None) else None,
            added_at=now,
        )
        _touch(note, by, now)
        return item


def update_item(source: AuditSource, note_id, data: dict, *, by: str) -> CallNoteItem:
    """Change a point on a planned call: what to raise, whether it was discussed, what was said, its place."""
    with transaction.atomic():
        note = _note(source, note_id, lock=True)
        _planned(note)
        item = note.items.filter(pk=data.get("id")).first() if isinstance(data.get("id"), int) else None
        if item is None:
            raise Refused("No such point on this call.")
        changed = []
        if "point" in data:
            item.point = _text(data.get("point"), MAX_POINT, "The point")
            changed.append("point")
        if "outcome" in data:
            item.outcome = _text(data.get("outcome"), MAX_OUTCOME, "What was said")
            changed.append("outcome")
        if "status" in data:
            if data["status"] not in ITEM_STATUSES:
                raise Refused("Unknown status.")
            item.status = data["status"]
            changed.append("status")
        if "position" in data:
            pos = data["position"]
            if isinstance(pos, bool) or not isinstance(pos, int):
                raise Refused("Unknown position.")
            item.position = pos
            changed.append("position")
        if changed:
            item.save(update_fields=changed)
            _touch(note, by, dj_timezone.now())
        return item


def remove_item(source: AuditSource, note_id, item_pk, *, by: str) -> None:
    with transaction.atomic():
        note = _note(source, note_id, lock=True)
        _planned(note)
        deleted, _ = note.items.filter(pk=item_pk).delete() if isinstance(item_pk, int) else (0, None)
        if not deleted:
            raise Refused("No such point on this call.")
        _touch(note, by, dj_timezone.now())


def _call_note_text(items: list[CallNoteItem]) -> str:
    lines = []
    for i in items:
        s = i.snapshot or {}
        what = i.point or s.get("text") or s.get("label")
        if not what and i.kind == CallNoteItem.KIND_REVIEW:
            what = "All metrics under review: " + ", ".join(
                f"{r.get('label')} ({r.get('state')})" for r in s.get("metrics") or [] if not r.get("detail")
            )
        what = what or "Point"
        line = f"- {what.strip()}"
        if i.outcome:
            line += f": {i.outcome.strip()}"
        lines.append(line)
    return "\n".join(lines)[:10_000]


def mark_held(source: AuditSource, note_id, data: dict, *, user, by: str) -> dict:
    """The call took place: record a Share feedback · Call with LLO action on every review with a
    discussed point (one action per review, naming the call and what was said), then mark it held.

    Returns {"recorded": [review numbers]}."""
    service._require_imported(source)
    call_date = _date(data.get("call_date"))
    current = service.world(source, auto_apply=False)
    reviews = {r.get("id"): r for r in current.get("reviews") or []}
    now = dj_timezone.now()
    recorded: list[int] = []
    with transaction.atomic():
        note = _note(source, note_id, lock=True)
        _check_version(note, data.get("version"))
        _planned(note)
        call_date = call_date or note.call_date
        if call_date is None:
            raise Refused("Give the date the call took place.")
        by_review: dict[int, list[CallNoteItem]] = {}
        for item in note.items.filter(status=CallNoteItem.DISCUSSED, review_number__isnull=False):
            by_review.setdefault(item.review_number, []).append(item)
        for number, items in sorted(by_review.items()):
            review = reviews.get(number)
            if review is None:
                continue
            metrics = sorted(
                {i.metric for i in items if i.metric}
                | {
                    r.get("metric")
                    for i in items
                    if i.kind == CallNoteItem.KIND_REVIEW
                    for r in (i.snapshot or {}).get("metrics") or []
                    if r.get("metric") and not r.get("detail")
                }
            )
            payload = {
                "action": "share_feedback",
                "option": "call_llo",
                "metrics": metrics,
                "note": _call_note_text(items),
                "fields": {"call_done": True, "call_date": call_date.isoformat()},
                "call": {"id": note.pk, "number": note.number, "llo": note.llo, "llo_name": note.llo_name},
            }
            payload = service._clean_action(source, current, review, payload)
            if len(json.dumps(payload, default=str)) > 20_000:
                raise Refused("What was said is too long to record on a review.")
            event_id = f"call{note.pk}-r{number}"
            TeamEvent.objects.get_or_create(
                source=source,
                event_id=event_id,
                defaults={
                    "review_key": review.get("key") or "",
                    "review_number": number,
                    "type": "action",
                    "payload": payload,
                    "created_by": by,
                    "user": user if getattr(user, "pk", None) else None,
                    "created_at": now,
                },
            )
            CallNoteItem.objects.filter(pk__in=[i.pk for i in items]).update(recorded_event_id=event_id)
            recorded.append(number)
        note.status = CallNote.STATUS_HELD
        note.call_date = call_date
        note.held_at = now
        note.held_by = by
        note.version += 1
        note.updated_by = by
        note.updated_at = now
        note.save()
    if recorded:
        service.recompute(source)
    return {"recorded": recorded}


def carry_over(source: AuditSource, note_id, data: dict, *, user, by: str) -> CallNote:
    """Copy points that were not discussed to another planned call with the same LLO (``to``), or to a
    new one (``new_call_date``). The points stay on the first call as they were."""
    ids = data.get("items")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise Refused("Choose the points to move.")
    with transaction.atomic():
        note = _note(source, note_id)
        items = list(note.items.filter(pk__in=ids).exclude(status=CallNoteItem.DISCUSSED))
        if len(items) != len(set(ids)):
            raise Refused("Only points on this call that were not discussed can be moved.")
        if data.get("to") is not None:
            target = _note(source, data.get("to"), lock=True)
            if target.llo != note.llo:
                raise Refused("Points can only move to another call with the same LLO.")
            if target.pk == note.pk:
                raise Refused("Choose another call.")
            _planned(target)
        else:
            target = save_note(source, {"llo": note.llo, "call_date": data.get("new_call_date")}, user=user, by=by)
            target = _note(source, target.pk, lock=True)
        already = set(target.items.filter(carried_from__in=items).values_list("carried_from_id", flat=True))
        if target.items.count() + len([i for i in items if i.pk not in already]) > MAX_ITEMS:
            raise Refused(f"A call can hold at most {MAX_ITEMS} points.")
        now = dj_timezone.now()
        pos = target.items.aggregate(m=Max("position"))["m"] or 0
        for item in items:
            pos += 1
            CallNoteItem.objects.get_or_create(
                note=target,
                item_id=f"carry-{item.pk}",
                defaults={
                    "kind": item.kind,
                    "review_number": item.review_number,
                    "review_key": item.review_key,
                    "entity": item.entity,
                    "entity_name": item.entity_name,
                    "entity_type": item.entity_type,
                    "event_id": item.event_id,
                    "metric": item.metric,
                    "snapshot": item.snapshot,
                    "point": item.point,
                    "position": pos,
                    "carried_from": item,
                    "added_by": by,
                    "user": user if getattr(user, "pk", None) else None,
                    "added_at": now,
                },
            )
        _touch(target, by, now)
        return target
