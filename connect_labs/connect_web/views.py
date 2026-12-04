"""Connect Web's pages: pick a pool worker, then do what the worker's Android app does.

Every page goes through `service`; every POST is CSRF-protected and redirects back with a message.
A PersonalID / Connect / HQ failure is shown in plain language (`errors.user_message`), never as
a stack trace, a response body or a token.
"""

from __future__ import annotations

import logging
import re

from django.conf import settings
from django.contrib import messages
from django.http import Http404
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import TemplateView

from connect_labs.utils.dimagi_user import is_dimagi_staff

from . import api, formplayer, journey, pool, service
from .access import ConnectWebAccessMixin
from .errors import ConnectWebError, user_message
from .models import PoolWorker, WorkerSession

logger = logging.getLogger(__name__)

TABS = (
    ("about", "About"),
    ("learn", "Learn"),
    ("claim", "Claim"),
    ("deliver", "Deliver"),
    ("payments", "Payments"),
)


class _SessionMixin(ConnectWebAccessMixin):
    """Pages that act as the checked-out worker: no session sends you to the picker."""

    def dispatch(self, request, *args, **kwargs):
        self.worker_session = None
        if request.user.is_authenticated:
            self.worker_session = service.current_session(request.user)
            if self.worker_session is not None:
                # A page served from the cache makes no sign-in call; it is still use.
                service.touch(self.worker_session)
        return super().dispatch(request, *args, **kwargs)

    def _require_session(self):
        if self.worker_session is None:
            messages.info(self.request, "Pick a worker to act as first.")
            return redirect("connect_web:workers")
        return None

    def shell_context(self) -> dict:
        return {"worker_session": self.worker_session}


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
        rows = []
        for worker in PoolWorker.objects.filter(active=True):
            held = held_by_worker.get(worker.pk)
            rows.append(
                {
                    "worker": worker,
                    "held": held,
                    "held_by_me": bool(held and held.user_id == self.request.user.pk),
                    "held_by": service.display_user(held.user) if held else "",
                    "can_take_over": bool(
                        held and held.user_id != self.request.user.pk and service.can_take_over(held)
                    ),
                }
            )
        ctx.update({"rows": rows, "worker_session": mine, "next": _safe_next(self.request)})
        if is_dimagi_staff(self.request.user):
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
            service.check_out(request.user, worker, take_over=request.POST.get("take_over") == "1")
        except ConnectWebError as exc:
            messages.error(request, user_message(exc))
            return redirect("connect_web:workers")
        messages.success(request, f"You're now acting as {worker.display_name}.")
        return redirect(_safe_next(request) or "connect_web:opportunities")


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
    template_name = "connect_web/opportunities.html"

    def get(self, request, *args, **kwargs):
        if response := self._require_session():
            return response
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
        ctx["opportunities"] = [item for item in items if not item["finished"]]
        ctx["finished"] = [item for item in items if item["finished"]]
        # Custom pages built on Connect Web (headless.py) for one of this worker's opportunities.
        ctx["custom_pages"] = (
            [{"label": "Open Sprouts screens", "url": reverse("connect_web:sprouts")}]
            if any(_sprouts_first(item)[0] == 0 and item["opp"].get("claim") for item in ctx["opportunities"])
            else []
        )
        return ctx


class OpportunityDetailView(_SessionMixin, TemplateView):
    template_name = "connect_web/opportunity.html"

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
        default_tab = "deliver" if detail["claimed"] else "learn"
        tab = self.request.GET.get("tab") or default_tab
        if tab not in dict(TABS):
            tab = default_tab
        ctx.update(
            {"detail": detail, "opp": detail["opp"], "tab": tab, "tabs": TABS, "opportunity_id": opportunity_id}
        )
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

    template_name = "connect_web/form_entry.html"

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
        }
        return ctx


class _InboxPage(_SessionMixin, TemplateView):
    """The Inbox pages: a shell the inbox bundle (static/connect_web/inbox) fills in from inbox.py."""

    template_name = "connect_web/inbox.html"

    def get(self, request, *args, **kwargs):
        if response := self._require_session():
            return response
        return super().get(request, *args, **kwargs)

    def inbox_config(self, **extra) -> dict:
        # The routes are fixed in static/connect_web/inbox/client.ts (test_messaging pins them).
        return {"csrfToken": get_token(self.request), **extra}


class InboxPageView(_InboxPage):
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tab = "activity" if self.request.GET.get("tab") == "activity" else "messages"
        ctx.update(self.shell_context())
        ctx["inbox_config"] = self.inbox_config(view="list", tab=tab)
        return ctx


class ChannelPageView(_InboxPage):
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
