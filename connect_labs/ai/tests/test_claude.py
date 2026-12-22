"""One Claude key for all of labs: `ai.claude` reads it, and nothing goes around it."""

import logging
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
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


@pytest.fixture
def anthropic_answers(monkeypatch):
    """Point both kinds of client at a local server that answers every call with `status`."""

    class Handler(BaseHTTPRequestHandler):
        status = 401

        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            body = b'{"type": "error", "error": {"type": "invented", "message": "no"}}'
            self.send_response(self.status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(claude, "api_key", lambda: SAVED)
    yield lambda status: setattr(Handler, "status", status)
    server.shutdown()
    server.server_close()


def _call_the_sdk():
    messages = [{"role": "user", "content": "hi"}]
    claude.client().messages.create(model="claude-sonnet-4-6", max_tokens=1, messages=messages)


def _call_an_agent():
    Agent().run_sync("hi", model=claude.model(NAME))


@pytest.mark.parametrize("call", [_call_the_sdk, _call_an_agent])
@pytest.mark.parametrize("status, logged", [(401, True), (403, True), (400, False)])
def test_a_refused_key_logs_the_line_the_alarm_counts(anthropic_answers, caplog, call, status, logged):
    """2026-12-10: a dead key failed every AI feature for twelve days and nothing said so."""
    anthropic_answers(status)
    with caplog.at_level(logging.ERROR, logger=claude.__name__), pytest.raises(Exception):
        call()
    lines = [r.getMessage() for r in caplog.records if r.name == claude.__name__]
    assert lines == ([f"{claude.REFUSED} (HTTP {status})"] if logged else [])
    assert SAVED not in caplog.text


def test_the_canopy_client_signs_as_labs_and_sends_no_anthropic_key(settings, env_key, monkeypatch):
    from canopy_sdk.claude import base_url, verify_token
    from canopy_sdk.keys import generate_private_key, private_pem

    key = generate_private_key("PS256")
    settings.CANOPY_SIGNING_KEY = private_pem(key)
    settings.CANOPY_APP_NAME = "connect-labs"
    settings.CANOPY_BASE_URL = "https://canopy.example"
    settings.LABS_PUBLIC_URL = "https://labs.example"
    monkeypatch.setattr("connect_labs.messaging.canopy_bridge.conf.workspace", lambda: "connect")
    seen = []

    def answer(request):
        seen.append(request)
        return httpx2.Response(400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "x"}})

    real = anthropic.Anthropic
    http = httpx2.Client(transport=httpx2.MockTransport(answer))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: real(**kw, http_client=http))
    with pytest.raises(anthropic.BadRequestError):
        claude.canopy_client().messages.create(model="m", max_tokens=1, messages=[{"role": "user", "content": "hi"}])
    [request] = seen
    assert str(request.url) == "https://canopy.example/api/sites/anthropic/v1/messages"
    assert "x-api-key" not in request.headers
    token = request.headers["authorization"].removeprefix("Bearer ")
    claims = verify_token(token, [key.public_key()], audiences=[base_url("https://canopy.example")])
    assert claims["iss"] == "connect-labs"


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
