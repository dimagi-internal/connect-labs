"""Every direct AI call labs makes: which there are, who answers each, and the one way to make one.

A direct call is one question and one answer: no tools, no conversation. Assistants that act for a
person are canopy agents, not calls.

    calls.run("criteria", prompt)                       # -> str
    calls.run("area_choice", text, output=AreaChoice)   # -> an AreaChoice
    calls.run_text("docs", prompt)                      # -> (text, whether it is whole)
    calls.stream("fund_report", prompt)                 # -> pieces of text as they arrive

`USES` lists them. Staff choose who answers each at Labs Admin › AI calls (`labs.models.AICallChoice`):
Claude through canopy, on its Claude subscriptions (the default); Claude on labs' own API key; or
OpenAI. A choice is read on every call, so a change is in force at once. Nothing falls back from one
to another by itself.

**Keep personal data and real field photos off canopy.** canopy does not check what it is sent, and
its calls run on a subscription's data terms, not the API key's. A use that can carry them is marked
`personal`, and stays on the API key unless staff move it.

Both functions read the database and then run an event loop of their own, so call them from
synchronous code.
"""

from __future__ import annotations

import asyncio
import logging
import os
import queue
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from connect_labs.ai import claude

if TYPE_CHECKING:
    from pydantic_ai.models import Model

logger = logging.getLogger(__name__)

CANOPY = "canopy"
ANTHROPIC = "anthropic"
OPENAI = "openai"
ROUTES = {
    CANOPY: "Claude through canopy",
    ANTHROPIC: "Claude on labs' API key",
    OPENAI: "OpenAI",
}

SONNET = "claude-sonnet-4-6"
#: The newer models think before they answer, and take no temperature.
CLAUDE_MODELS = {
    SONNET: "Claude Sonnet 4.6",
    "claude-sonnet-5-6": "Claude Sonnet 5.6",
    "claude-opus-5-6": "Claude Opus 5.6",
}
OPENAI_MODELS = {"gpt-5.2": "GPT-5.2"}
#: Added to a use's `max_tokens` on a model that thinks, whose thinking counts against it.
THINKING_ROOM = 8000

#: Seconds one try at a call may take, and all its retries together. Without a limit a call that is never
#: answered holds its worker for the SDK's ten minutes, times its retries.
TRY_TIMEOUT = 120
RUN_TIMEOUT = 360
#: Seconds `stream` waits for the next piece before giving up.
STREAM_SILENCE = 120


@dataclass(frozen=True)
class Use:
    """One direct AI call: what it is for, what it sends, and how it is asked."""

    label: str
    sends: str
    max_tokens: int
    #: What `checks` tries it with: "text", "structured", "image" or "stream".
    kind: str = "text"
    #: It can carry personal data or real field photos.
    personal: bool = False
    temperature: float | None = None

    @property
    def default(self) -> str:
        return f"{ANTHROPIC if self.personal else CANOPY}:{SONNET}"


USES = {
    "response_review": Use(
        "Labs AI review of applications",
        "An application's answers and the call's criteria, without contact details",
        max_tokens=2000,
        kind="structured",
        temperature=0,
    ),
    "credibility": Use(
        "Capability and Quality scores on a round",
        "An application's answers and follow-ups, without contact details",
        max_tokens=3500,
        kind="structured",
        temperature=0,
    ),
    "area_choice": Use(
        "How applicants chose their areas",
        "One answer from an application",
        max_tokens=300,
        kind="structured",
        temperature=0,
    ),
    "criteria": Use(
        "Suggested criteria for a new call",
        "The call's text, with the files and links given",
        max_tokens=2000,
    ),
    "application_coach": Use(
        "Feedback on a draft application",
        "The applicant's draft answers, without contact details",
        max_tokens=4096,
        kind="stream",
    ),
    "fund_report": Use(
        "Fund impact report",
        "A fund's totals, and its opportunities' names and totals",
        max_tokens=4096,
        kind="stream",
    ),
    "docs": Use(
        "Weekly changelog and help pages",
        "Merged pull requests' text and changes, and the help pages: all public",
        max_tokens=4096,
    ),
    "ors_pack_check": Use(
        "ORS pack check in audits",
        "A field worker's photo of the pack",
        max_tokens=200,
        kind="image",
        personal=True,
    ),
    "call_notes": Use(
        "Call notes import in audit reviews",
        "Notes of a call with a partner, which can name workers",
        max_tokens=4000,
        kind="structured",
        personal=True,
    ),
}


def choices() -> dict[str, dict[str, str]]:
    """What staff can pick, by route: {route: {choice: model label}}. OpenAI only where it has a key."""
    offered = {CANOPY: CLAUDE_MODELS, ANTHROPIC: CLAUDE_MODELS}
    if os.environ.get("OPENAI_API_KEY"):
        offered[OPENAI] = OPENAI_MODELS
    return {route: {f"{route}:{m}": label for m, label in models.items()} for route, models in offered.items()}


def choice(use: str) -> str:
    """The route and model in force for `use`, as `route:model`."""
    from django.db import connection

    from connect_labs.labs.models import AICallChoice

    # The audit image reviewers call this from short-lived pool threads, where nothing else
    # would close a connection this read opened.
    opened_here = connection.connection is None
    try:
        saved = AICallChoice.objects.filter(pk=use).values_list("choice", flat=True).first()
    finally:
        if opened_here:
            connection.close()
    if saved and not any(saved in models for models in choices().values()):
        logger.error("ai: %s is set to %s, which labs no longer offers; using the default", use, saved)
        saved = None
    return saved or USES[use].default


def model_name(use: str) -> str:
    """The model in force for `use`, as records name it: `anthropic:claude-…` or `openai:…`."""
    route, model = choice(use).split(":", 1)
    return f"{OPENAI if route == OPENAI else ANTHROPIC}:{model}"


def run(
    use: str, prompt: str, *, output: Any = str, instructions: str = "", image: bytes | None = None, via: str = ""
):
    """Ask, and return the answer: text, or an instance of the pydantic model `output`.

    `image` is a JPEG, or a PNG. `via` overrides the choice in force (`checks` uses it). A text cut off at the use's
    `max_tokens` is returned like any other: ask with `run_text` where that matters.
    """
    return _run(use, prompt, output=output, instructions=instructions, image=image, via=via).output


def run_text(use: str, prompt: str, *, instructions: str = "", via: str = "") -> tuple[str, bool]:
    """Ask, and return the text and whether it is whole: False when it was cut off at `max_tokens`, or refused."""
    result = _run(use, prompt, output=str, instructions=instructions, image=None, via=via)
    return result.output, result.response.finish_reason == "stop"


def _run(use: str, prompt: str, *, output: Any, instructions: str, image: bytes | None, via: str):
    from pydantic_ai import BinaryContent

    content: Any = prompt
    if image is not None:
        kind = "image/png" if image.startswith(b"\x89PNG") else "image/jpeg"
        content = [BinaryContent(image, media_type=kind), prompt]
    call = _Call(use, output, instructions, via)

    async def ask():
        async with asyncio.timeout(RUN_TIMEOUT), call.client:
            return await call.agent.run(content)

    with call:
        result = asyncio.run(ask())
        call.usage = result.usage
    return result


def stream(use: str, prompt: str, *, instructions: str = "", via: str = "") -> Iterator[str]:
    """The answer's text, in pieces as they arrive."""
    call = _Call(use, str, instructions, via)
    pieces: queue.Queue = queue.Queue()

    async def ask():
        async with call.client, call.agent.run_stream(prompt) as answer:
            async for piece in answer.stream_text(delta=True, debounce_by=None):
                pieces.put(piece)
            call.usage = answer.usage

    def work():
        try:
            asyncio.run(ask())
            pieces.put(None)
        except BaseException as exc:  # noqa: BLE001 - raised again where it is read
            pieces.put(exc)

    with call:
        threading.Thread(target=work, daemon=True, name=f"ai-{use}").start()
        while True:
            try:
                piece = pieces.get(timeout=STREAM_SILENCE)
            except queue.Empty:
                raise TimeoutError(f"no answer for {STREAM_SILENCE} seconds") from None
            if piece is None:
                return
            if isinstance(piece, BaseException):
                raise piece
            yield piece


class _Call:
    """One call: its client and agent, and one log line saying how it went. Never what was said."""

    def __init__(self, use: str, output, instructions: str, via: str):
        from pydantic_ai import Agent, NativeOutput
        from pydantic_ai.settings import ModelSettings

        spec = USES[use]
        self.use, self.via, self.usage = use, via or choice(use), None
        self.client, model = _connect(self.via)
        settings = ModelSettings(max_tokens=spec.max_tokens, timeout=TRY_TIMEOUT)
        if self.via.endswith(f":{SONNET}"):
            if spec.temperature is not None:
                settings["temperature"] = spec.temperature
        else:
            settings["max_tokens"] += THINKING_ROOM
        self.agent = Agent(
            model,
            output_type=str if output is str else NativeOutput(output),
            instructions=instructions or None,
            model_settings=settings,
        )

    def __enter__(self):
        self.began = time.monotonic()
        return self

    def __exit__(self, kind, exc, _tb):
        seconds = time.monotonic() - self.began
        if exc is None:
            tokens = (self.usage.input_tokens, self.usage.output_tokens) if self.usage else (None, None)
            logger.info("ai call: %s via %s: ok in %.2fs, %s tokens in, %s out", self.use, self.via, seconds, *tokens)
        elif not isinstance(exc, GeneratorExit):  # the reader left
            logger.warning("ai call: %s via %s: %s after %.2fs", self.use, self.via, kind.__name__, seconds)


def _connect(via: str) -> tuple[Any, Model]:
    """The client for a choice, for the caller to close, and the model on it."""
    route, model = via.split(":", 1)
    if route == OPENAI:
        from openai import AsyncOpenAI
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider

        client = AsyncOpenAI()
        return client, OpenAIChatModel(model, provider=OpenAIProvider(openai_client=client))
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    client = claude.canopy_client() if route == CANOPY else claude.key_client()
    return client, AnthropicModel(model, provider=AnthropicProvider(anthropic_client=client))
