"""The Claude API key labs calls Anthropic with: the one place it is read.

It is the one saved at Labs Admin › Claude API key (`labs.models.ClaudeAPIKey`, one row), on a
laptop as on AWS. There is no fallback: with none saved, a Claude call raises `NoClaudeKey`. In
particular `ANTHROPIC_API_KEY` is ignored, though the SDK and pydantic-ai would both read it.

Every Claude call goes through `client()` (the plain SDK) or `model()` (pydantic-ai), which
`ai/tests/test_claude.py` enforces. `canopy_client()` needs no key: it calls Claude through canopy,
and only `canopy_examples` uses it.

Read from the database on every use (one primary-key read), never cached: a save at Labs Admin
is in force at once on the web and worker tiers. That makes both functions synchronous database
reads, so call them BEFORE entering an event loop, not inside a coroutine.

The key never goes into a log line, an exception message or a page.

A saved key that stops working is logged as `REFUSED`, the line the `labs-jj-claude-key-refused`
alarm counts (`infra/labs-synthetic-jobs.yml`). Callers catch and retry their own failures, so
without it a dead key is silent: from 2026-12-10 one went twelve days unnoticed.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    import anthropic
    import httpx2
    from pydantic_ai.models import Model

logger = logging.getLogger(__name__)

PREFIX = "anthropic:"

#: Logged on every 401 or 403 from Anthropic to a call made with the saved key.
REFUSED = "claude: Anthropic refused the saved API key"


class NoClaudeKey(RuntimeError):
    """No usable Claude API key is saved."""

    def __init__(self):
        super().__init__("No Claude API key is set. Dimagi staff can set one at Labs Admin > Claude API key.")


def api_key() -> str:
    """The saved key. Raises `NoClaudeKey` when there is none, or it cannot be decrypted."""
    from django.db import connection

    from connect_labs.labs.models import ClaudeAPIKey
    from connect_labs.utils.encrypted_fields import EncryptionKeyError

    # The audit image reviewers call this from short-lived pool threads, where nothing else
    # would close a connection this read opened.
    opened_here = connection.connection is None
    try:
        row = ClaudeAPIKey.load()
    except EncryptionKeyError:
        logger.error("claude: the saved API key cannot be decrypted")
        row = None
    finally:
        if opened_here:
            connection.close()
    if row is None or not row.key:
        raise NoClaudeKey
    return row.key


def client() -> anthropic.Anthropic:
    """An Anthropic SDK client on the key in force."""
    import anthropic

    sdk = anthropic.Anthropic(api_key=api_key())
    sdk._client.event_hooks["response"].append(_log_refusal)
    return sdk


def canopy_client() -> anthropic.Anthropic:
    """An Anthropic SDK client that calls Claude through canopy, on canopy's Claude subscriptions.

    Labs signs with its own site key (``CANOPY_SIGNING_KEY``): no Anthropic key is involved. A
    canopy superuser turns it on for labs' site first. Only the examples at Labs Admin › Claude
    API key use it; every other caller is on ``client()`` or ``model()``.

    Never send personal data or real field photos through it. Nothing stops you: neither canopy nor
    this function checks what is sent, and the calls run under a subscription's data terms, not an
    API key's.
    """
    import anthropic
    from canopy_sdk import claude

    from connect_labs.messaging.canopy_bridge import conf

    config = conf.host_config()
    if config is None:
        raise RuntimeError("Labs' canopy site is not configured (CANOPY_SIGNING_KEY, CANOPY_APP_NAME).")
    return anthropic.Anthropic(**claude.client_options(config), max_retries=0)


def model(name: str) -> Model | str:
    """`name` (`anthropic:claude-…`, `openai:…`) as pydantic-ai takes it, on the key in force.

    Another provider's name is returned as it came, for pydantic-ai to resolve.
    """
    if not name.startswith(PREFIX):
        return name
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    provider = AnthropicProvider(api_key=api_key())
    provider.client._client.event_hooks["response"].append(_log_refusal_async)
    return AnthropicModel(name.removeprefix(PREFIX), provider=provider)


def _log_refusal(response: httpx2.Response) -> None:
    if response.status_code in (401, 403):
        logger.error("%s (HTTP %s)", REFUSED, response.status_code)


async def _log_refusal_async(response: httpx2.Response) -> None:
    _log_refusal(response)


#: What `check` can say about a key.
VALID = "valid"
REJECTED = "rejected"
UNKNOWN = "unknown"


class Check(NamedTuple):
    verdict: str  # VALID | REJECTED | UNKNOWN
    reason: str = ""  # Anthropic's own words, or the kind of failure


def check(value: str) -> Check:
    """Whether Anthropic accepts this key, and if not why. Lists one model, so it costs no tokens."""
    import anthropic

    try:
        anthropic.Anthropic(api_key=value, timeout=10, max_retries=1).models.list(limit=1)
    except anthropic.APIStatusError as exc:
        reason = _reason(exc).replace(value, "[key]")
        # 408 and 429 are about timing. Any other 4xx (a disabled organisation is a 400, not a
        # 401) means calls with this key fail.
        rejected = 400 <= exc.status_code < 500 and exc.status_code not in (408, 429)
        logger.warning("claude: Anthropic answered %s to a new API key: %s", exc.status_code, reason)
        return Check(REJECTED if rejected else UNKNOWN, reason)
    except Exception as exc:  # no answer: not the key's fault
        logger.warning("claude: could not check a new API key (%s)", type(exc).__name__)
        return Check(UNKNOWN, type(exc).__name__)
    return Check(VALID)


def _reason(exc: anthropic.APIStatusError) -> str:
    """The message in Anthropic's error body, with the status."""
    error = exc.body.get("error") if isinstance(exc.body, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    return f"{message or 'no explanation given'} (HTTP {exc.status_code})"[:500]
