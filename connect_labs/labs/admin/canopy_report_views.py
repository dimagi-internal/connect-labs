"""Labs Admin › Reports to canopy: which areas of labs are used, as weekly counts labs sends canopy.

Status, what canopy holds now, and "Send now". Nothing is counted for sending or sent here: the
counts are ``ops/area_usage.py``'s, and the one sender is ``ops/canopy_report.py``, run by the worker.
The page shows counts only, never a person, an id or a message.

What canopy holds, and each week's counts, are fetched after the page loads: canopy may be slow or
away, and a week can take seconds to count.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.utils import timezone
from django.views.generic import TemplateView
from django_celery_beat.models import PeriodicTask

from connect_labs.audit_trail import service
from connect_labs.audit_trail.models import Action
from connect_labs.labs.canopy import host_config
from connect_labs.labs.view_mixins import AdminRequiredMixin
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.ops import area_usage, canopy_report

logger = logging.getLogger(__name__)

#: What to do about a refusal, by canopy's code (``canopy_sdk.products``, and canopy's own).
WHAT_TO_DO = {
    "not_linked": (
        "Canopy knows labs, but labs is not linked to its product there. In canopy, an owner or admin of the "
        "product's workspace links the labs site on the product's card."
    ),
    "unknown_issuer": (
        "Canopy has no site with labs' name in that workspace, or it was revoked. Check labs under Host sites in "
        "canopy's settings, and the workspace on Labs Admin › Canopy agents."
    ),
    "ambiguous_issuer": (
        "More than one canopy workspace has a site with labs' name. Set the workspace on Labs Admin › Canopy agents."
    ),
    "bad_signature": (
        "The key labs signs with is not one canopy holds for labs. In canopy, under Host sites, update labs' public "
        "key; if labs' key was just replaced, that is why."
    ),
    "wrong_method": "What canopy received is not what labs signed. Check what sits between labs and canopy.",
    "wrong_query": "What canopy received is not what labs signed. Check what sits between labs and canopy.",
    "wrong_body": "What canopy received is not what labs signed. Check what sits between labs and canopy.",
    "ViewsUnavailable": (
        "Labs could not read page views from Umami, so it did not send that week: sending it would have removed the "
        "page views canopy holds for it. Try again; if it goes on, check that Umami is up."
    ),
    "wrong_audience": "Labs calls canopy at an address canopy does not use. Check CANOPY_BASE_URL.",
    "expired": "The request was too old when it arrived: labs' clock and canopy's disagree. Try again.",
    "replayed": "Canopy had already seen that request. Send again.",
    "rate_limited": "Too many requests in a minute. Wait a minute and try again.",
    "unreachable": "Canopy did not answer. Try again in a few minutes; if it goes on, check that canopy is up.",
    "refused": (
        "Canopy gave no code. With status 422 it did not accept the report itself, which needs a change to labs' code."
    ),
    "not_configured": "Labs' canopy settings are incomplete. See the status above.",
}


#: The page's own word for each number.
NAMES = {
    "requests": "Requests",
    "actions": "Actions",
    "people": "Accounts",
    "errors": "Errors",
    "p95_ms": "95th percentile",
    "views": "Page views",
    "error_classes": "Kinds of error",
}

#: The numbers told apart by who made them, in the order shown.
SPLIT = ("requests", "actions", "people", "errors")


def _sides(area: dict) -> list[dict]:
    """One area's split numbers, each as people's, agents' and the total."""
    people, agents = (area["by_actor"][actor] for actor in (area_usage.PERSON, area_usage.AGENT))
    return [{"people": people[name], "agents": agents[name], "all": area[name]} for name in SPLIT]


def explain(detail: str) -> str:
    """What to do about a ``Sent.detail``: canopy's status and code, or the class of an error inside labs."""
    code = detail.rsplit(" ", 1)[-1]
    if code in WHAT_TO_DO:
        return WHAT_TO_DO[code]
    if detail[:1].isdigit() or code.islower():
        return "Labs has no advice for this code. Look it up in canopy's guide to connecting a product."
    return "This went wrong inside labs, not at canopy. Try again; if it goes on, look in the worker's log."


def next_run(now: datetime | None = None) -> datetime | None:
    """When the weekly job runs next, or None while it is switched off (Django admin, Periodic tasks)."""
    entry = settings.CELERY_BEAT_SCHEDULE["canopy-area-usage"]
    saved = PeriodicTask.objects.filter(task=entry["task"]).order_by("-enabled").first()
    if saved is not None and not saved.enabled:
        return None
    now = now or timezone.now()
    due = now + (saved.schedule if saved is not None else entry["schedule"]).remaining_estimate(now)
    # The estimate is measured from a slightly later "now", so it falls just short of the minute.
    return (due + timedelta(seconds=30)).replace(second=0, microsecond=0)


def _summary(run: canopy_report.Run | None) -> dict:
    """``run`` for the template, each failure with what to do about it once."""
    advice = {}
    for sent in run.failures if run else ():
        advice.setdefault(sent.detail, explain(sent.detail))
    return {"run": run, "advice": advice}


class CanopyReportsView(AdminRequiredMixin, TemplateView):
    template_name = "labs/admin/canopy_reports.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        due = next_run()
        last_week = area_usage.last_complete_week(due) if due else None
        since = area_usage.recorded_since()
        config = host_config()
        context.update(
            _summary(canopy_report.last_run()),
            configured=canopy_report.client() is not None,
            site_name=config.app_name if config else "",
            next_run=due,
            next_weeks=canopy_report.WEEKS_PER_RUN,
            next_first=last_week - timedelta(weeks=canopy_report.WEEKS_PER_RUN - 1) if last_week else None,
            next_last=last_week,
            weeks=area_usage.weeks_with_data(since),
            since=since,
            sending=canopy_report.sending(),
            meanings=[(NAMES[name], said["means"]) for name, said in area_usage.DEFINITIONS.items()]
            + [(NAMES["error_classes"], area_usage.ERROR_CLASSES_MEANS)],
        )
        return context

    def post(self, request, *args, **kwargs):
        here = redirect("labs_admin:canopy_reports")
        if canopy_report.client() is None:
            messages.error(request, "Nothing was sent: labs is not set up as a canopy site here.")
            return here
        try:
            weeks = chosen_weeks(request.POST)
        except ValueError as e:
            messages.error(request, f"Nothing was sent. {e}")
            return here
        try:
            run_id = canopy_report.queue(weeks)
        except Exception as e:  # noqa: BLE001 - the broker is away: say so on the page, never a 500
            logger.warning("[canopy-report] could not be queued: %s", type(e).__name__)
            messages.error(request, "Nothing was sent: labs could not reach its background worker. Try again.")
            return here
        if run_id is None:
            messages.warning(request, "A send is already running, so this one was not started.")
            return here
        service.record(
            Action.CREATE,
            resource_type="canopy_report_run",
            resource_id=run_id,
            metadata={"weeks": [week.isoformat() for week in weeks]},
        )
        return here


def chosen_weeks(params) -> list[date]:
    """The weeks ``first`` to ``last`` name, newest first. ``ValueError`` says why, for one labs has no data for."""
    available = area_usage.weeks_with_data(area_usage.recorded_since())
    if not available:
        raise ValueError("Labs has no complete week of data yet.")
    first, last = (area_usage.parse_week(params.get(name)) for name in ("first", "last"))
    if first > last:
        raise ValueError("The first week is after the last one.")
    if first not in available or last not in available:
        raise ValueError(
            f"Choose complete weeks labs has data for: {available[-1].isoformat()} to {available[0].isoformat()}."
        )
    return [week for week in available if first <= week <= last]


class PreviewView(AdminRequiredMixin, TemplateView):
    """The counts one week would send, then a request for the next week's; after the last, the Send button.

    One week per request, so no request counts more than one, and Send appears only once every week
    was shown. A counted week is kept for an hour, so what is sent is what was shown.
    """

    template_name = "labs/admin/_canopy_reports_preview.html"

    def get(self, request, *args, **kwargs):
        try:
            weeks = chosen_weeks(request.GET)
        except ValueError as e:
            return self.render_to_response({"error": str(e)})
        at = request.GET.get("at", "0")
        if not at.isdecimal() or int(at) >= len(weeks):
            return HttpResponseBadRequest()
        at = int(at)
        week = weeks[at]
        try:
            report = canopy_report.week_report(week)
        except canopy_report.ViewsUnavailable:
            return self.render_to_response(
                {"error": f"The week of {week.isoformat()} was not counted. {WHAT_TO_DO['ViewsUnavailable']}"}
            )
        except MCPToolError as e:
            return self.render_to_response({"error": f"The week of {week.isoformat()} was not counted. {e.message}"})
        names = {area.key: area.name for area in area_usage.load_manifest().areas}
        areas = [{"name": names.get(key, key), "sides": _sides(area), **area} for key, area in report["areas"].items()]
        requests = {actor: sum(a["by_actor"][actor]["requests"] for a in areas) for actor in ("person", "agent")}
        total = sum(a["requests"] for a in areas)
        since = area_usage.recorded_since()
        web_since, submissions_since = since.get("web"), since.get("submissions")
        next_week = week + timedelta(days=7)
        return self.render_to_response(
            {
                "week": week,
                "areas": sorted(areas, key=lambda a: (-a["requests"], a["name"])),
                "used": sum(1 for a in areas if a["requests"]),
                "split_names": [NAMES[name] for name in SPLIT],
                "totals": {name: sum(a[name] for a in areas) for name in ("requests", "actions", "errors")},
                "by_people": requests["person"],
                "by_agents": requests["agent"],
                "by_unknown": total - requests["person"] - requests["agent"],
                "unmapped": report["unmapped_requests"],
                "complete": report["complete"],
                "no_web": web_since is None or web_since >= next_week,
                "part_web": web_since if web_since and week <= web_since < next_week else None,
                "no_submissions": submissions_since is None or submissions_since >= next_week,
                "part_submissions": (
                    submissions_since if submissions_since and week <= submissions_since < next_week else None
                ),
                "first": weeks[-1],
                "last": weeks[0],
                "count": len(weeks),
                "next_at": at + 1 if at + 1 < len(weeks) else None,
                "configured": canopy_report.client() is not None,
                "sending": canopy_report.sending(),
            }
        )


class HeldView(AdminRequiredMixin, TemplateView):
    """What canopy holds for labs now, or its refusal and what to do about it."""

    template_name = "labs/admin/_canopy_reports_held.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if canopy_report.client() is None:
            return context | {"unconfigured": True}
        held, detail = canopy_report.held()
        return context | {"held": held, "detail": detail, "advice": explain(detail) if detail else ""}


class LastRunView(AdminRequiredMixin, TemplateView):
    """The running send, polled by the page; once it is over the whole page is reloaded."""

    template_name = "labs/admin/_canopy_reports_run.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs) | _summary(canopy_report.last_run())

    def render_to_response(self, context, **kwargs):
        response = super().render_to_response(context, **kwargs)
        if context["run"] is None or context["run"].state != canopy_report.SENDING:
            response["HX-Refresh"] = "true"
        return response
