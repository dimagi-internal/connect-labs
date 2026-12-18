"""Connect Web's pages: pick a pool worker, then do what the worker's Android app does.

Every page goes through `service`; every POST is CSRF-protected and redirects back with a message.
A PersonalID / Connect / HQ failure is shown in plain language (`errors.user_message`), never as
a stack trace, a response body or a token.
"""

from __future__ import annotations

import logging
import re
from datetime import date

from django.conf import settings
from django.contrib import messages
from django.http import Http404
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import TemplateView

from connect_labs.utils.dimagi_user import is_dimagi_staff

from . import aiki_strings, api, canopy_lease, formplayer, journey, messaging, pool, service, surfaces, worker_day
from .access import ConnectWebAccessMixin
from .errors import ConnectWebError, user_message
from .models import PoolWorker, WorkerSession

logger = logging.getLogger(__name__)

#: The delivery home's tab row (fragment_connect_delivery_home.xml; strings connect_dashboard,
#: connect_payment, connect_visits, connect_more). ``deliver`` and ``payments`` keep the keys the
#: player's back link and the action redirects use.
DELIVERY_TABS = (
    ("deliver", "Dashboard"),
    ("payments", "Payment"),
    ("visits", "Visits"),
    ("more", "More"),
)
#: Every ``?tab=`` the opportunity page answers. Before a claim the page is one Android screen at a
#: time: ``about`` the job intro (fragment_connect_job_intro), ``learn`` learning progress
#: (view_connect_learn_progress, or view_connect_learn_complete once learning is complete) and
#: ``claim`` the learn-complete view with its "Start Visits" claim.
TABS = (
    ("about", "About"),
    ("learn", "Learn"),
    ("claim", "Claim"),
    *DELIVERY_TABS,
)
#: The visit list's filters (fragment_connect_delivery_visits_detail; connect_results_summary_*).
VISIT_FILTERS = (("all", "All"), ("approved", "Approved"), ("rejected", "Rejected"), ("pending", "Pending"))


class _SessionMixin(ConnectWebAccessMixin):
    """Pages that act as the checked-out worker: no session sends you to the picker."""

    def dispatch(self, request, *args, **kwargs):
        self.worker_session = None
        # ``?surface=<id>`` picks the look for this browser's session (surfaces.py).
        surfaces.remember(request)
        # ``?lang=`` picks Aiki's interface language for the session (aiki_strings.py).
        aiki_strings.remember(request)
        if request.user.is_authenticated:
            self.worker_session = service.current_session(request.user)
            if self.worker_session is not None:
                # A page served from the cache makes no sign-in call; it is still use.
                try:
                    service.touch(self.worker_session)
                except ConnectWebError as exc:  # canopy gave the worker away while it sat idle
                    messages.error(request, user_message(exc))
                    return redirect("connect_web:workers")
        return super().dispatch(request, *args, **kwargs)

    def _require_session(self):
        if self.worker_session is None:
            messages.info(self.request, "Pick a worker to act as first.")
            return redirect("connect_web:workers")
        return None

    def shell_context(self) -> dict:
        return {"worker_session": self.worker_session, "surface": surfaces.surface_for(self.request)}

    #: The page's template within the surface (``connect_web/<surface>/<surface_template>``).
    surface_template = ""

    def get_template_names(self):
        if self.surface_template:
            return surfaces.templates(self.request, self.surface_template)
        return super().get_template_names()


def mapbox_token() -> str:
    """Labs' public Mapbox token (a ``pk.`` token every labs map page already ships), for map tiles."""
    token = getattr(settings, "MAPBOX_TOKEN", None) or ""
    return token if token.startswith("pk.") else ""


def _log_failure(action: str, exc: Exception) -> None:
    # The error's own text carries a status and a code only, never a body or a secret.
    logger.info("connect_web %s failed: %s", action, exc)


class HomeView(ConnectWebAccessMixin, View):
    def get(self, request):
        if service.current_session(request.user):
            return redirect("connect_web:opportunities")
        return redirect("connect_web:workers")


class WorkerPickerView(ConnectWebAccessMixin, TemplateView):
    template_name = "connect_web/workers.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        pool.sync_pool_from_env()  # once per process per secret value; no-op when unset
        mine = service.current_session(self.request.user)
        # One query for every open session and its user (not one per worker).
        held_by_worker = {
            s.pool_worker_id: s for s in WorkerSession.objects.filter(ended_at__isnull=True).select_related("user")
        }
        # canopy-web's view of the same workers (cached ~30 s): device sessions and reservations.
        canopy = canopy_lease.listing()
        rows = []
        for worker in PoolWorker.objects.filter(active=True):
            held = held_by_worker.get(worker.pk)
            rows.append(
                {
                    "worker": worker,
                    "held": held,
                    "canopy": _canopy_row(worker, canopy),
                    # An agent's handled checkout under your login is not yours to act through here.
                    "held_by_me": bool(held and held.user_id == self.request.user.pk and held.is_default),
                    "held_by": service.describe_holder(held) if held else "",
                    "can_take_over": bool(
                        held
                        and not (held.user_id == self.request.user.pk and held.is_default)
                        and service.can_take_over(held)
                    ),
                }
            )
        # A demo launcher's one-tap stop: ?worker=<name> shows only that worker, and
        # ?then=messages[&channel=<name>] sends them on to Messages (that channel) once picked.
        # `then` is a word, not an address: a labs page may not carry a redirect target.
        focus = (self.request.GET.get("worker") or "").strip()
        if focus:
            focused = [r for r in rows if r["worker"].display_name.lower() == focus.lower()]
            if focused:
                rows = focused
                ctx["focus"] = focused[0]["worker"].display_name
        ctx.update(
            {
                "rows": rows,
                "worker_session": mine,
                "next": _safe_next(self.request) or _demo_then(self.request),
                "demo": self.request.GET.get("from") == "demo",
            }
        )
        if is_dimagi_staff(self.request.user) and not ctx["demo"] and not ctx.get("focus"):
            # The scheduled journey check (journey.py): the last run, for staff.
            ctx["journey_check"] = journey.latest()
        return ctx

    def post(self, request):
        try:
            worker_pk = int(request.POST.get("pool_worker") or "")
        except ValueError:
            raise Http404("No such pool worker") from None
        worker = get_object_or_404(PoolWorker, pk=worker_pk, active=True)
        try:
            service.check_out(
                request.user,
                worker,
                take_over=request.POST.get("take_over") == "1",
                reservation=(request.POST.get("reservation") or "").strip() or None,
            )
        except ConnectWebError as exc:
            messages.error(request, user_message(exc))
            return redirect("connect_web:workers")
        messages.success(request, f"You're now acting as {worker.display_name}.")
        return redirect(_safe_next(request) or "connect_web:opportunities")


def _canopy_row(worker, listing) -> dict | None:
    """canopy's word on a worker for the picker, with the reservation's end as a datetime."""
    view = canopy_lease.worker_view(worker, listing)
    if view and view["reservation"]:
        view["reservation"]["until"] = parse_datetime(view["reservation"]["expires_at"] or "")
    return view


def _demo_then(request) -> str:
    """Where a demo stop goes after the picker: ``then=messages`` is the Inbox, or one channel of it
    with ``channel=<name>``. Only these; anything else stays on the picker's own default."""
    if (request.GET.get("then") or "").strip() != "messages":
        return ""
    channel = (request.GET.get("channel") or "").strip()[:200]
    if channel:
        return reverse("connect_web:inbox_channel", args=[channel])
    return reverse("connect_web:inbox")


def _safe_next(request) -> str:
    """Where the picker sends the person once a worker is checked out: a Connect Web page they came
    from (``next``), never another site or another part of labs."""
    target = (request.POST.get("next") or request.GET.get("next") or "").strip()
    home = reverse("connect_web:home")
    if (
        target.startswith(home)
        and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=False)
        and not target.startswith(reverse("connect_web:workers"))
    ):
        return target
    return ""


class ReleaseView(ConnectWebAccessMixin, View):
    def post(self, request):
        session = service.current_session(request.user)
        if session:
            service.release(session)
            messages.success(request, f"Released {session.pool_worker.display_name}.")
        return redirect("connect_web:workers")


class OpportunityListView(_SessionMixin, TemplateView):
    surface_template = "opportunities.html"

    def get(self, request, *args, **kwargs):
        if response := self._require_session():
            return response
        # A surface with routes of its own (Sprouts) starts the worker's home at its entry page.
        if entry := surfaces.entry_url_name(request):
            return redirect(entry)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(self.shell_context())
        try:
            items = service.list_opportunities(self.worker_session)
        except ConnectWebError as exc:
            _log_failure("opportunity list", exc)
            items = []
            ctx["error"] = user_message(exc)
        items = [_list_card(item) for item in items]
        ctx["opportunities"] = [item for item in items if not item["finished"]]
        ctx["finished"] = [item for item in items if item["finished"]]
        # The Android home's sections (ConnectOpportunityListAdapter.buildDisplayList): In Progress
        # (learning or claimed), New Opportunities (nothing learned yet), Completed / Expired.
        ctx["sections"] = [
            (title, rows)
            for title, rows in (
                ("In Progress", [i for i in ctx["opportunities"] if not i["is_new"]]),
                ("New Opportunities", [i for i in ctx["opportunities"] if i["is_new"]]),
                ("Completed / Expired Opportunities", ctx["finished"]),
            )
            if rows
        ]
        # Custom pages built on Connect Web (headless.py) for one of this worker's opportunities.
        ctx["custom_pages"] = (
            [{"label": "Open Sprouts screens", "url": reverse("connect_web:sprouts")}]
            if any(_sprouts_first(item)[0] == 0 and item["opp"].get("claim") for item in ctx["opportunities"])
            else []
        )
        if ctx["surface"] == "aiki":
            ctx.update(_aiki_home(self.request, self.worker_session, ctx["opportunities"]))
        return ctx


def _list_card(item: dict) -> dict:
    """One row of the Android home list (ConnectOpportunityListAdapter.NonCorruptJobViewHolder):
    the date label, whether the date is within five days (ConnectJobUtils.isExpiryDateUnderFiveDays)
    and, for a finished one, whether its deliveries were all done (Completed) or not (Expired)."""
    opp = item["opp"]
    end = (opp.get("claim") or {}).get("end_date") or opp.get("end_date")
    try:
        days = (date.fromisoformat(str(end or "")[:10]) - timezone.localdate()).days
    except ValueError:
        days = None
    completed = bool(item["finished"] and opp.get("claim") and item["progress_total"] and item["progress_pct"] >= 100)
    if not item["finished"]:
        label = "Expires on"
    else:
        label = "Completed on" if completed else "Expired on"
    return {
        **item,
        "date": end,
        "date_label": label,
        "expiring_soon": days is not None and 0 <= days <= 5,
        "completed_delivery": completed,
        # CircleProgressBar: a 48dp ring, radius 24 - 4 (stroke) = 20.
        "ring_dash": round(2 * 3.14159265 * 20 * item["progress_pct"] / 100, 2),
    }


class OpportunityDetailView(_SessionMixin, TemplateView):
    surface_template = "opportunity.html"

    def get(self, request, *args, **kwargs):
        if response := self._require_session():
            return response
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(self.shell_context())
        opportunity_id = kwargs["opportunity_id"]
        try:
            detail = service.opportunity_detail(self.worker_session, opportunity_id)
        except ConnectWebError as exc:
            _log_failure("opportunity detail", exc)
            ctx.update({"error": user_message(exc), "detail": None, "opportunity_id": opportunity_id, "tabs": TABS})
            return ctx
        service.schedule_player_warm(self.worker_session, detail["opp"])
        tab = _resolve_tab(detail, self.request.GET.get("tab"))
        ctx.update(
            {
                "detail": detail,
                "opp": detail["opp"],
                "tab": tab,
                "tabs": TABS,
                "delivery_tabs": DELIVERY_TABS,
                "opportunity_id": opportunity_id,
            }
        )
        ctx.update(android_screen(detail, tab, self.request.GET))
        # Back from the form player: Connect hears about the form from HQ asynchronously, so the
        # page says so and polls progress (static/connect_web/progress.ts) until it moves.
        submitted = self.request.GET.get("submitted")
        if submitted in service.APP_KINDS:
            ctx["submitted"] = submitted
            # The poll reads only the kind submitted (one Connect call per check).
            progress = reverse("connect_web:api_progress", args=[detail["opp"]["opportunity_id"]])
            ctx["progress_url"] = f"{progress}?kind={submitted}"
            ctx["progress_baseline"] = api.progress_of(detail)
        if tab == "deliver" and detail["claimed"]:
            # "My work areas" (static/connect_web/maps.tsx): the page's bundle asks labs for the
            # worker's work-area cases and shows the map only if there are any.
            uuid = detail["opp"]["opportunity_id"]
            # No URLs: the bundle builds them from the opportunity id and fixed routes
            # (static/connect_web/api.ts workAreasApiUrl / openCaseUrl; test_maps.py pins them).
            ctx["work_areas_config"] = {"opportunityId": str(uuid), "mapboxToken": mapbox_token()}
        if ctx["surface"] == "aiki":
            ctx.update(_aiki_opportunity_page(self.request, detail, ctx["screen"]))
        return ctx


# ---------------------------------------------------------------------------
# The Aiki surface's extra read-only context (worker_day.py; templates/connect_web/aiki/)
# ---------------------------------------------------------------------------

#: The Aiki Today screen's views (``?view=``) and the session key of the opportunity it is about.
AIKI_VIEWS = ("today", "visits", "earnings")
AIKI_FOCUS_KEY = worker_day.AIKI_FOCUS_KEY
#: At most this many claimed opportunities are read in full for the Today screen's chooser.
AIKI_MAX_CLAIMED = 4
#: Which bottom-nav place an opportunity screen belongs to.
AIKI_NAV = {"dashboard": "today", "visits": "visits", "visit_list": "visits", "payment": "earnings"}


def _aiki_offer(item: dict) -> dict:
    """A job offer or learning card: the list item plus its pay and visit numbers."""
    opp = item["opp"]
    facts = _job_facts({"opp": opp})
    return {**item, "facts": facts, "max_earnings_text": worker_day.money(facts["max_earnings"], opp.get("currency"))}


def _aiki_claimed(detail: dict, lang: str = aiki_strings.DEFAULT) -> dict:
    """Everything the Aiki screens show for one claimed opportunity (its words in `lang`)."""
    opp = detail["opp"]
    day = _delivery_screen(detail, "deliver", {})
    units = opp.get("payment_units") or []
    families = worker_day.families(detail["deliveries"], units, opp.get("currency") or "", lang=lang)
    return {
        "focus": detail,
        "day": day,
        # The Today ring: today's visits against the daily limit (or, without one, the total).
        "today_ring": worker_day.ring_dash(day["done_today"], day["daily_limit"] or day["visits_total"], 52),
        "total_ring_pct": day["visits_pct"],
        "families": families,
        "next_families": [f for f in families if not f["visited_today"]][:3] or families[:3],
        "needs_fix": [v for f in families for v in f["visits"] if v["tone"] == "bad"],
        "visit_counts": worker_day.visit_counts(detail["deliveries"]),
        "earnings": worker_day.earnings(detail, lang=lang),
        "pay_rules": worker_day.pay_rules(opp, lang=lang),
        "max_earnings_text": worker_day.money(_job_facts(detail)["max_earnings"], opp.get("currency")),
        "work_areas_config": {"opportunityId": str(opp["opportunity_id"]), "mapboxToken": mapbox_token()},
    }


def _aiki_home(request, session, opportunities: list[dict]) -> dict:
    """Today / Visits / Earnings (``?view=``): the claimed opportunity in focus, read in full, and
    the worker's job offers and learning as their own cards."""
    view = request.GET.get("view")
    view = view if view in AIKI_VIEWS else "today"
    lang = aiki_strings.language_for(request)
    details = []
    for item in [i for i in opportunities if i["opp"].get("claim")][:AIKI_MAX_CLAIMED]:
        try:
            details.append(service.opportunity_detail(session, item["opp"]["opportunity_id"]))
        except ConnectWebError as exc:
            _log_failure("aiki opportunity", exc)
    asked = request.GET.get("opp")
    focus = worker_day.pick_focus(details, asked or request.session.get(AIKI_FOCUS_KEY))
    if asked and focus is not None:
        request.session[AIKI_FOCUS_KEY] = str(focus["opp"]["opportunity_id"])
    ctx = {
        "view": view,
        "nav_current": view,
        "today": timezone.localdate(),
        "claimed": [
            {"detail": d, "last_when": worker_day.relative_day(worker_day.last_active(d), lang=lang)} for d in details
        ],
        "offers": [_aiki_offer(i) for i in opportunities if i["is_new"]],
        "learning": [_aiki_offer(i) for i in opportunities if not i["is_new"] and not i["opp"].get("claim")],
    }
    if focus is not None:
        ctx.update(_aiki_claimed(focus, lang))
    elif ctx["learning"] or ctx["offers"]:
        # No job yet: the day's work is the learning under way, else the newest offer, in focus.
        first = ctx["learning"] or ctx["offers"]
        ctx["next_step"] = first.pop(0)
    return ctx


def _aiki_opportunity_page(request, detail: dict, screen: str) -> dict:
    """The opportunity page under Aiki: a claimed one reads like Today for that opportunity (and
    becomes the one Today shows); before a claim, the offer's pay in the worker's words."""
    modules = detail["learn"]["modules"]
    ctx = {
        "nav_current": AIKI_NAV.get(screen, ""),
        "max_earnings_text": "",
        # The learning journey's "up next": the first lesson not done (1-based; 0 once all are done).
        "learn_next_index": next((i + 1 for i, m in enumerate(modules) if not m["done"]), 0),
    }
    lang = aiki_strings.language_for(request)
    if detail["claimed"]:
        request.session[AIKI_FOCUS_KEY] = str(detail["opp"]["opportunity_id"])
        ctx.update(_aiki_claimed(detail, lang))
    else:
        ctx["max_earnings_text"] = worker_day.money(_job_facts(detail)["max_earnings"], detail["opp"].get("currency"))
        ctx["pay_rules"] = worker_day.pay_rules(detail["opp"], lang=lang)
    return ctx


# ---------------------------------------------------------------------------
# The opportunity page as the Android app draws it (templates/connect_web/connect-default/opportunity.html)
# ---------------------------------------------------------------------------


def _learning_started(detail: dict) -> bool:
    learn = detail["learn"]
    return bool(learn["modules_done"] or learn["assessments"])


def _resolve_tab(detail: dict, requested: str | None) -> str:
    """The ``?tab=`` to show: the requested one when this stage has it, else the stage's own screen
    (claimed: the delivery Dashboard; learning: Learn; untouched invite: the job intro)."""
    if detail["claimed"]:
        default = "deliver"
    elif _learning_started(detail):
        default = "learn"
    else:
        default = "about"
    tab = requested or default
    if tab not in dict(TABS) or (tab in dict(DELIVERY_TABS) and not detail["claimed"]):
        tab = default
    return tab


def _int(value, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _days_remaining(end_date) -> int:
    """ConnectJobRecord.getDaysRemaining: whole days to the end date, counting the last day; 0 once over."""
    text = str(end_date or "")[:10]
    try:
        end = date.fromisoformat(text)
    except ValueError:
        return 0
    days = (end - timezone.localdate()).days
    return days + 1 if days >= 0 else 0


def _unit_key(unit: dict, index: int) -> str:
    return str(unit.get("payment_unit_id") or unit.get("id") or unit.get("name") or index)


def _delivery_unit_key(delivery: dict, units: list[dict]) -> str | None:
    """Which payment unit a visit counts towards (Android matches ``deliver_unit_slug_id`` to the
    unit's ``payment_unit_id``); the fakes and older payloads carry ``deliver_unit_slug`` / a name."""
    for index, unit in enumerate(units):
        if delivery.get("deliver_unit_slug_id") and str(delivery["deliver_unit_slug_id"]) == str(
            unit.get("payment_unit_id")
        ):
            return _unit_key(unit, index)
        if delivery.get("deliver_unit_slug") is not None and str(delivery["deliver_unit_slug"]) == str(unit.get("id")):
            return _unit_key(unit, index)
        if delivery.get("deliver_unit_name") and delivery.get("deliver_unit_name") == unit.get("name"):
            return _unit_key(unit, index)
    return None


def _visit_reason(delivery: dict) -> str:
    """ConnectDeliveryVisitsDetailFragment.getDisplayReason: the reason, else the flags' descriptions."""
    if delivery.get("reason"):
        return str(delivery["reason"])
    flags = delivery.get("flags") or {}
    if isinstance(flags, dict):
        return ", ".join(str(reason or slug) for slug, reason in flags.items())
    return ", ".join(str(f) for f in flags)


def _remaining_text(pending: int, days: int) -> str:
    """ConnectDeliveryPaymentUnitAdapter.remainingText (connect_results_summary_*)."""
    if pending <= 0:
        return "All Visits Done"
    if days == 0:
        return "Days Over"
    if days == 1:
        return f"{pending} by today"
    if days == 2:
        return f"{pending} by tomorrow"
    return f"{pending} in {days} days"


def _plural(count: int, one: str, other: str) -> str:
    return (one if count == 1 else other).replace("%d", str(count))


def _learn_screen(detail: dict) -> dict:
    """view_connect_learn_progress: the "Continue Learning" card (ConnectLearnProgressView.bindContinueCard)."""
    learn = detail["learn"]
    modules = learn["modules"]
    remaining = not learn["modules_complete"]
    attempted = bool(learn["assessments"])
    hours = sum(_int(m.get("time_estimate")) for m in modules)
    nxt = None
    if remaining:
        nxt = next((m for m in modules if not m["done"]), None)
        label = "Up Next"
    elif attempted and not learn["passed"]:
        done = [m for m in modules if m["done"]]
        nxt = done[-1] if done else None
        label = "Completed Module"
    if nxt is not None:
        estimate = _int(nxt.get("time_estimate"))
        card = {
            "label": label,
            "title": f"{modules.index(nxt) + 1}. {nxt['name']}",
            "subtitle": _plural(estimate, "Estimated time: %d hour", "Estimated time: %d hours"),
        }
    else:
        card = {"label": "Up Next", "title": "Assessment", "subtitle": "Pass the assessment to earn your certificate."}
    if remaining:
        cta_sub = _plural(learn["modules_total"], "Learn Module", "Learn Modules")
    elif attempted:
        cta_sub = "Take assessment"
    else:
        cta_sub = "Complete assessment"
    return {
        "continue_card": card,
        "assessment_failed": not remaining and attempted and not learn["passed"],
        "learn_cta_subtitle": cta_sub,
        "learn_pct": round(100 * learn["modules_done"] / learn["modules_total"]) if learn["modules_total"] else 0,
        "learn_hours": hours,
        "learn_hours_text": _plural(hours, "Estimated time: %d hour", "Estimated time: %d hours"),
        "learn_modules_label": _plural(len(modules), "Learn Module", "Learn Modules"),
        "learn_completed_on": max(
            (str(a.get("date") or "") for a in learn["assessments"] if a.get("passed")), default=""
        ),
        "learn_score": next((a.get("score") for a in learn["assessments"] if a.get("passed")), None),
        "learning_started": _learning_started(detail),
    }


def _job_facts(detail: dict) -> dict:
    """The delivery cards on the job intro and learn-complete views (populateDeliveryCards)."""
    opp = detail["opp"]
    claim = opp.get("claim") or {}
    units = opp.get("payment_units") or []
    max_visits = _int(opp.get("max_visits_per_user")) or _int(claim.get("max_payments"))
    daily = _int(opp.get("daily_max_visits_per_user"))
    budget = opp.get("budget_per_user")
    if budget in (None, ""):
        budget = _int(opp.get("budget_per_visit")) * max_visits
    return {
        "max_visits": max_visits,
        "per_day": f"Up to {daily} per day" if daily > 0 else "",
        "daily": daily if daily > 0 else 0,
        "days_remaining": _days_remaining(claim.get("end_date") or opp.get("end_date")),
        "max_earnings": budget,
        "units_label": _plural(len(units), "%d payment unit", "%d payment units"),
    }


def _delivery_screen(detail: dict, tab: str, query) -> dict:
    """The delivery home's tabs: Dashboard, Payment, Visits (and a unit's visit list) and More."""
    opp = detail["opp"]
    claim = opp.get("claim") or {}
    delivery = detail["delivery"] or {}
    deliveries = detail["deliveries"]
    units = opp.get("payment_units") or []
    end_date = delivery.get("end_date") or claim.get("end_date") or opp.get("end_date")
    days = _days_remaining(end_date)
    approved_by_unit: dict[str, int] = {}
    latest_by_unit: dict[str, int] = {}
    for position, d in enumerate(deliveries):
        key = _delivery_unit_key(d, units)
        if key is None:
            continue
        latest_by_unit.setdefault(key, position)
        if str(d.get("status") or "").lower() == "approved":
            approved_by_unit[key] = approved_by_unit.get(key, 0) + 1
    unit_rows = []
    for index, unit in enumerate(units):
        key = _unit_key(unit, index)
        approved = approved_by_unit.get(key, 0)
        max_total = _int(unit.get("max_total"))
        amount = _int(unit.get("amount"))
        unit_rows.append(
            {
                "key": key,
                "name": unit.get("name") or "Visit",
                "amount": unit.get("amount"),
                "approved": approved,
                "approved_amount": approved * amount,
                "remaining": _remaining_text(max_total - approved, days),
                "pct": min(100, round(100 * approved / max_total)) if max_total > 0 else 0,
                "order": latest_by_unit.get(key, len(deliveries) + index),
            }
        )
    # paymentUnitsByMostRecentVisit: the unit visited last comes first.
    visits_units = sorted(unit_rows, key=lambda row: row["order"])

    # Visit Progress (ConnectDeliveryDashboardFragment.bindVisitProgress / getJobDailyProgress)
    total = _int(delivery.get("max_payments")) or _int(claim.get("max_payments"))
    completed = _int(opp.get("deliver_progress")) or len(deliveries)
    done_today = service.visits_today({"deliveries": deliveries})
    daily_limit = _int(opp.get("daily_max_visits_per_user"))
    daily = None
    if daily_limit > 0:
        before_today = len(deliveries) - done_today
        daily = min(daily_limit, max(0, total - before_today)) if total else daily_limit
    remaining_today = max(0, (daily or 0) - done_today)

    ctx = {
        "days_remaining": days,
        "units": unit_rows,
        "visits_units": visits_units,
        "visits_total": total,
        "visits_completed": completed,
        "visits_pct": min(100, round(100 * completed / total)) if total else 0,
        "daily_limit": daily,
        "done_today": done_today,
        "daily_pct": min(100, round(100 * done_today / daily)) if daily else 0,
        "remaining_today_text": (
            _plural(remaining_today, "%d visit remaining today", "%d visits remaining today")
            if daily is not None
            else None
        ),
        "transferred": sum(_int(p.get("amount")) for p in detail["payments"]),
        "end_date": end_date,
        "ended": opp.get("is_active") is False or (bool(end_date) and days == 0),
        "max_reached": bool(total) and completed >= total,
        "daily_max_reached": daily is not None and done_today >= daily,
    }
    if tab == "visits":
        wanted = query.get("unit")
        unit = next((row for row in unit_rows if row["key"] == wanted), None)
        if unit is not None:
            status = query.get("status") if query.get("status") in dict(VISIT_FILTERS) else "all"
            rows = [d for d in deliveries if _delivery_unit_key(d, units) == unit["key"]]
            has_pending = any(str(d.get("status") or "pending").lower() == "pending" for d in rows)
            if status == "pending" and not has_pending:
                status = "all"
            visible = [
                {**d, "display_reason": _visit_reason(d), "state": str(d.get("status") or "pending").lower()}
                for d in rows
                if status == "all" or str(d.get("status") or "pending").lower() == status
            ]
            ctx.update(
                {
                    "visit_unit": unit,
                    "visit_status": status,
                    "visit_filters": [f for f in VISIT_FILTERS if f[0] != "pending" or has_pending],
                    "visit_rows": visible,
                    "visit_has_any": bool(rows),
                }
            )
    return ctx


def android_screen(detail: dict, tab: str, query) -> dict:
    """What the Android app shows for this opportunity and tab: ``screen`` names the view
    (intro, learn, learn_complete, dashboard, payment, visits, visit_list, more), with its numbers."""
    claimed = detail["claimed"]
    if tab == "about":
        screen = "intro"
    elif tab == "learn":
        screen = "learn_complete" if detail["learn"]["complete"] and not claimed else "learn"
    elif tab == "claim":
        screen = "learn_complete"
    elif tab == "deliver":
        screen = "dashboard"
    elif tab == "payments":
        screen = "payment"
    elif tab == "more":
        screen = "more"
    else:
        screen = "visits"
    ctx = {"screen": screen, **_learn_screen(detail), "facts": _job_facts(detail)}
    if claimed:
        ctx.update(_delivery_screen(detail, tab, query))
        if screen == "visits" and "visit_unit" in ctx:
            ctx["screen"] = "visit_list"
    return ctx


class _ActionView(_SessionMixin, View):
    """A POST that acts as the worker, then goes back to the opportunity's tab with a message."""

    tab = "about"
    action = ""

    def post(self, request, opportunity_id):
        if response := self._require_session():
            return response
        try:
            text = self.act(request, opportunity_id)
        except ConnectWebError as exc:
            _log_failure(self.action, exc)
            messages.error(request, user_message(exc))
        else:
            if text:
                messages.success(request, text)
            if response := self.success_redirect(request, opportunity_id):
                return response
        return redirect(f"{reverse('connect_web:opportunity', args=[opportunity_id])}?tab={self.tab}")

    def act(self, request, opportunity_id) -> str:
        raise NotImplementedError

    def success_redirect(self, request, opportunity_id):
        """Where to go after the action succeeded, if not back to the tab."""
        return None


class StartLearningView(_ActionView):
    tab = "learn"
    action = "start learning"

    def act(self, request, opportunity_id):
        service.start_learning(self.worker_session, opportunity_id)
        return "Learning started."

    def success_redirect(self, request, opportunity_id):
        # "Start learning" on the Learn tab goes straight on to the player once Connect has said yes.
        if request.POST.get("open_player") == "1":
            return redirect("connect_web:form_entry", opportunity_id, "learn")
        return None


class ClaimView(_ActionView):
    tab = "claim"
    action = "claim"

    def act(self, request, opportunity_id):
        created = service.claim(self.worker_session, opportunity_id)
        return "Opportunity claimed. You can start delivering." if created else "This opportunity was already claimed."


class ConfirmPaymentView(_ActionView):
    tab = "payments"
    action = "confirm payment"

    def act(self, request, opportunity_id):
        payment_id = (request.POST.get("payment_id") or "").strip()
        decision = request.POST.get("decision")
        if not payment_id or decision not in ("confirm", "dispute"):
            raise ConnectWebError("Choose a payment and whether you received it.")
        service.confirm_payment(self.worker_session, payment_id, decision == "confirm", opportunity_id=opportunity_id)
        return "Payment confirmed." if decision == "confirm" else "Payment marked as not received."


class FormEntryView(_SessionMixin, TemplateView):
    """The form player (a React app, ``static/connect_web``) for the opportunity's learn or deliver app.

    The page only checks the worker may run the app and hands the player its config: the
    opportunity, the app kind and labs' own API URLs (api.py). No token, HQ username, domain or
    app id reaches the browser — every engine call is made by labs.
    """

    surface_template = "form_entry.html"

    def get(self, request, *args, **kwargs):
        if kwargs["app_kind"] not in service.APP_KINDS:
            raise Http404("Unknown app kind")
        if response := self._require_session():
            return response
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(self.shell_context())
        opportunity_id, app_kind = kwargs["opportunity_id"], kwargs["app_kind"]
        ctx.update(
            {
                "opportunity_id": opportunity_id,
                "app_kind": app_kind,
                "back_tab": app_kind,
                "engine_configured": formplayer.is_configured(),
            }
        )
        try:
            opp = service.get_opportunity(self.worker_session, opportunity_id)
            ctx["opp"] = opp
            # Checks the app exists and (deliver) that the opportunity is claimed. No HQ call.
            service.form_engine_context(self.worker_session, opp, app_kind, with_token=False)
        except ConnectWebError as exc:
            _log_failure("form entry", exc)
            ctx["error"] = user_message(exc)
            return ctx
        uuid = opp["opportunity_id"]
        ctx["home_visits"] = _home_visits(self.worker_session, opp, app_kind)
        if ctx["engine_configured"]:
            # Resolve and cache the app target now (the list is already in hand), so the player's
            # first navigation makes no Connect call. A failure here is the player's to show.
            try:
                formplayer.target_for(self.worker_session, uuid, app_kind)
            except ConnectWebError as exc:
                _log_failure("form entry target", exc)
        api = {
            name: reverse(f"connect_web:api_{name}", args=[uuid, app_kind])
            for name in (
                "navigate",
                "details",
                "answer",
                "answer_media",
                "new_repeat",
                "delete_repeat",
                "change_locale",
                "submit",
                "sync",
                "media",
                "family_case",
            )
        }
        api["progress"] = reverse("connect_web:api_progress", args=[uuid])
        app = opp.get(f"{app_kind}_app") or {}
        ctx["player_config"] = {
            "opportunityId": str(uuid),
            "opportunityName": opp.get("name") or "",
            "appKind": app_kind,
            "appName": app.get("name") or ("Learn" if app_kind == "learn" else "Deliver"),
            "csrfToken": get_token(self.request),
            "api": api,
            # No back/done URLs: the player builds them from opportunityId + appKind
            # (static/connect_web/api.ts opportunityUrl), so no page text becomes a navigation target.
            "mediaMaxBytes": formplayer.media_max_bytes(),
            "mapboxToken": mapbox_token(),
            # Which surface draws the player (surfaces.py): connect-default or aiki.
            "surface": surfaces.surface_for(self.request),
        }
        return ctx


def _home_visits(session, opp: dict, app_kind: str) -> dict | None:
    """The home screen job card's visits row (StandardHomeActivityUIController.updateConnectJobProgress),
    or None where Android hides it: a learn app, or a job that is finished (ConnectJobRecord.isFinished:
    inactive or no days left).

    ``today`` is the cached delivery progress's count when labs holds one (no Connect call: the page
    never waits on it), else None and the player reads it after the screen is up.
    """
    if app_kind != "deliver" or not opp.get("claim"):
        return None
    end_date = (opp.get("claim") or {}).get("end_date") or opp.get("end_date")
    if opp.get("is_active") is False or (end_date and _days_remaining(end_date) <= 0):
        return None
    return {
        "daily_max": _int(opp.get("daily_max_visits_per_user")),
        "today": service.cached_visits_today(session, opp["opportunity_id"]),
    }


class _InboxPage(_SessionMixin, TemplateView):
    """The Inbox pages: a shell the inbox bundle (static/connect_web/inbox) fills in from inbox.py."""

    surface_template = "inbox.html"

    def get(self, request, *args, **kwargs):
        if response := self._require_session():
            return response
        return super().get(request, *args, **kwargs)

    def inbox_config(self, **extra) -> dict:
        # The routes are fixed in static/connect_web/inbox/client.ts (test_messaging pins them).
        return {"csrfToken": get_token(self.request), "surface": surfaces.surface_for(self.request), **extra}


class InboxPageView(_InboxPage):
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tab = "activity" if self.request.GET.get("tab") == "activity" else "messages"
        ctx.update(self.shell_context())
        ctx["inbox_config"] = self.inbox_config(view="list", tab=tab)
        return ctx


class ChannelPageView(_InboxPage):
    def get(self, request, *args, **kwargs):
        # A link may name the channel ("NTD Campaign Coach") rather than carry its id, which
        # differs per worker: send it on to the channel's own address.
        if self.worker_session is not None:
            asked = kwargs.get("channel_id") or ""
            try:
                channel = messaging.get_channel(self.worker_session, asked)
            except ConnectWebError:
                channel = None
            if channel is not None and channel.channel_id != asked:
                return redirect("connect_web:inbox_channel", channel_id=channel.channel_id)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(self.shell_context())
        ctx["in_channel"] = True
        ctx["inbox_config"] = self.inbox_config(view="channel", channelId=kwargs["channel_id"])
        return ctx


# ---------------------------------------------------------------------------
# Custom pages on Connect Web: Sprouts (static/connect_web/sprouts)
# ---------------------------------------------------------------------------


def _sprouts_first(item: dict) -> tuple:
    name = str(item["opp"].get("name") or "")
    return (0 if "sprouts" in name.lower() else 1, name.lower())


class SproutsPageView(_SessionMixin, TemplateView):
    """The Sprouts newborn-screening screens: a coordinator home, a hospital's monthly report, and the
    pages they link to (a child, worklists, Child Records, facility reporting, partners, data
    sources, help). Every route renders this view with a ``page`` name; the bundle draws the page.

    A fully custom desktop UI on Connect Web that reads and writes CommCare through the headless
    API (`headless.py`) as the checked-out worker. The page only decides which of the worker's
    claimed opportunities to try -- ``?opportunity=<uuid>``, else every claimed one, a "Sprouts" one
    first -- and the bundle uses the first whose deliver app has the "Babies" menu.
    """

    template_name = "connect_web/sprouts.html"
    page = "home"
    #: The worklists behind the home's glance rows (static/connect_web/sprouts/model.ts WORKLIST_KEYS).
    WORKLISTS = ("hearing", "assignments", "early", "guides", "transfers")
    #: A partner facility's slug (model.ts facilitySlug).
    SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,199}$")

    def get_context_data(self, **kwargs):
        key = kwargs.get("key") or ""
        if self.page == "list" and key not in self.WORKLISTS:
            raise Http404("No such worklist.")
        if self.page == "partner" and not self.SLUG_RE.match(key):
            raise Http404("No such facility.")
        ctx = super().get_context_data(**kwargs)
        ctx["worker_session"] = self.worker_session
        if self.worker_session is None:
            return ctx  # the template says to pick a worker first
        explicit = (self.request.GET.get("opportunity") or "").strip()
        try:
            if explicit:
                items = [{"opp": service.get_opportunity(self.worker_session, explicit)}]
            else:
                items = sorted(
                    (i for i in service.list_opportunities(self.worker_session) if i["opp"].get("claim")),
                    key=_sprouts_first,
                )
        except ConnectWebError as exc:
            _log_failure("sprouts", exc)
            ctx["error"] = user_message(exc)
            return ctx
        # Ids and names only: the bundle builds every URL from fixed routes
        # (static/connect_web/sprouts/client.ts; test_sprouts.py pins them).
        candidates = [
            {"id": str(item["opp"]["opportunity_id"]), "name": item["opp"].get("name") or ""} for item in items
        ]
        if not candidates:
            ctx["error"] = (
                f"{self.worker_session.pool_worker.display_name} has no claimed opportunity yet. "
                "Claim the Sprouts opportunity first."
            )
            return ctx
        ctx["sprouts_config"] = {
            "page": self.page,
            "caseId": kwargs.get("case_id") or "",
            "key": key,
            "worker": {"name": self.worker_session.pool_worker.display_name},
            "candidates": candidates,
            "explicit": bool(explicit),
            "csrfToken": get_token(self.request),
            "today": timezone.localdate().isoformat(),
        }
        return ctx
