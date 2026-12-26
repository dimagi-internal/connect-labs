"""Ask Claude through labs (`connect_labs/ai/docs_views.py`). No key: GitHub signs who this job is.

Works only in a job of this repo's `main`, in the `docs-bot` environment, with `id-token: write`.
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

LABS_BASE_URL = os.environ.get("LABS_BASE_URL", "https://labs.connect.dimagi.com")
AUDIENCE = "connect-labs-ai"
TRIES = 3


def _job_token() -> str:
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    if not url:
        raise RuntimeError("Runs only as a GitHub Actions job with `id-token: write`.")
    request = urllib.request.Request(
        f"{url}&audience={urllib.parse.quote(AUDIENCE)}",
        headers={"Authorization": f"Bearer {os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["value"]


def ask(prompt: str, instructions: str) -> str:
    """Claude's answer. A busy or restarting labs is tried again; a refusal is not."""
    body = json.dumps({"prompt": prompt, "instructions": instructions}).encode()
    for attempt in range(1, TRIES + 1):
        request = urllib.request.Request(
            f"{LABS_BASE_URL}/ai/docs/",
            data=body,
            headers={"Authorization": f"Bearer {_job_token()}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=420) as response:
                return json.load(response)["text"].strip()
        except urllib.error.HTTPError as exc:
            said = exc.read()[:300].decode(errors="replace")
            if exc.code < 500 or attempt == TRIES:
                raise RuntimeError(f"labs answered {exc.code}: {said}") from exc
        except (urllib.error.URLError, TimeoutError):
            if attempt == TRIES:
                raise
        time.sleep(20 * attempt)
    raise AssertionError("unreachable")
