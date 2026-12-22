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

What may leave this module, and nothing else: per-area counts, a distinct count of people,
exception/class names and status codes as ``error_classes``, a p95 in milliseconds, and path
prefixes with every identifier-looking segment replaced by ``{id}``. Never a user id,
username, email, IP address, organisation or opportunity, query string or free text
(``tests/test_area_usage.py`` pins it).

What it does not count: health checks, static files and bots, background work (Celery,
scripts), and anyone not signed in. ``sessions`` is never sent, because labs keeps no
session id it could count; a metric labs cannot measure is left out rather than sent as 0.
"""

from __future__ import annotations

import fnmatch
import functools
import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import yaml
from django.conf import settings
from django.core.cache import cache
from django.db.models import Case, CharField, Count, IntegerField, Q, Value, When
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast
from django.utils import timezone

MANIFEST_PATH = Path(settings.BASE_DIR) / ".canopy" / "product-areas.yaml"

#: Paths that are never usage: health checks, static and media files, crawler files.
EXCLUDED_PREFIXES = ("/health/", "/static/", "/media/", "/robots.txt", "/.well-known/", "/favicon")

#: A user agent that announces itself as a crawler or monitor.
BOT_USER_AGENT = r"(bot|crawler|spider|slurp)"

#: Audit actions that are a person DOING something (not looking): data changes, exports and
#: submissions the data choke points did not see.
ACTION_ACTIONS = ("create", "update", "delete", "export", "submit")

#: Audit actions that carry ``metadata.duration_ms`` (``audit_trail/middleware.py``).
TIMED_ACTIONS = ("page_view", "submit", "error")

#: What an exception/class name looks like. Anything else (a message, free text) is never
#: sent: the event is counted under its status code instead.
CLASS_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,79}$")

#: How long a completed week's answer is kept before it is worked out again.
CACHE_SECONDS = 3600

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
    return Manifest(product=str(data.get("product") or "connect-labs"), areas=areas)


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


def recorded_since() -> dict[str, date]:
    """The first day (UTC) ``web`` and ``tools`` hold anything a week counts; one that holds nothing is absent."""
    from connect_labs.audit_trail.models import AuditEvent, Source
    from connect_labs.mcp.models import MCPAuditLog

    firsts = {
        "web": AuditEvent.objects.filter(source=Source.WEB, user__isnull=False)
        .order_by("occurred_at")
        .values_list("occurred_at", flat=True)
        .first(),
        "tools": MCPAuditLog.objects.filter(user__isnull=False)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first(),
    }
    return {source: first.astimezone(UTC).date() for source, first in firsts.items() if first is not None}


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


class _Tally:
    def __init__(self):
        self.requests = 0
        self.actions = 0
        self.errors = 0
        self.people: set[int] = set()
        self.error_classes: dict[str, int] = {}
        self.durations: list[int] = []
        self.views: int | None = None

    def metrics(self, umami: bool) -> dict:
        out = {
            "requests": self.requests,
            "actions": self.actions,
            "people": len(self.people),
            "errors": self.errors,
            "error_classes": dict(sorted(self.error_classes.items(), key=lambda kv: (-kv[1], kv[0]))),
        }
        p95 = _p95(self.durations)
        if p95 is not None:
            out["p95_ms"] = p95
        if umami:
            out["views"] = self.views or 0
        return out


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


def _web_events(start, end, manifest: Manifest):
    from connect_labs.audit_trail.models import AuditEvent, Source

    qs = AuditEvent.objects.filter(
        occurred_at__gte=start, occurred_at__lt=end, source=Source.WEB, user__isnull=False
    ).exclude(user_agent__iregex=BOT_USER_AGENT)
    for prefix in EXCLUDED_PREFIXES:
        qs = qs.exclude(path__startswith=prefix)
    # order_by(): the model's default ordering would otherwise join every DISTINCT and GROUP BY.
    return qs.annotate(area=_area_case(manifest)).order_by()


def _roll_up_web(start, end, manifest, tallies, unmapped):
    from connect_labs.audit_trail.models import Outcome

    events = _web_events(start, end, manifest)
    failed = Q(outcome=Outcome.FAILURE) | Q(status_code__gte=500)

    for row in events.values("area").annotate(
        requests=Count("request_id", distinct=True),
        actions=Count("id", filter=Q(action__in=ACTION_ACTIONS)),
        errors=Count("request_id", distinct=True, filter=failed),
    ):
        if row["area"]:
            t = tallies[row["area"]]
            t.requests += row["requests"]
            t.actions += row["actions"]
            t.errors += row["errors"]

    for row in events.exclude(area="").values("area", "user_id").distinct():
        tallies[row["area"]].people.add(row["user_id"])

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
        t = tallies[key]
        t.requests += row["n"]
        t.actions += row["writes"]
        t.errors += row["failures"]

    for row in calls.values("tool_name", "user_id").distinct():
        key = area(row["tool_name"])
        if key is not None:
            tallies[key].people.add(row["user_id"])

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


def _roll_up_umami(start, end, manifest, tallies) -> bool:
    """Add Umami page views by route template. False if Umami could not be read."""
    from connect_labs.utils import umami_api

    if not umami_api.is_configured():
        return False
    try:
        rows = umami_api.metrics("path", int(start.timestamp() * 1000), int(end.timestamp() * 1000), limit=1000)
    except umami_api.UmamiAPIError:
        return False
    for row in rows or ():
        path = str(row.get("x") or "")
        if path.startswith(EXCLUDED_PREFIXES):
            continue
        key = manifest.area_for_path(path)
        if key is not None:
            t = tallies[key]
            t.views = (t.views or 0) + int(row.get("y") or 0)
    return True


def weekly_usage(week: date, *, now: datetime | None = None) -> dict:
    """The area-usage document for the week starting ``week`` (a Monday, UTC).

    A completed week is cached for an hour: the endpoint and the tool are called weekly, and
    the week's rows do not change once it is over.
    """
    now = now or timezone.now()
    start, end = _bounds(week)
    complete = end <= now
    cache_key = f"ops:area-usage:{week.isoformat()}"
    if complete:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    from .access import read_only

    manifest = load_manifest()
    tallies = {area.key: _Tally() for area in manifest.areas}
    unmapped: dict[str, int] = {}
    with read_only(timeout_ms=QUERY_TIMEOUT_MS):
        _roll_up_web(start, end, manifest, tallies, unmapped)
        _roll_up_mcp(start, end, manifest, tallies, unmapped)
    umami = _roll_up_umami(start, end, manifest, tallies)

    top = sorted(unmapped.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_PREFIXES]
    result = {
        "product": manifest.product,
        "week_start": week.isoformat(),
        "generated_at": now.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "source": ["audit_trail", "mcp_audit_log"] + (["umami"] if umami else []),
        "areas": [{"key": area.key, "metrics": tallies[area.key].metrics(umami)} for area in manifest.areas],
        "unmapped": {
            "requests": sum(unmapped.values()),
            "top_prefixes": [{"prefix": prefix, "requests": n} for prefix, n in top],
        },
    }
    if complete:
        cache.set(cache_key, result, CACHE_SECONDS)
    return result
