"""Labs Admin › Claude API key: set, replace or delete the key labs calls Claude with.

In force at once on the web and worker tiers, with no deploy or restart (`connect_labs.ai.claude`).
The key is write-only: never rendered back, not even in part, never logged, never put in a message.
The page says only that one is set, when, and by whom.
"""

from __future__ import annotations

import logging

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from connect_labs.ai import canopy_examples, claude
from connect_labs.labs.models import ClaudeAPIKey
from connect_labs.labs.view_mixins import AdminRequiredMixin

logger = logging.getLogger(__name__)


class ClaudeKeyView(AdminRequiredMixin, TemplateView):
    template_name = "labs/admin/claude_key.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            in_force = bool(claude.api_key())
        except claude.NoClaudeKey:
            in_force = False
        # The key itself is not selected, so this works even when it cannot be decrypted.
        saved = ClaudeAPIKey.objects.defer("key").select_related("updated_by").first()
        context.update(in_force=in_force, saved=saved)
        return context

    def post(self, request, *args, **kwargs):
        here = redirect(reverse("labs_admin:claude_key"))
        if request.POST.get("try_canopy"):
            try:
                results = canopy_examples.run_all()
            except RuntimeError as exc:  # labs' canopy site is not configured
                messages.error(request, str(exc))
                return here
            return self.render_to_response(self.get_context_data(canopy_results=results))
        if request.POST.get("delete"):
            ClaudeAPIKey.objects.all().delete()
            logger.info("claude: API key deleted at Labs Admin by user %s", request.user.pk)
            messages.success(request, "Deleted. Labs has no Claude key now, so its Claude features will fail.")
            return here

        key = "".join((request.POST.get("key") or "").split())  # a paste can carry line breaks
        if not key:
            messages.error(request, "Enter a key.")
            return here
        if not (key.startswith("sk-ant-") and key.isascii()):
            messages.error(request, "That is not a Claude API key: they start with sk-ant-. Nothing changed.")
            return here
        verdict, reason = claude.check(key)
        if verdict == claude.REJECTED:
            messages.error(request, f"Anthropic refused that key, so nothing changed. It said: {reason}")
            return here

        # A plain save writes without reading the old row, which may not be decryptable.
        ClaudeAPIKey(pk=ClaudeAPIKey.SINGLETON_PK, key=key, updated_by=request.user).save()
        logger.info("claude: API key saved at Labs Admin by user %s (%s)", request.user.pk, verdict)
        if verdict == claude.VALID:
            messages.success(request, "Saved. Anthropic accepted the key, and labs uses it from now on.")
        else:
            messages.warning(request, f"Saved and in use, but the key could not be checked: {reason}")
        return here
