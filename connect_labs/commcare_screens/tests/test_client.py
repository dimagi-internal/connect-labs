"""`HQClient`, given everything it needs: no worker, opportunity, project row or labs user anywhere."""

import ast
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from django.core.cache import cache

from connect_labs.commcare_screens import builds, http
from connect_labs.commcare_screens.client import HQClient
from connect_labs.commcare_screens.errors import NO_RELEASED_BUILD, NOT_ALLOWED_BY_HQ, SAVE_NOT_CONFIRMED, HQError
from connect_labs.workspace_core import direct as core

from .contract import SourceContract, give_cases
from .stub_hq import BASE, StubHQ

APP, BUILD = "a" * 32, "b" * 32


@pytest.fixture(autouse=True)
def _clean(settings, monkeypatch):
    settings.LABS_FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    monkeypatch.setattr(builds, "PAUSE", 0)
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def world(monkeypatch):
    hq = StubHQ("demo", APP, BUILD)
    monkeypatch.setattr(http, "TRANSPORT", hq.transport())

    def make(person, scope="sync"):
        token = hq.token(person, scope)
        return HQClient(BASE, hq.project, APP, BUILD, lambda: token, f"test:{person.username}")

    return SimpleNamespace(hq=hq, ana=hq.person("ana"), ben=hq.person("ben"), open=make)


class TestHQClient(SourceContract):
    pass


def _refusal(call) -> HQError:
    with pytest.raises(HQError) as refused:
        call()
    return refused.value


def test_the_token_is_asked_for_each_request_so_it_can_be_renewed(world):
    tokens = [world.hq.token(world.ana), world.hq.token(world.ana)]
    given = iter(tokens)
    client = HQClient(BASE, "demo", APP, BUILD, lambda: next(given), None)
    client.restore(), client.claim(["x"])
    assert [r.headers["Authorization"] for r in world.hq.requests] == [f"Bearer {t}" for t in tokens]


def test_a_token_without_the_sync_scope_gets_nothing(world):
    client = world.open(world.ana, scope="access_apis mobile_access")
    for call in (client.cases, client.owners, lambda: client.submit(b"<data/>", {}), lambda: client.claim(["x"])):
        assert _refusal(call).status == 401
    assert world.hq.saved == []


def test_a_token_for_another_project_gets_nothing(world):
    assert _refusal(world.open(world.ana, scope="sync domain:other").cases).status == 403
    assert world.open(world.ana, scope="sync domain:demo").cases().user_id == world.ana.user_id


def test_an_account_without_mobile_access_is_told_what_to_ask_for(world):
    world.ana.mobile_access = False
    refused = _refusal(world.open(world.ana).cases)
    assert refused.code == NOT_ALLOWED_BY_HQ and "Mobile App Access" in str(refused) and not refused.retryable


def test_without_a_namespace_nothing_of_the_persons_is_kept(world, monkeypatch):
    give_cases(world)
    token = world.hq.token(world.ana)
    for _ in range(2):
        HQClient(BASE, "demo", APP, BUILD, lambda: token).owners()
    assert len(world.hq.requests) == 2


@pytest.mark.parametrize("answer", [httpx.Response(504), httpx.Response(500), httpx.ReadTimeout("slow")])
def test_a_save_hq_did_not_confirm_is_never_called_unsaved_or_retried(world, monkeypatch, answer):
    sent = []

    def hq(request):
        sent.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(http, "TRANSPORT", httpx.MockTransport(hq))
    refused = _refusal(lambda: world.open(world.ana).submit(b"<data/>", {}))
    assert refused.code == SAVE_NOT_CONFIRMED and not refused.retryable and len(sent) == 1


def test_no_redirect_is_followed_with_a_token(world, monkeypatch):
    sent = []

    def hq(request):
        sent.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://example.org/"})

    monkeypatch.setattr(http, "TRANSPORT", httpx.MockTransport(hq))
    assert _refusal(world.open(world.ana).cases).status == 302
    assert sent == ["www.commcarehq.org"]


def test_hqs_own_words_are_not_in_an_error(world, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(
        http, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(400, text="no such name: Mateo"))
    )
    with pytest.raises(core.InvalidInput) as refused:
        world.open(world.ana).search([("case_type", "baby"), ("name", "Mateo")])
    assert "Mateo" not in refused.value.message + caplog.text


def test_the_released_build_is_read_once_and_only_for_an_app_of_the_project(world):
    new = []
    for _ in range(2):
        assert builds.released(BASE, "demo", APP, on_read=new.append) == BUILD
    assert new == [BUILD] and len(world.hq.requests) == 1
    for _ in range(2):
        assert _refusal(lambda: builds.released(BASE, "demo", "c" * 32)).code == NO_RELEASED_BUILD
    assert len(world.hq.requests) == 2
    builds.forget(BASE, "demo", APP)
    builds.released(BASE, "demo", APP)
    assert len(world.hq.requests) == 3


def test_a_build_lookup_survives_a_blip(world, monkeypatch):
    answers = [httpx.Response(503), httpx.ConnectError("down")]

    def hq(request):
        if answers:
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return world.hq.handle(request)

    monkeypatch.setattr(http, "TRANSPORT", httpx.MockTransport(hq))
    assert builds.released(BASE, "demo", APP) == BUILD


def test_the_package_knows_nothing_of_who_calls_it():
    allowed = ("connect_labs.workspace_core", "connect_labs.utils")
    for path in Path(http.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
            )
            for name in names:
                assert not name.startswith("connect_labs") or name.startswith(allowed), f"{path.name}: {name}"
