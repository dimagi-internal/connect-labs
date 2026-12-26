"""`POST /ai/docs/` {prompt, instructions}: the docs jobs on GitHub ask labs' AI a question.

It answers `{text, finished}`: `finished` is false when the text was cut off, and must not be saved as a whole one.

The jobs hold no key. Each sends the identity token GitHub signs for a running job, and only a job of
this repo's `main`, in its main-only `docs-bot` environment, is answered.
"""

import json
import logging
from functools import cache

import jwt
from django.db import transaction
from django.http import HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from connect_labs.ai import calls

logger = logging.getLogger(__name__)

ISSUER = "https://token.actions.githubusercontent.com"
AUDIENCE = "connect-labs-ai"
#: What GitHub must say about the job that asks.
JOB = {
    "repository": "dimagi-internal/connect-labs",
    "ref": "refs/heads/main",
    "environment": "docs-bot",
}
#: About 100,000 tokens: a week of pull requests is a tenth of it.
MAX_BYTES = 400_000


@cache
def _github_keys() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"{ISSUER}/.well-known/jwks", timeout=10)


def _is_docs_job(request: HttpRequest) -> bool:
    kind, _, token = request.headers.get("Authorization", "").partition(" ")
    if kind != "Bearer" or not token:
        return False
    try:
        claims = jwt.decode(
            token,
            _github_keys().get_signing_key_from_jwt(token).key,
            algorithms=["RS256"],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        logger.warning("ai docs: refused a caller (%s)", type(exc).__name__)
        return False
    return all(claims.get(name) == value for name, value in JOB.items())


@transaction.non_atomic_requests  # a call can take minutes: no open transaction meanwhile
@csrf_exempt  # no session: the caller is a GitHub job, checked by its token
@require_POST
def ask(request: HttpRequest) -> JsonResponse:
    if not _is_docs_job(request):
        return JsonResponse({"error": "only this repo's docs jobs may ask"}, status=401)
    if int(request.headers.get("content-length") or 0) > MAX_BYTES:
        return JsonResponse({"error": f"the question is over {MAX_BYTES} bytes"}, status=413)
    try:
        asked = json.loads(request.body)
        prompt, instructions = asked["prompt"], asked.get("instructions", "")
    except (ValueError, KeyError, TypeError, AttributeError):
        prompt = instructions = None
    if not isinstance(prompt, str) or not prompt.strip() or not isinstance(instructions, str):
        return JsonResponse({"error": "send {prompt, instructions}"}, status=400)
    try:
        text, finished = calls.run_text("docs", prompt, instructions=instructions)
    except Exception as exc:  # noqa: BLE001 - the job shows the kind of failure; labs' log has the rest
        logger.exception("ai docs: the call failed")
        return JsonResponse({"error": f"the AI call failed ({type(exc).__name__})"}, status=502)
    return JsonResponse({"text": text, "finished": finished})
