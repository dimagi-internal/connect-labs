"""One Claude key for all of labs: `ai.claude` reads it, and nothing goes around it."""

import asyncio
import re
from pathlib import Path

import anthropic
import httpx2
import pytest

import connect_labs
from connect_labs.ai import claude
from connect_labs.labs.models import ClaudeAPIKey

SAVED = "sk-ant-saved-invented"


@pytest.fixture
def env_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-env")


@pytest.mark.django_db
def test_with_nothing_saved_a_claude_call_fails_whatever_the_environment_holds(env_key):
    for call in (claude.api_key, claude.key_client):
        with pytest.raises(claude.NoClaudeKey, match="Labs Admin"):
            call()


@pytest.mark.django_db
def test_the_saved_key_is_the_one_used_and_a_new_one_is_in_force_at_once(env_key):
    for key in (SAVED, "sk-ant-replaced"):
        ClaudeAPIKey.objects.update_or_create(pk=1, defaults={"key": key})
        assert claude.key_client().api_key == key


@pytest.mark.django_db
def test_a_pool_thread_is_left_with_no_open_connection():
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connection

    with ThreadPoolExecutor(1) as pool:
        assert isinstance(pool.submit(claude.api_key).exception(), claude.NoClaudeKey)
        assert pool.submit(lambda: connection.connection).result() is None
    assert connection.connection is not None  # one that was already open is left alone


@pytest.mark.django_db
def test_neither_the_row_nor_the_client_prints_it():
    ClaudeAPIKey.objects.create(pk=1, key=SAVED)
    assert SAVED not in f"{claude.key_client()!r} {ClaudeAPIKey.load()!r}"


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

    real = anthropic.AsyncAnthropic
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(answer))
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: real(**kw, http_client=http))
    messages = [{"role": "user", "content": "hi"}]
    with pytest.raises(anthropic.BadRequestError):
        asyncio.run(claude.canopy_client().messages.create(model="m", max_tokens=1, messages=messages))
    [request] = seen
    assert str(request.url) == "https://canopy.example/api/sites/anthropic/v1/messages"
    assert "x-api-key" not in request.headers
    token = request.headers["authorization"].removeprefix("Bearer ")
    claims = verify_token(token, [key.public_key()], audiences=[base_url("https://canopy.example")])
    assert claims["iss"] == "connect-labs"


def test_nothing_goes_around_the_ai_app():
    """A call that does would miss what staff chose at Labs Admin, and the key saved there."""
    root = Path(connect_labs.__file__).parent
    own = re.compile(r"^\s*(import|from) (anthropic|openai|pydantic_ai)\b|ANTHROPIC_API_KEY[\"']", re.M)
    found = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "tests" not in path.parts and root / "ai" not in path.parents and own.search(path.read_text())
    ]
    assert not found, f"use connect_labs.ai.calls instead: {found}"
