"""Labs Admin › AI calls: every direct AI call labs makes, and who answers each (`connect_labs.ai.calls`)."""

from __future__ import annotations

import logging

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from connect_labs.ai import calls, checks
from connect_labs.labs.models import AICallChoice
from connect_labs.labs.view_mixins import AdminRequiredMixin

logger = logging.getLogger(__name__)


class AICallsView(AdminRequiredMixin, TemplateView):
    template_name = "labs/admin/ai_calls.html"

    def get_context_data(self, results=(), **kwargs):
        context = super().get_context_data(**kwargs)
        saved = {row.use: row for row in AICallChoice.objects.select_related("updated_by")}
        found = {r["use"]: r for r in results}
        context["groups"] = [(calls.ROUTES[route], models.items()) for route, models in calls.choices().items()]
        context["rows"] = [
            {
                "key": key,
                "use": use,
                "choice": calls.choice(key),
                "saved": saved.get(key),
                "result": found.get(key),
                "warn": use.personal and calls.choice(key).startswith(f"{calls.CANOPY}:"),
            }
            for key, use in calls.USES.items()
        ]
        return context

    def post(self, request, *args, **kwargs):
        if request.POST.get("check"):
            return self.render_to_response(self.get_context_data(results=checks.check_all()))
        here = redirect(reverse("labs_admin:ai_calls"))
        offered = {choice for models in calls.choices().values() for choice in models}
        wanted = {key: request.POST[key] for key in calls.USES if key in request.POST}
        if not set(wanted.values()) <= offered:
            messages.error(request, "Labs does not offer that model. Nothing changed.")
            return here
        changed = []
        for key, choice in wanted.items():
            if choice == calls.choice(key):
                continue
            if choice == calls.USES[key].default:
                AICallChoice.objects.filter(pk=key).delete()
            else:
                AICallChoice.objects.update_or_create(pk=key, defaults={"choice": choice, "updated_by": request.user})
            logger.info("ai: %s set to %s at Labs Admin by user %s", key, choice, request.user.pk)
            changed.append(calls.USES[key].label)
        if changed:
            messages.success(request, f"Saved, and in use from now on: {', '.join(changed)}.")
        else:
            messages.success(request, "Nothing to change.")
        return here
