"""Pages for a partner's review of a plan, and the plan page's own two panels.

* ``/microplans/r/<token>/`` -- the page behind a plan review link. It authenticates
  nobody: the token stands in for a login (see `partner_review.py`). GET is the page;
  POST takes one JSON action (comment, withdraw, decide) and answers with the new state.
* ``.../plan/<plan>/partner-preview/`` -- the same page for a signed-in planner; it
  saves nothing.
* ``.../plan/<plan>/partner-review/`` -- JSON for the plan page: links, comments and
  answers; POST issues or revokes a link.
* ``.../plan/<plan>/feasibility/`` -- JSON for the plan page: "Can this be walked?";
  POST sets this plan's limits.

A raw token is shown once, in the response to the request that issued it.
"""

from __future__ import annotations

import json

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from connect_labs.audit_trail.context import get_audit_context
from connect_labs.microplans import partner_review
from connect_labs.microplans.core import feasibility
from connect_labs.microplans.review_models import REASONS
from connect_labs.microplans.views import _ProgramScopeMixin
from connect_labs.solicitations.geography_views import _client_address, _count, _private

BAD_TOKEN_LIMIT = 30
BAD_TOKEN_WINDOW = 10 * 60
# Enough to comment on every part of a large plan in one sitting; a leaked link cannot be hammered.
SAVE_LIMIT = 200
SAVE_WINDOW = 60 * 60
MAX_BODY = 20_000


def _not_valid(request, status=404):
    return _private(render(request, "microplans/plan_review_link_invalid.html", status=status))


def _json(request):
    """The posted JSON object, or None."""
    if len(request.body) > MAX_BODY:
        return None
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _error(detail, status=400):
    return JsonResponse({"status": "error", "detail": detail}, status=status)


def _page(request, *, public, state, preview=False, **context):
    return render(
        request,
        "microplans/plan_review_link.html",
        {
            "plan": public,
            "preview": preview,
            "config": {
                "plan": public,
                "state": state,
                "preview": preview,
                "reasons": [{"key": k, "label": v} for k, v in REASONS],
                "mapbox_token": settings.MAPBOX_TOKEN or "",
            },
            **context,
        },
    )


@method_decorator([never_cache, ensure_csrf_cookie], name="dispatch")
class PlanReviewLinkPage(View):
    """The partner's page, behind the token in the URL."""

    def dispatch(self, request, *args, **kwargs):
        audit = get_audit_context()
        if audit is not None:
            # The audit trail is append-only: record the route, never the credential.
            audit.path = reverse("microplans:plan_review_link", kwargs={"token": "redacted"})
        bad = f"microplans:plan-review-link:bad:{_client_address(request)}"
        if (cache.get(bad) or 0) >= BAD_TOKEN_LIMIT:
            return _not_valid(request, status=429)
        self.link = partner_review.find_usable_link(kwargs.pop("token", None))
        if self.link is None:
            _count(bad, BAD_TOKEN_WINDOW)
            return _not_valid(request)
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        linked = partner_review.LinkedPlan(self.link)
        if not linked.found:  # the plan was deleted
            return _not_valid(request)
        return _private(_page(request, public=linked.public(), state=linked.state(), link=self.link))

    def post(self, request):
        if _count(f"microplans:plan-review-link:save:{self.link.pk}", SAVE_WINDOW) > SAVE_LIMIT:
            return _private(_error("Too many changes through this link in the last hour. Try again later.", 429))
        data = _json(request)
        actions = {
            "comment": lambda: partner_review.add_comment(self.link, data),
            "withdraw": lambda: partner_review.withdraw_comment(self.link, data.get("id")),
            "decide": lambda: partner_review.decide(self.link, data),
        }
        action = actions.get(data.get("action")) if data else None
        if action is None:
            return _private(_error("That did not arrive properly. Try again."))
        try:
            action()
        except partner_review.ReviewError as exc:
            conflict = isinstance(exc, (partner_review.ReviewClosed, partner_review.PlanChanged))
            return _private(_error(exc.messages[0], 409 if conflict else 400))
        return _private(JsonResponse({"status": "ok", "state": partner_review.LinkedPlan(self.link).state()}))


class _PlanPage(_ProgramScopeMixin, LoginRequiredMixin, View):
    """A signed-in page or endpoint about one plan of one program."""

    def _open(self, request, program_id, plan_id):
        """(data access, plan). Http404 when the plan is not there for this person."""
        from connect_labs.microplans.core.data_access import ProgramPlanDataAccess

        da = ProgramPlanDataAccess(program_id, request=request)
        plan = da.get_plan(int(plan_id))
        if plan is None:
            raise Http404("Plan not found.")
        return da, plan


@method_decorator(never_cache, name="dispatch")
class PlanReviewPreview(_PlanPage):
    def get(self, request, program_id, plan_id):
        _da, plan = self._open(request, program_id, plan_id)
        labels = partner_review.worker_labels(plan.work_areas)
        state = {
            "open": True,
            "comments": [
                partner_review.serialize_comment(c, labels=labels)
                for c in partner_review.comments_for(program_id, plan_id)
            ],
            "decision": None,
        }
        back = reverse("microplans:program_review", args=[program_id, plan_id])
        return _page(request, public=partner_review.public_plan(plan), state=state, preview=True, back_url=back)


@method_decorator(never_cache, name="dispatch")
class PlanPartnerReviewView(_PlanPage):
    def get(self, request, program_id, plan_id):
        _da, plan = self._open(request, program_id, plan_id)
        return JsonResponse({"status": "ok", "review": partner_review.review_state(program_id, plan)})

    def post(self, request, program_id, plan_id):
        da, plan = self._open(request, program_id, plan_id)
        data = _json(request) or {}
        out = {"status": "ok"}
        if data.get("action") == "issue":
            try:
                link, raw, plan = partner_review.issue_link(
                    da, plan_id, label=str(data.get("label") or ""), days=data.get("days"), user=request.user
                )
            except partner_review.ReviewError as exc:
                return _error(exc.messages[0])
            out["url"] = partner_review.link_url(request, raw)
        elif data.get("action") == "revoke":
            link = partner_review.links_for(program_id, plan_id).filter(pk=data.get("link_id") or 0).first()
            if link is None:
                return _error("That link is not there.", 404)
            partner_review.revoke_link(link, user=request.user)
        else:
            return _error("Unknown action.")
        # Issuing a link can move the plan to review, so the open editor needs its new version.
        out["revision"] = int(plan.data.get("revision", 0))
        out["review"] = partner_review.review_state(program_id, plan)
        return _private(JsonResponse(out))


@method_decorator(never_cache, name="dispatch")
class PlanFeasibilityView(_PlanPage):
    def get(self, request, program_id, plan_id):
        _da, plan = self._open(request, program_id, plan_id)
        return self._answer(plan)

    def post(self, request, program_id, plan_id):
        from connect_labs.microplans.core.data_access import StalePlanError

        da, _plan = self._open(request, program_id, plan_id)
        data = _json(request) or {}
        try:
            plan = da.set_feasibility_settings(plan_id, data.get("settings"), base_revision=data.get("revision"))
        except StalePlanError as exc:
            return _error(str(exc), 409)
        except ValueError as exc:
            return _error(str(exc))
        return self._answer(plan)

    def _answer(self, plan):
        if plan.mode != "coverage":
            return JsonResponse({"status": "ok", "feasibility": {"available": False}})
        return JsonResponse(
            {
                "status": "ok",
                "revision": int(plan.data.get("revision", 0)),
                "feasibility": feasibility.measure(plan.work_areas, plan.data.get("feasibility_settings")),
            }
        )
