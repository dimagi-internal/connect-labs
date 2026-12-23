"""The AI answers a page shows as they are written: application feedback and the fund report."""

import json
import logging

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import JsonResponse, StreamingHttpResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from connect_labs.ai import calls, claude, prompts
from connect_labs.labs.analysis.sse_streaming import stream_sse
from connect_labs.utils.sandbox_guard import require_same_origin

logger = logging.getLogger(__name__)

#: What a page may ask for: the key in `calls.USES`, and the instructions it is answered under.
STREAMED = {
    "application_coach": prompts.APPLICATION_COACH,
    "fund_report": prompts.FUND_REPORT,
}

# Seconds of silence before a keep-alive comment. A model that is thinking can
# go quiet for a while, and an idle connection is what ALB drops.
HEARTBEAT_INTERVAL = 20


def _event(event_type: str, **data) -> str:
    return f"data: {json.dumps({'event_type': event_type, **data})}\n\n"


@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(require_same_origin, name="dispatch")
class AIStreamView(LoginRequiredMixin, View):
    """POST {"agent": one of `STREAMED`, "prompt": text}; server-sent events come back:
    `delta` with a piece of text in `message`, then `complete`, or `error` with why in `error`."""

    def post(self, request):
        try:
            body = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return JsonResponse({"error": "Invalid JSON body"}, status=400)
        use, prompt = body.get("agent"), body.get("prompt")
        if not isinstance(use, str) or use not in STREAMED:
            return JsonResponse({"error": f"agent must be one of: {', '.join(STREAMED)}"}, status=400)
        if not isinstance(prompt, str) or not prompt.strip():
            return JsonResponse({"error": "prompt is required"}, status=400)

        # Streamed, not buffered. Django's ASGI handler drains a SYNC iterator in full before
        # sending any of it, so handing it `_answer()` directly meant the entire reply landed at
        # once when the model had finished. chunk_size=1 because a delta is a few tokens and the
        # user is watching for it.
        response = StreamingHttpResponse(
            stream_sse(self._answer(use, prompt.strip()), interval=HEARTBEAT_INTERVAL, chunk_size=1),
            content_type="text/event-stream",
        )
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response

    def _answer(self, use: str, prompt: str):
        try:
            for piece in calls.stream(use, prompt, instructions=STREAMED[use]):
                yield _event("delta", message=piece)
        except claude.NoClaudeKey as exc:
            yield _event("error", error=str(exc))
        except Exception:
            logger.exception("ai: %s failed", use)
            yield _event("error", error="The AI did not answer. Try again in a moment.")
        else:
            yield _event("complete")
