"""labs reports its weekly area usage, and its area manifest, to canopy as itself.

labs is a site connected to canopy (``labs/canopy.py``), so each request is signed with the key
that site already has, through ``canopy_sdk.products``. canopy holds only the public half: there
is no shared key to hand over, and nobody outside labs needs a labs token to read these numbers.

* ``propose_areas``: the text of ``.canopy/product-areas.yaml``. canopy proposes what changed
  and its owners confirm it; sending the same text again does nothing.
* ``report_week``: one week of ``area_usage.weekly_usage``. Sending a week again replaces it.

The manifest goes first, because canopy keeps numbers only for areas it has heard of. Both
sends repeat safely, so nothing records what was sent: each weekly run sends the last
``WEEKS_PER_RUN`` complete weeks, and a week that failed goes again with the next run.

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
from datetime import date, timedelta

from canopy_sdk.products import ProductClient, ProductError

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


def contract_report(document: dict) -> dict:
    """What ``ProductClient.report_week`` takes for one ``weekly_usage`` document: counts, and nothing else."""
    return {
        "week_start": document["week_start"],
        "areas": {area["key"]: _contract_metrics(area["metrics"]) for area in document["areas"]},
        "unmapped_requests": document["unmapped"]["requests"],
        "source": list(document["source"]),
    }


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


def _send(what: str, call: Callable[[], object]) -> Sent:
    try:
        call()
    except ProductError as e:
        return _result(what, False, f"{e.status} {e.code}" if e.status else e.code)
    except Exception as e:  # noqa: BLE001 - one send that fails must not stop the others
        return _result(what, False, type(e).__name__)
    return _result(what, True, "ok")


def _result(what: str, ok: bool, detail: str) -> Sent:
    if ok:
        logger.info("[canopy-report] sent %s", what)
    else:
        logger.warning("[canopy-report] %s was not sent: %s", what, detail)
    return Sent(what, ok, detail)


def send_manifest(to: ProductClient) -> Sent:
    return _send("manifest", lambda: to.propose_areas(area_usage.MANIFEST_PATH.read_text()))


def send_week(to: ProductClient, week: date) -> Sent:
    return _send(
        f"area usage {week.isoformat()}",
        lambda: to.report_week(**contract_report(area_usage.weekly_usage(week))),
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
