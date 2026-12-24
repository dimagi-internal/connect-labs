"""The Outreach day page as a Connect worker (`commcare_screens/tests/outreach.py`)."""

from types import SimpleNamespace

import httpx
import pytest

from connect_labs.commcare_screens import http
from connect_labs.commcare_screens.tests.outreach import FILES, LOOKUPS, RENDER_CODE, OutreachDay
from connect_labs.workspace_core import direct as core

from .test_direct import acting  # noqa: F401
from .test_screen_routes import screen  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def outreach(screen, servers, monkeypatch):  # noqa: F811
    screen.kept["code"] = RENDER_CODE
    sent = []
    for kept in ("_SUITES", "_CONTRACTS"):  # the same build number holds another app in other tests
        monkeypatch.setattr(core, kept, {})
    servers.restore_xml = servers.restore_xml.replace("</Registration>", f"</Registration>{LOOKUPS}")

    def hq(request):
        path = request.url.path
        for name, content in FILES.items():
            if path.endswith(f"/{name}") and "media" not in path:
                return httpx.Response(200, content=content)
        if "/receiver/" in path:
            sent.append(request.read())
            return httpx.Response(201, content=b"")
        return servers.handle(request)

    monkeypatch.setattr(http, "TRANSPORT", httpx.MockTransport(hq))
    return SimpleNamespace(ask=screen, sent=lambda: sent)


class TestConnectWorker(OutreachDay):
    pass
