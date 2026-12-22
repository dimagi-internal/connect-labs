"""One Claude key for all of labs: `ai.claude` reads it, and nothing goes around it."""

import re
from pathlib import Path

import anthropic
import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.models.anthropic import AnthropicModel

import connect_labs
from connect_labs.ai import claude
from connect_labs.labs.models import ClaudeAPIKey

SAVED = "sk-ant-saved-invented"
NAME = "anthropic:claude-sonnet-4-6"


@pytest.fixture
def env_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-env")


@pytest.mark.django_db
def test_with_nothing_saved_a_claude_call_fails_whatever_the_environment_holds(env_key):
    for call in (claude.api_key, claude.client, lambda: claude.model(NAME)):
        with pytest.raises(claude.NoClaudeKey, match="Labs Admin"):
            call()
    assert claude.model("openai:gpt-4o") == "openai:gpt-4o"  # needs no Claude key


@pytest.mark.django_db
def test_the_chat_says_there_is_no_key():
    from connect_labs.ai.views import AIStreamView

    args = dict.fromkeys(
        ["current_definition", "current_render_code", "user", "access_token", "program_id"]
        + ["definition_id", "opportunity_id"]
    )
    [event] = AIStreamView()._run_streaming_agent(agent_type="workflow", prompt="hi", model=NAME, **args)
    assert "No Claude API key is set" in event


@pytest.mark.django_db
def test_a_saved_key_reaches_both_kinds_of_call(env_key):
    ClaudeAPIKey.objects.create(pk=1, key=SAVED)
    assert claude.client().api_key == SAVED
    model = claude.model(NAME)
    assert isinstance(model, AnthropicModel) and model.model_name == "claude-sonnet-4-6"
    assert model.client.api_key == SAVED
    assert claude.model("openai:gpt-4o") == "openai:gpt-4o"


@pytest.mark.django_db
def test_a_pool_thread_is_left_with_no_open_connection():
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connection

    with ThreadPoolExecutor(1) as pool:
        assert isinstance(pool.submit(claude.api_key).exception(), claude.NoClaudeKey)
        assert pool.submit(lambda: connection.connection).result() is None
    assert connection.connection is not None  # one that was already open is left alone


@pytest.mark.django_db
def test_neither_the_row_nor_the_model_prints_it():
    ClaudeAPIKey.objects.create(pk=1, key=SAVED)
    assert SAVED not in f"{claude.model(NAME)!r} {ClaudeAPIKey.load()!r}"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "module, call",
    [
        ("connect_labs.solicitations.ai_review", "score_text"),
        ("connect_labs.marketplace.credibility", "read_text"),
        ("connect_labs.marketplace.area_choice", "classify_text"),
    ],
)
def test_a_cached_agent_runs_on_the_key_in_force_now(module, call, monkeypatch):
    """The agents are cached per process, so a replaced key must reach one already built."""
    import importlib

    used = []

    class Result:
        output = "ok"

    monkeypatch.setattr(Agent, "run_sync", lambda self, prompt, *, model: used.append(model.client.api_key) or Result)
    run = getattr(importlib.import_module(module), call)
    for key in (SAVED, "sk-ant-replaced"):
        ClaudeAPIKey.objects.update_or_create(pk=1, defaults={"key": key})
        run("text")
    assert used == [SAVED, "sk-ant-replaced"]


@pytest.mark.parametrize(
    "status, verdict",
    [
        (200, claude.VALID),
        (400, claude.REJECTED),
        (401, claude.REJECTED),
        (403, claude.REJECTED),
        (429, claude.UNKNOWN),
        (500, claude.UNKNOWN),
    ],
)
def test_check_reads_anthropics_answer(monkeypatch, status, verdict):
    def answer(request):
        assert request.headers["x-api-key"] == SAVED and request.url.path == "/v1/models"
        body = {"data": [], "has_more": False, "first_id": None, "last_id": None}
        return httpx2.Response(status, json=body if status == 200 else {"error": {"message": f"no to {SAVED}"}})

    real = anthropic.Anthropic
    http = httpx2.Client(transport=httpx2.MockTransport(answer))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: real(**{**kw, "max_retries": 0}, http_client=http))
    said = claude.check(SAVED)
    assert said.verdict == verdict
    assert said.reason == ("" if status == 200 else f"no to [key] (HTTP {status})")


def test_nothing_builds_its_own_anthropic_client():
    """A call that does would miss the key saved at Labs Admin."""
    root = Path(connect_labs.__file__).parent
    own = re.compile(r"\b(Async)?Anthropic(Provider|Model)?\(|ANTHROPIC_API_KEY[\"']")
    found = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "tests" not in path.parts and path != root / "ai" / "claude.py" and own.search(path.read_text())
    ]
    assert not found, f"use connect_labs.ai.claude instead: {found}"
