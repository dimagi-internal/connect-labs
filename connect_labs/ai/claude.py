"""The Claude API key labs calls Anthropic with: the one place it is read.

Labs Admin › Claude API key (`labs.models.ClaudeAPIKey`, one row) wins when it holds a key;
otherwise the `ANTHROPIC_API_KEY` environment variable (Secrets Manager on AWS), so dev, tests
and CI keep working with nothing saved.

Every Claude call goes through `client()` (the plain SDK) or `model()` (pydantic-ai), which
`ai/tests/test_claude.py` enforces: a call that builds its own client would keep using the
environment's key after an admin replaced it.

Read from the database on every use (one primary-key read), never cached: a save at Labs Admin
is in force at once on the web and worker tiers. That makes both functions synchronous database
reads, so call them BEFORE entering an event loop, not inside a coroutine.

The key never goes into a log line, an exception message or a page.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    import anthropic
    from pydantic_ai.models import Model

logger = logging.getLogger(__name__)

DB = "db"
ENV = "env"
NONE = "none"

PREFIX = "anthropic:"


class Key(NamedTuple):
    value: str
    source: str  # DB | ENV | NONE

    def __repr__(self) -> str:  # never the key, even in a traceback's locals
        return f"Key({'<set>' if self.value else '<empty>'}, source={self.source!r})"


def api_key() -> Key:
    """The key in force: Labs Admin's when one is saved, else the environment's, else empty."""
    from django.db import connection

    from connect_labs.labs.models import ClaudeAPIKey
    from connect_labs.utils.encrypted_fields import EncryptionKeyError

    # The audit image reviewers call this from short-lived pool threads, where nothing else
    # would close a connection this read opened.
    opened_here = connection.connection is None
    try:
        row = ClaudeAPIKey.load()
    except EncryptionKeyError:
        logger.error("claude: the saved API key cannot be decrypted; falling back to the environment's")
        row = None
    finally:
        if opened_here:
            connection.close()
    if row and row.key:
        return Key(row.key, DB)
    value = os.environ.get("ANTHROPIC_API_KEY", "")
    return Key(value, ENV if value else NONE)


def client() -> anthropic.Anthropic:
    """An Anthropic SDK client on the key in force."""
    import anthropic

    # `or None` leaves the SDK its own "no key" error.
    return anthropic.Anthropic(api_key=api_key().value or None)


def model(name: str) -> Model | str:
    """`name` (`anthropic:claude-…`, `openai:…`) as pydantic-ai takes it, on the key in force.

    Another provider's name is returned as it came, for pydantic-ai to resolve.
    """
    if not name.startswith(PREFIX):
        return name
    key = api_key()
    if key.source != DB:
        return name  # pydantic-ai reads the environment itself

    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    return AnthropicModel(name.removeprefix(PREFIX), provider=AnthropicProvider(api_key=key.value))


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
