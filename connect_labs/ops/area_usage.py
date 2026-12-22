"""Weekly usage of labs, per product area: counts only, for canopy and Labs Admin.

The areas are ``.canopy/product-areas.yaml`` (the repo root), the same file canopy reads, so
labs and canopy cannot disagree about what an area is. A web request is mapped to an area by
the longest ``routes`` prefix its path starts with; an MCP tool call by ``mcp_tools`` (an
exact name first, then a ``prefix*`` pattern).

Two sources, both already recorded:

* **The audit trail** (``labs_audit_event``), web events with a signed-in user: page views,
  data touches, submissions and server errors (``audit_trail/middleware.py``). MCP-sourced
  audit rows are left out here, because every tool call is counted once from ...
* **``MCPAuditLog``**, one row per tool call, with its success, error code and duration.

Plus **Umami** page views by route template, when labs can reach it.

Each count is also split between people and agents (``by_actor``), as far as labs can tell:

* ``person``: a web request from a browser, by an account that is not an agent's.
* ``agent``: every MCP tool call, one made for a person included; and a web request by an agent's
  own account (``LABS_AGENT_ACCOUNT_EMAILS``) or by software that names itself (a headless
  browser, a script).
* neither: a web request that says nothing of what made it. It is in the total only, so the
  parts may come to less than the total and never to more.

An agent driving an ordinary browser as a person cannot be told from that person. ``views`` is
never split: Umami keeps no account. ``error_classes`` and ``p95_ms`` have no split in canopy.

What may leave this module, and nothing else: per-area counts, a distinct count of people,
exception/class names and status codes as ``error_classes``, a p95 in milliseconds, and path
prefixes with every identifier-looking segment replaced by ``{id}``. Never a user id,
username, email, IP address, organisation or opportunity, query string or free text
(``tests/test_area_usage.py`` pins it).

What it does not count: health checks and static files, background work (Celery,
scripts), and anyone not signed in. ``sessions`` is never sent, because labs keeps no
session id it could count; a metric labs cannot measure is left out rather than sent as 0.
"""

from __future__ import annotations

import fnmatch
import functools
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import yaml
from canopy_sdk.products import manifest_version
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import Case, CharField, Count, IntegerField, Q, Value, When
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast
from django.utils import timezone

MANIFEST_PATH = Path(settings.BASE_DIR) / ".canopy" / "product-areas.yaml"

#: Paths that are never usage: health checks, static and media files, crawler files.
EXCLUDED_PREFIXES = ("/health/", "/static/", "/media/", "/robots.txt", "/.well-known/", "/favicon")

PERSON, AGENT, UNKNOWN = "person", "agent", ""

#: A user agent that says it is software: a crawler, a headless browser or a script's HTTP client.
#: (Cubot is a phone maker: its phones' browsers are people.)
AUTOMATED_USER_AGENT = (
    r"((?<!cu)bot|crawler|spider|slurp|headless|playwright|puppeteer|selenium|python|curl/|wget/|axios|node-fetch"
    r"|undici|go-http-client|okhttp|postman)"
)

#: How every browser a person uses starts its user agent.
BROWSER_USER_AGENT = r"^(Mozilla|Opera)/"

#: Audit actions that are someone DOING something (not looking): data changes, exports and
#: submissions the data choke points did not see. Not every ``export`` is one: see ``_did_something``.
ACTION_ACTIONS = ("create", "update", "delete", "export", "submit")

#: What each number counts, as canopy is told and Labs Admin shows. RAISE A METRIC'S ``version`` WHENEVER
#: THE CODE BELOW COUNTS IT DIFFERENTLY (and say so in ``means``): canopy then does not read the change as a
#: change in use. One line of at most 300 characters each.
DEFINITIONS = {
    "requests": {
        "version": 1,
        "means": (
            "Web requests by signed-in accounts that opened a page, read or changed data, submitted something, "
            "signed in or out, or failed (including those a page makes by itself), and agents' tool calls. "
            "Other web requests are not recorded."
        ),
    },
    "actions": {
        "version": 1,
        "means": (
            "Changes tried: each time data was created, updated, deleted or downloaded, each other form or API "
            "submission, and each call to a tool that changes something. One request can make several."
        ),
    },
    "people": {
        "version": 1,
        "means": (
            "Different accounts that made those requests and tool calls. Agents' own accounts count too; an agent "
            "working for a person counts under that person's account."
        ),
    },
    "errors": {
        "version": 1,
        "means": "Web requests in which something failed or was refused, and tool calls that returned an error.",
    },
    "p95_ms": {
        "version": 1,
        "means": (
            "Milliseconds within which 95% finished, of page loads, submissions, server errors and tool calls. "
            "Data requests a page makes are not timed."
        ),
    },
    "views": {
        "version": 1,
        "means": (
            "Page views counted in the browser by Umami, signed in or not. Agents' browsers are included unless "
            "Umami recognises them as robots."
        ),
    },
}

#: ``error_classes`` in words. Not in ``DEFINITIONS``: canopy takes no definition for it.
ERROR_CLASSES_MEANS = "Those errors by kind: an error's class name, or its HTTP status when it has none."

#: Audit actions that carry ``metadata.duration_ms`` (``audit_trail/middleware.py``).
TIMED_ACTIONS = ("page_view", "submit", "error")

#: What an exception/class name looks like. Anything else (a message, free text) is never
#: sent: the event is counted under its status code instead.
CLASS_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,79}$")

#: How long a completed week's answer is kept before it is worked out again.
CACHE_SECONDS = 3600

#: Raise when the document changes shape: a kept answer of the old shape is then never used.
DOCUMENT_VERSION = 2

#: Before Umami, or any other analytics, existed.
LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)

TOP_PREFIXES = 10
QUERY_TIMEOUT_MS = 60_000


@dataclass(frozen=True)
class Area:
    key: str
    name: str
    routes: tuple[str, ...]
    mcp_tools: tuple[str, ...]


@dataclass(frozen=True)
class Manifest:
    product: str
    areas: tuple[Area, ...]
    version: str = ""  # canopy's name for this exact text (``canopy_sdk.products.manifest_version``)

    def area_for_path(self, path: str) -> str | None:
        """The area whose route prefix is the longest one ``path`` starts with, else None."""
        best, best_len = None, -1
        for area in self.areas:
            for prefix in area.routes:
                if path.startswith(prefix) and len(prefix) > best_len:
                    best, best_len = area.key, len(prefix)
        return best

    def area_for_tool(self, tool: str) -> str | None:
        """The area naming ``tool`` exactly, else the first whose pattern matches it, else None."""
        for area in self.areas:
            if tool in area.mcp_tools:
                return area.key
        for area in self.areas:
            if any(fnmatch.fnmatchcase(tool, pattern) for pattern in area.mcp_tools):
                return area.key
        return None


def parse_manifest(text: str) -> Manifest:
    data = yaml.safe_load(text) or {}
    areas = tuple(
        Area(
            key=str(a["key"]),
            name=str(a["name"]),
            routes=tuple(a.get("routes") or ()),
            mcp_tools=tuple(a.get("mcp_tools") or ()),
        )
        for a in data.get("areas") or ()
    )
    return Manifest(product=str(data.get("product") or "connect-labs"), areas=areas, version=manifest_version(text))


@functools.lru_cache(maxsize=1)
def load_manifest() -> Manifest:
    return parse_manifest(MANIFEST_PATH.read_text())


# ---------------------------------------------------------------------------
# The week
# ---------------------------------------------------------------------------


def last_complete_week(now: datetime | None = None) -> date:
    today = (now or timezone.now()).astimezone(UTC).date()
    return today - timedelta(days=today.weekday() + 7)


def parse_week(value: str | None, now: datetime | None = None) -> date:
    """The Monday a ``week`` argument names (default: the last complete week, UTC).

    Raises ``ValueError`` with a reason a caller can show for anything else.
    """
    if not value:
        return last_complete_week(now)
    try:
        week = date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError("week must be a date, YYYY-MM-DD (the Monday the week starts on, UTC).") from None
    if week.weekday() != 0:
        raise ValueError(f"week must be a Monday; {week.isoformat()} is a {week.strftime('%A')}.")
    today = (now or timezone.now()).astimezone(UTC).date()
    if week > today:
        raise ValueError(f"week {week.isoformat()} has not started yet.")
    return week


#: What must have been recorded all week for a week to be whole: web requests, web submissions (recorded
#: later than the rest) and tool calls.
LOGS = ("web", "submissions", "tools")


def recorded_since() -> dict[str, date]:
    """The first day (UTC) each of ``LOGS`` holds anything a week counts; one that holds nothing is absent."""
    from connect_labs.audit_trail.models import Action, AuditEvent, Source
    from connect_labs.mcp.models import MCPAuditLog

    firsts = {
        "web": AuditEvent.objects.filter(source=Source.WEB, user__isnull=False)
        .order_by("occurred_at")
        .values_list("occurred_at", flat=True)
        .first(),
        "submissions": AuditEvent.objects.filter(action=Action.SUBMIT, source=Source.WEB, user__isnull=False)
        .order_by("occurred_at")
        .values_list("occurred_at", flat=True)
        .first(),
        "tools": MCPAuditLog.objects.filter(user__isnull=False)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first(),
    }
    return {source: first.astimezone(UTC).date() for source, first in firsts.items() if first is not None}


def recorded_from_the_start(week: date, since: dict[str, date]) -> bool:
    """Whether every log was already being kept when ``week`` began. One whose first record is inside the
    week, even on its Monday, may have started that day."""
    return all(name in since and since[name] < week for name in LOGS)


def weeks_with_data(since: dict[str, date]) -> list[date]:
    """Every complete week from the first one ``recorded_since`` reaches, newest first."""
    if not since:
        return []
    first, last = min(since.values()), last_complete_week()
    first -= timedelta(days=first.weekday())
    return [last - timedelta(weeks=i) for i in range((last - first).days // 7 + 1)]


def _bounds(week: date) -> tuple[datetime, datetime]:
    start = datetime.combine(week, time.min, tzinfo=UTC)
    return start, start + timedelta(days=7)


# ---------------------------------------------------------------------------
# Rolling up
# ---------------------------------------------------------------------------


def _p95(values: list[int]) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return int(ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)])


def _error_class(action: str, status_code: int | None, *names) -> str:
    for name in names:
        if isinstance(name, str) and CLASS_NAME.match(name):
            return name
    if action == "access_denied":
        return "AccessDenied"
    if status_code:
        return f"HTTP{int(status_code)}"
    return "Failure"


def _segment(segment: str) -> str:
    """A path segment as it may be shown: anything that could identify someone is ``{id}``."""
    if not segment or len(segment) > 40 or re.search(r"[0-9@.%~:+=]", segment):
        return "{id}"
    return segment


def path_prefix(path: str) -> str:
    """The prefix ``unmapped`` reports a path under: two segments under /labs/ and /api/, else one."""
    segments = [s for s in path.split("/") if s]
    if not segments:
        return "/"
    depth = 2 if segments[0] in ("labs", "api") else 1
    return "/" + "/".join(_segment(s) for s in segments[:depth]) + "/"


@dataclass
class _Part:
    """One side's part of an area's counts."""

    requests: int = 0
    actions: int = 0
    errors: int = 0
    people: set[int] = field(default_factory=set)

    def counts(self) -> dict:
        return {
            "requests": self.requests,
            "actions": self.actions,
            "people": len(self.people),
            "errors": self.errors,
        }


class _Tally:
    def __init__(self):
        self.parts = {PERSON: _Part(), AGENT: _Part(), UNKNOWN: _Part()}
        self.error_classes: dict[str, int] = {}
        self.durations: list[int] = []
        self.views = 0

    def add(self, actor: str, *, requests: int, actions: int, errors: int):
        part = self.parts[actor]
        part.requests += requests
        part.actions += actions
        part.errors += errors

    def metrics(self, umami: bool) -> dict:
        # The totals are the parts added up, so no part can exceed its total; an account on two sides is one.
        parts = self.parts.values()
        out = {name: sum(getattr(p, name) for p in parts) for name in ("requests", "actions")}
        out["people"] = len(set().union(*(p.people for p in parts)))
        out["errors"] = sum(p.errors for p in parts)
        out["error_classes"] = dict(sorted(self.error_classes.items(), key=lambda kv: (-kv[1], kv[0])))
        p95 = _p95(self.durations)
        if p95 is not None:
            out["p95_ms"] = p95
        if umami:
            out["views"] = self.views
        return out

    def by_actor(self) -> dict:
        return {actor: self.parts[actor].counts() for actor in (PERSON, AGENT)}


def _area_case(manifest: Manifest):
    # Longest prefix first: Postgres takes the first WHEN that matches.
    pairs = sorted(
        ((prefix, area.key) for area in manifest.areas for prefix in area.routes),
        key=lambda pair: -len(pair[0]),
    )
    return Case(
        *[When(path__startswith=prefix, then=Value(key)) for prefix, key in pairs],
        default=Value(""),
        output_field=CharField(),
    )


def agent_account_ids() -> list[int]:
    """The labs accounts agents sign in as (``LABS_AGENT_ACCOUNT_EMAILS``)."""
    emails = Q()
    for email in settings.LABS_AGENT_ACCOUNT_EMAILS:
        emails |= Q(email__iexact=email)
    return list(get_user_model().objects.filter(emails).values_list("pk", flat=True)) if emails else []


def _actor_case():
    """Who made a web request, where labs can tell; ``UNKNOWN`` where it cannot."""
    return Case(
        When(user_id__in=agent_account_ids(), then=Value(AGENT)),
        When(user_agent__iregex=AUTOMATED_USER_AGENT, then=Value(AGENT)),
        When(user_agent__regex=BROWSER_USER_AGENT, then=Value(PERSON)),
        default=Value(UNKNOWN),
        output_field=CharField(),
    )


def _did_something() -> Q:
    """An action. Labs fetching from Connect to fill a page is an ``export`` event too, told by the
    ``endpoint`` it names (``export_client.py``): that is looking, not doing."""
    return Q(action__in=ACTION_ACTIONS) & ~Q(action="export", metadata__has_key="endpoint")


def _web_events(start, end, manifest: Manifest):
    from connect_labs.audit_trail.models import AuditEvent, Source

    qs = AuditEvent.objects.filter(occurred_at__gte=start, occurred_at__lt=end, source=Source.WEB, user__isnull=False)
    for prefix in EXCLUDED_PREFIXES:
        qs = qs.exclude(path__startswith=prefix)
    # order_by(): the model's default ordering would otherwise join every DISTINCT and GROUP BY.
    return qs.annotate(area=_area_case(manifest), actor=_actor_case()).order_by()


def _roll_up_web(start, end, manifest, tallies, unmapped):
    from connect_labs.audit_trail.models import Outcome

    events = _web_events(start, end, manifest)
    failed = Q(outcome=Outcome.FAILURE) | Q(status_code__gte=500)

    for row in events.values("area", "actor").annotate(
        requests=Count("request_id", distinct=True),
        actions=Count("id", filter=_did_something()),
        errors=Count("request_id", distinct=True, filter=failed),
    ):
        if row["area"]:
            tallies[row["area"]].add(
                row["actor"], requests=row["requests"], actions=row["actions"], errors=row["errors"]
            )

    for row in events.exclude(area="").values("area", "actor", "user_id").distinct():
        tallies[row["area"]].parts[row["actor"]].people.add(row["user_id"])

    for row in (
        events.exclude(area="")
        .filter(failed)
        .annotate(
            error_name=KeyTextTransform("error", "metadata"), class_name=KeyTextTransform("error_class", "metadata")
        )
        .values("area", "action", "status_code", "error_name", "class_name")
        .annotate(n=Count("request_id", distinct=True))
    ):
        name = _error_class(row["action"], row["status_code"], row["class_name"], row["error_name"])
        classes = tallies[row["area"]].error_classes
        classes[name] = classes.get(name, 0) + row["n"]

    for area, duration in (
        events.exclude(area="")
        .filter(action__in=TIMED_ACTIONS, metadata__has_key="duration_ms")
        .annotate(duration=Cast(KeyTextTransform("duration_ms", "metadata"), IntegerField()))
        .values_list("area", "duration")
    ):
        if duration is not None:
            tallies[area].durations.append(duration)

    for row in events.filter(area="").values("path").annotate(n=Count("request_id", distinct=True)):
        prefix = path_prefix(row["path"])
        unmapped[prefix] = unmapped.get(prefix, 0) + row["n"]


def _roll_up_mcp(start, end, manifest, tallies, unmapped):
    from connect_labs.mcp.models import MCPAuditLog

    calls = MCPAuditLog.objects.filter(created_at__gte=start, created_at__lt=end, user__isnull=False).order_by()
    area_of: dict[str, str | None] = {}

    def area(tool):
        if tool not in area_of:
            area_of[tool] = manifest.area_for_tool(tool)
        return area_of[tool]

    for row in calls.values("tool_name").annotate(
        n=Count("id"),
        writes=Count("id", filter=Q(is_write=True)),
        failures=Count("id", filter=Q(success=False)),
    ):
        key = area(row["tool_name"])
        if key is None:
            prefix = f"mcp:{row['tool_name']}"
            unmapped[prefix] = unmapped.get(prefix, 0) + row["n"]
            continue
        tallies[key].add(AGENT, requests=row["n"], actions=row["writes"], errors=row["failures"])

    for row in calls.values("tool_name", "user_id").distinct():
        key = area(row["tool_name"])
        if key is not None:
            tallies[key].parts[AGENT].people.add(row["user_id"])

    for row in calls.filter(success=False).values("tool_name", "error_code").annotate(n=Count("id")):
        key = area(row["tool_name"])
        if key is not None:
            name = row["error_code"] if CLASS_NAME.match(row["error_code"] or "") else "MCPError"
            classes = tallies[key].error_classes
            classes[name] = classes.get(name, 0) + row["n"]

    for tool, duration in calls.filter(duration_ms__isnull=False).values_list("tool_name", "duration_ms"):
        key = area(tool)
        if key is not None:
            tallies[key].durations.append(duration)


def _roll_up_umami(start, end, manifest, tallies) -> bool | None:
    """Add Umami page views by route template. None if Umami could not be read, else whether it was
    already counting when the week began."""
    from connect_labs.utils import umami_api

    if not umami_api.is_configured():
        return None

    def paths(since, until, limit):
        return umami_api.metrics("path", int(since.timestamp() * 1000), int(until.timestamp() * 1000), limit=limit)

    try:
        rows = paths(start, end, 1000)
        before = paths(LONG_AGO, start, 1)
    except umami_api.UmamiAPIError:
        return None
    for row in rows or ():
        path = str(row.get("x") or "")
        if path.startswith(EXCLUDED_PREFIXES):
            continue
        key = manifest.area_for_path(path)
        if key is not None:
            tallies[key].views += int(row.get("y") or 0)
    return bool(before)


def _cache_key(week: date, manifest: Manifest) -> str:
    """One key per way of counting: the document's shape, what each number means and the list of areas."""
    way = json.dumps([DOCUMENT_VERSION, DEFINITIONS, manifest.version], sort_keys=True)
    return f"ops:area-usage:{hashlib.sha256(way.encode()).hexdigest()[:16]}:{week.isoformat()}"


def weekly_usage(week: date, *, now: datetime | None = None) -> dict:
    """The area-usage document for the week starting ``week`` (a Monday, UTC).

    ``complete`` is False for a week not over yet and for one a log did not cover from its start.

    A completed week is cached for an hour: the endpoint and the tool are called weekly, and
    the week's rows do not change once it is over. An answer without Umami's page views is not
    cached, so the next one asks Umami again.
    """
    now = now or timezone.now()
    start, end = _bounds(week)
    over = end <= now
    manifest = load_manifest()
    cache_key = _cache_key(week, manifest)
    if over:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    from .access import read_only

    tallies = {area.key: _Tally() for area in manifest.areas}
    unmapped: dict[str, int] = {}
    with read_only(timeout_ms=QUERY_TIMEOUT_MS):
        _roll_up_web(start, end, manifest, tallies, unmapped)
        _roll_up_mcp(start, end, manifest, tallies, unmapped)
        whole = recorded_from_the_start(week, recorded_since())
    umami = _roll_up_umami(start, end, manifest, tallies)
    has_views = umami is not None

    top = sorted(unmapped.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_PREFIXES]
    areas = [
        {
            "key": area.key,
            "metrics": tallies[area.key].metrics(has_views),
            "by_actor": tallies[area.key].by_actor(),
        }
        for area in manifest.areas
    ]
    result = {
        "product": manifest.product,
        "week_start": week.isoformat(),
        "generated_at": now.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "source": ["audit_trail", "mcp_audit_log"] + (["umami"] if has_views else []),
        "complete": over and whole and umami is not False,
        "definitions": {name: DEFINITIONS[name] for name in DEFINITIONS if any(name in a["metrics"] for a in areas)},
        "areas_version": manifest.version,
        "areas": areas,
        "unmapped": {
            "requests": sum(unmapped.values()),
            "top_prefixes": [{"prefix": prefix, "requests": n} for prefix, n in top],
        },
    }
    if over and has_views:
        cache.set(cache_key, result, CACHE_SECONDS)
    return result
