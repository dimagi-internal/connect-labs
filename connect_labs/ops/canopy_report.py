"""labs reports its weekly area usage, and its area manifest, to canopy as itself.

labs is a site connected to canopy (``labs/canopy.py``), so each request is signed with the key
that site already has, through ``canopy_sdk.products``. canopy holds only the public half: there
is no shared key to hand over, and nobody outside labs needs a labs token to read these numbers.

* ``propose_areas``: the text of ``.canopy/product-areas.yaml``. canopy applies what changed
  at once, except what a person changed there; sending the same text again does nothing.
* ``report_week``: one week of ``area_usage.weekly_usage``. Sending a week again replaces ALL of
  it, so every area goes each time, with its zeros, and a week whose page views cannot be read is
  not sent at all (``ViewsUnavailable``): it would take away the page views canopy holds.

The manifest goes first, because canopy keeps numbers only for areas it has heard of. Both
sends repeat safely, so nothing tracks what is still owed: each weekly run sends the last
``WEEKS_PER_RUN`` complete weeks, and a week that failed goes again with the next run.

``send`` is the one sender. The weekly job, Labs Admin > Reports to canopy (``queue``) and
``manage.py send_area_usage`` all call it, and it writes one audit event per item sent
(``RESOURCE``): that is where "when did labs last send" is read from (``last_run``).

canopy refuses a whole report for one field or class name it does not take, so
``contract_report`` picks the counts field by field instead of forwarding the document. The
staff endpoint (``ops/views.py``) keeps showing labs' own spelling.

Never logged: a request, or the text of an answer or an exception. A failure is canopy's status
and refusal code, or an exception's class name.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import uuid4

from canopy_sdk.products import ProductClient, ProductError
from django.core.cache import cache
from django.utils import timezone

from connect_labs.audit_trail import service
from connect_labs.audit_trail.models import Action, AuditEvent, Outcome, Source
from connect_labs.labs import canopy

from . import area_usage

logger = logging.getLogger(__name__)

#: labs' name among canopy's products.
PRODUCT = "connect-labs"

#: Complete weeks each scheduled run sends, newest first: how many runs in a row may fail
#: before a week has to be sent by hand (``manage.py send_area_usage``).
WEEKS_PER_RUN = 4

#: The counts canopy takes for an area, beside ``error_classes``.
METRICS = ("requests", "actions", "people", "sessions", "errors", "p95_ms", "views", "top_share_pct")

#: The counts canopy takes for each side of an area's ``by_actor``.
SPLIT_METRICS = ("requests", "actions", "people", "sessions", "errors", "views")

#: canopy keeps this many error classes per area and week, the biggest first.
MOST_ERROR_CLASSES = 20

#: ``resource_type`` of the audit event each send writes; its ``resource_id`` is ``MANIFEST`` or a week's Monday.
RESOURCE = "canopy_report"
MANIFEST = "manifest"

#: Complete weeks of canopy's own numbers ``held`` reads back.
HELD_WEEKS = 8

_ERROR_CLASS = re.compile(r"^(?:[a-z_][a-z0-9_]{0,40}\.){0,5}[A-Z][A-Za-z0-9]{1,63}$")
_FAILURE_ENDINGS = (
    "Error",
    "Exception",
    "Timeout",
    "Denied",
    "Refused",
    "NotFound",
    "Failure",
    "Failed",
    "Unavailable",
    "Invalid",
    "Exceeded",
    "Conflict",
    "Forbidden",
    "Unauthorized",
    "Interrupt",
)


# ---------------------------------------------------------------------------
# The counts canopy takes
# ---------------------------------------------------------------------------


def _is_error_class(name: str) -> bool:
    if not _ERROR_CLASS.match(name):
        return False
    last = name.rsplit(".", 1)[-1]
    return sum(c.isupper() for c in last) >= 2 or last.endswith(_FAILURE_ENDINGS)


def contract_error_class(name: str) -> str:
    """``name`` as a class name canopy takes: ``UPSTREAM_ERROR`` is ``UpstreamError``."""
    if _is_error_class(name):
        return name
    words = [w for w in re.split(r"[^A-Za-z0-9]+", name.rsplit(".", 1)[-1]) if w]
    camel = "".join(w.capitalize() if w.isupper() else w[0].upper() + w[1:] for w in words)
    for candidate in (camel, f"{camel}Error"):
        if _is_error_class(candidate):
            return candidate
    return "OtherError"


def _summed(pairs) -> list[tuple[str, int]]:
    """``(name, count)`` pairs with equal names added up, biggest first."""
    totals: dict[str, int] = {}
    for name, count in pairs:
        totals[name] = totals.get(name, 0) + count
    return sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))


def _contract_metrics(metrics: dict) -> dict:
    out = {name: metrics[name] for name in METRICS if metrics.get(name) is not None}
    classes = _summed((contract_error_class(name), n) for name, n in (metrics.get("error_classes") or {}).items())
    out["error_classes"] = dict(classes[:MOST_ERROR_CLASSES])
    return out


def _contract_area(area: dict) -> dict:
    metrics = _contract_metrics(area["metrics"])
    split = {
        actor: {name: n for name, n in area["by_actor"][actor].items() if name in SPLIT_METRICS and name in metrics}
        for actor in (area_usage.PERSON, area_usage.AGENT)
    }
    return {**metrics, "by_actor": split}


def contract_report(document: dict) -> dict:
    """What ``ProductClient.report_week`` takes for one ``weekly_usage`` document: counts, what they count and
    how they were counted, and nothing else."""
    return {
        "week_start": document["week_start"],
        "areas": {area["key"]: _contract_area(area) for area in document["areas"]},
        "unmapped_requests": document["unmapped"]["requests"],
        "source": list(document["source"]),
        "definitions": {
            name: {"version": said["version"], "means": said["means"]}
            for name, said in document["definitions"].items()
            if name in METRICS
        },
        "areas_version": document["areas_version"],
        "counted_at": datetime.fromisoformat(document["generated_at"]),
        "complete": document["complete"],
    }


class ViewsUnavailable(Exception):
    """Umami could not be read, so the week was counted without its page views and must not be sent."""


def week_report(week: date) -> dict:
    """The report ``week`` would send. ``ViewsUnavailable`` when it may not be sent."""
    document = area_usage.weekly_usage(week)
    if "umami" not in document["source"]:
        raise ViewsUnavailable
    return contract_report(document)


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Sent:
    """One send: ``what`` it was, whether canopy took it, and if not, a status and code or a class name."""

    what: str
    ok: bool
    detail: str


def client() -> ProductClient | None:
    """labs' signed line to canopy, or None where labs is not a connected site (local, tests)."""
    config = canopy.host_config()
    if config is None or not (config.canopy_base_url and config.app_name):
        return None
    return ProductClient.from_host(config, PRODUCT)


def _name(item: str) -> str:
    return item if item == MANIFEST else f"area usage {item}"


def _failure(e: Exception) -> str:
    """``e`` as canopy's status and code, or its class name: never its text."""
    if isinstance(e, ProductError):
        return f"{e.status} {e.code}" if e.status else e.code
    return type(e).__name__


def _send(item: str, call: Callable[[], object]) -> Sent:
    detail = "ok"
    try:
        call()
    except Exception as e:  # noqa: BLE001 - one send that fails must not stop the others
        detail = _failure(e)
    sent = Sent(_name(item), detail == "ok", detail)
    if sent.ok:
        logger.info("[canopy-report] sent %s", sent.what)
    else:
        logger.warning("[canopy-report] %s was not sent: %s", sent.what, detail)
    service.record(
        Action.SUBMIT,
        resource_type=RESOURCE,
        resource_id=item,
        outcome=Outcome.SUCCESS if sent.ok else Outcome.FAILURE,
        metadata={"result": detail},
    )
    return sent


def send_manifest(to: ProductClient) -> Sent:
    return _send(MANIFEST, lambda: to.propose_areas(area_usage.MANIFEST_PATH.read_text()))


def send_week(to: ProductClient, week: date) -> Sent:
    return _send(
        week.isoformat(),
        lambda: to.report_week(**week_report(week)),
    )


def recent_weeks(count: int) -> list[date]:
    """The last ``count`` complete weeks' Mondays, newest first."""
    last = area_usage.last_complete_week()
    return [last - timedelta(weeks=i) for i in range(count)]


def send(weeks: list[date]) -> list[Sent] | None:
    """Send the manifest, then each of ``weeks``. None, and a log line, where labs is not a canopy site."""
    to = client()
    if to is None:
        logger.info("[canopy-report] skipped: labs is not configured as a canopy site here")
        return None
    return [send_manifest(to), *(send_week(to, week) for week in weeks)]


# ---------------------------------------------------------------------------
# Sending from Labs Admin: queued, one at a time
# ---------------------------------------------------------------------------

_LOCK = "ops:canopy-report:sending"
_ASKED = "ops:canopy-report:asked"

#: How long the last send asked for at Labs Admin is remembered, so its page can show the result.
ASKED_SECONDS = 24 * 3600


def _lock_seconds(weeks: list[date]) -> int:
    """How long a worker that died may block the next send: a week is counted in a few short queries."""
    return 300 + 60 * len(weeks)


def queue(weeks: list[date]) -> str | None:
    """Have the worker ``send`` ``weeks`` now. The run's id, or None while another such send is running."""
    from .tasks import send_weeks_to_canopy

    run_id = str(uuid4())
    if not cache.add(_LOCK, run_id, _lock_seconds(weeks)):
        return None
    items = [week.isoformat() for week in weeks]
    cache.set(_ASKED, {"id": run_id, "at": timezone.now(), "weeks": items}, ASKED_SECONDS)
    try:
        send_weeks_to_canopy.apply_async([items], task_id=run_id)
    except Exception:
        cache.delete_many([_LOCK, _ASKED])
        raise
    return run_id


def finished(run_id: str) -> None:
    """The run is over: the next one may start."""
    if cache.get(_LOCK) == run_id:
        cache.delete(_LOCK)


# ---------------------------------------------------------------------------
# What was sent, and what canopy holds
# ---------------------------------------------------------------------------

SENDING, DONE, STOPPED = "sending", "done", "stopped"
WEEKLY, BY_HAND, COMMAND = "weekly", "by_hand", "command"


@dataclass(frozen=True)
class Item:
    """One thing a run sends: the manifest (``week`` None) or a week, and its result once there is one."""

    week: date | None
    sent: Sent | None


@dataclass(frozen=True)
class Run:
    at: datetime
    how: str
    state: str
    items: tuple[Item, ...]

    @property
    def taken(self) -> int:
        return sum(bool(i.sent and i.sent.ok) for i in self.items)

    @property
    def failures(self) -> list[Sent]:
        return [i.sent for i in self.items if i.sent and not i.sent.ok]


def _request_id(run_id: str) -> str:
    """The audit context id of a Celery task (``audit_trail/signals.py``)."""
    return f"celery:{run_id}"


def _sends():
    """Every send's audit event, as ``_send`` writes them: a handful a week."""
    return AuditEvent.objects.filter(action=Action.SUBMIT, resource_type=RESOURCE)


def _events(request_id: str) -> list[AuditEvent]:
    return list(_sends().filter(request_id=request_id).order_by("occurred_at", "id"))


def _newest_send() -> AuditEvent | None:
    """Found among all of them here, not with ``.first()``: for "the newest one" Postgres walks the whole
    trail back by date until it meets one, which is minutes while labs has never sent."""
    sends = _sends().order_by().values_list("occurred_at", "pk")
    newest = max(sends, default=None)
    return AuditEvent.objects.get(pk=newest[1]) if newest else None


def _item(name: str, event: AuditEvent | None) -> Item:
    week = None if name == MANIFEST else date.fromisoformat(name)
    if event is None:
        return Item(week, None)
    return Item(week, Sent(_name(name), event.outcome == Outcome.SUCCESS, event.metadata.get("result", "")))


def _how(event: AuditEvent) -> str:
    if event.source != Source.CELERY:
        return COMMAND
    return WEEKLY if event.path.endswith(".report_to_canopy") else BY_HAND


def last_run() -> Run | None:
    """The newest send, however it was started: a send asked for at Labs Admin while it runs, else what
    the audit trail holds. None if labs never sent."""
    # The lock is read first: a run writes its last result and then lets go of it.
    lock, asked = cache.get(_LOCK), cache.get(_ASKED)
    newest = _newest_send()
    if asked and (
        lock == asked["id"]
        or newest is None
        or newest.occurred_at < asked["at"]
        or newest.request_id == _request_id(asked["id"])
    ):
        got = {e.resource_id: e for e in _events(_request_id(asked["id"]))}
        items = tuple(_item(name, got.get(name)) for name in (MANIFEST, *asked["weeks"]))
        if all(i.sent for i in items):
            state = DONE
        else:
            state = SENDING if lock == asked["id"] else STOPPED
        return Run(asked["at"], BY_HAND, state, items)
    if newest is None:
        return None
    events = _events(newest.request_id)
    return Run(newest.occurred_at, _how(newest), DONE, tuple(_item(e.resource_id, e) for e in events))


def sending() -> bool:
    return cache.get(_LOCK) is not None


@dataclass(frozen=True)
class HeldWeek:
    week: date
    areas: int
    requests: int
    actions: int
    errors: int
    by_people: int | None  # of the requests; None where canopy holds no split
    by_agents: int | None
    partial: bool  # labs said part of the week was not recorded


@dataclass(frozen=True)
class Held:
    """What canopy holds for labs: its areas, those waiting for an owner, and recent complete weeks, newest first."""

    areas: int
    reporting: int
    waiting: tuple[str, ...]
    weeks: tuple[HeldWeek, ...]


def _part_of_requests(got: list[tuple[str, dict, dict]], actor: str) -> int | None:
    parts = [split[actor]["requests"] for _, _, split in got if "requests" in split.get(actor, {})]
    return sum(parts) if parts else None


def _held(canopy_client: ProductClient) -> Held:
    areas = [a for a in canopy_client.areas()["areas"] if a["status"] != "retired"]
    last = area_usage.last_complete_week()
    weeks: dict[date, list[tuple[str, dict, dict]]] = {}
    # One more than shown: canopy counts the week in progress too.
    usage = canopy_client.usage(weeks=HELD_WEEKS + 1)
    partial = {r["week_start"] for r in usage.get("reports") or () if r["state"] == "partial"}
    for area in usage["areas"]:
        for held in area["weeks"]:
            monday = date.fromisoformat(held["week_start"])
            if monday <= last:
                mine = weeks.setdefault(monday, [])
                if held["metrics"] and area["status"] != "unmapped":
                    mine.append((area["key"], held["metrics"], held.get("by_actor") or {}))
    return Held(
        areas=len(areas),
        reporting=len({key for got in weeks.values() for key, _, _ in got}),
        waiting=tuple(a["name"] for a in areas if a["status"] == "proposed" or a["pending"]),
        weeks=tuple(
            HeldWeek(
                week=monday,
                areas=len(got),
                **{name: sum(m.get(name, 0) for _, m, _ in got) for name in ("requests", "actions", "errors")},
                by_people=_part_of_requests(got, area_usage.PERSON),
                by_agents=_part_of_requests(got, area_usage.AGENT),
                partial=monday.isoformat() in partial,
            )
            for monday, got in sorted(weeks.items(), reverse=True)
        ),
    )


def held() -> tuple[Held | None, str]:
    """What canopy holds, or None and why not (as ``Sent.detail`` spells it). Not for where labs is no canopy site."""
    try:
        return _held(client()), ""
    except Exception as e:  # noqa: BLE001 - the page says why, whatever it was
        logger.warning("[canopy-report] could not read what canopy holds: %s", _failure(e))
        return None, _failure(e)
