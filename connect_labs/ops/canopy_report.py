"""labs reports its weekly area usage, and its area manifest, to canopy as itself.

canopy serves each product an API of its own at ``CANOPY_PRODUCT_API_URL``, opened by a key
that belongs to that one product and reaches nothing else (``CANOPY_PRODUCT_KEY``). So labs
sends its own numbers, and nobody outside labs needs a labs token to read them.

* ``POST /manifest``: the text of ``.canopy/product-areas.yaml``. canopy proposes what changed
  and its owners confirm it; sending the same text again does nothing.
* ``POST /area-usage``: one week of ``area_usage.weekly_usage``. Sending a week again replaces it.

The manifest goes first, because canopy keeps numbers only for areas it has heard of. Both
sends repeat safely, so nothing records what was sent: each weekly run sends the last
``WEEKS_PER_RUN`` complete weeks, and a week that failed goes again with the next run.

canopy refuses a whole report for one field, prefix or class name it does not take, so
``contract_report`` builds the body field by field instead of forwarding the document. The
staff endpoint (``ops/views.py``) keeps showing labs' own spelling of both.

Never logged: the key, or an exception's text (an HTTP client may quote the header it
refused). A failure is a status code or an exception's class name.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta

import httpx
from django.conf import settings

from . import area_usage

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = 30.0

#: Complete weeks each scheduled run sends, newest first: how many runs in a row may fail
#: before a week has to be sent by hand (``manage.py send_area_usage``).
WEEKS_PER_RUN = 4

#: The counts canopy takes for an area, beside ``error_classes``.
METRICS = ("requests", "actions", "people", "sessions", "errors", "p95_ms", "views", "top_share_pct")

#: canopy keeps this many error classes per area and week, the biggest first.
MOST_ERROR_CLASSES = 20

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
_PREFIX_SEGMENT = re.compile(r"^(?:[A-Za-z0-9_.:*\-]{1,60}|\{id\})$")
_PREFIX_CHARS = 200


# ---------------------------------------------------------------------------
# The body canopy takes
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


def contract_prefix(prefix: str) -> str:
    """``prefix`` as a path canopy takes: ``mcp:some_tool`` is ``/mcp/some_tool``."""
    if prefix.startswith("mcp:"):
        prefix = "/mcp/" + prefix.removeprefix("mcp:").replace("/", "_")
    parts = [s if not s or _PREFIX_SEGMENT.match(s) else "{id}" for s in prefix.split("/")]
    return ("/" + "/".join(parts).lstrip("/"))[:_PREFIX_CHARS]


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


def contract_report(document: dict) -> dict:
    """The body of ``POST /area-usage`` for one ``weekly_usage`` document: the contract's fields, no others."""
    unmapped = document["unmapped"]
    prefixes = _summed((contract_prefix(row["prefix"]), row["requests"]) for row in unmapped["top_prefixes"])
    return {
        "product": document["product"],
        "week_start": document["week_start"],
        "generated_at": document["generated_at"],
        "source": list(document["source"]),
        "areas": [{"key": area["key"], "metrics": _contract_metrics(area["metrics"])} for area in document["areas"]],
        "unmapped": {
            "requests": unmapped["requests"],
            "top_prefixes": [{"prefix": prefix, "requests": n} for prefix, n in prefixes],
        },
    }


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Sent:
    """One send: ``what`` it was, whether canopy took it, and a status code or class name."""

    what: str
    ok: bool
    detail: str


def is_configured() -> bool:
    return bool(settings.CANOPY_PRODUCT_API_URL and settings.CANOPY_PRODUCT_KEY)


def _post(path: str, body: dict, what: str) -> Sent:
    try:
        status = httpx.post(
            f"{settings.CANOPY_PRODUCT_API_URL.rstrip('/')}{path}",
            json=body,
            headers={"Authorization": f"Bearer {settings.CANOPY_PRODUCT_KEY}"},
            timeout=REQUEST_TIMEOUT,
        ).status_code
    except Exception as e:  # noqa: BLE001 - reported by class name only; its text may quote the key
        return _result(what, False, type(e).__name__)
    return _result(what, status == 200, str(status))


def _result(what: str, ok: bool, detail: str) -> Sent:
    if ok:
        logger.info("[canopy-report] sent %s", what)
    else:
        logger.warning("[canopy-report] %s was not sent: %s", what, detail)
    return Sent(what, ok, detail)


def send_manifest() -> Sent:
    return _post("/manifest", {"manifest": area_usage.MANIFEST_PATH.read_text()}, "manifest")


def send_week(week: date) -> Sent:
    what = f"area usage {week.isoformat()}"
    try:
        body = contract_report(area_usage.weekly_usage(week))
    except Exception as e:  # noqa: BLE001 - one week that cannot be counted must not stop the others
        return _result(what, False, type(e).__name__)
    return _post("/area-usage", body, what)


def recent_weeks(count: int) -> list[date]:
    """The last ``count`` complete weeks' Mondays, newest first."""
    last = area_usage.last_complete_week()
    return [last - timedelta(weeks=i) for i in range(count)]


def send(weeks: list[date]) -> list[Sent] | None:
    """Send the manifest, then each of ``weeks``. None, and a log line, if labs has no key."""
    if not is_configured():
        logger.info("[canopy-report] skipped: CANOPY_PRODUCT_KEY is not set")
        return None
    return [send_manifest(), *(send_week(week) for week in weeks)]
