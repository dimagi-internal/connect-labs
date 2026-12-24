"""A Connect worker's `Source` keeps the same contract as every other caller's
(`commcare_screens/tests/contract.py`)."""

from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest

from connect_labs.commcare_screens import http as hq_http
from connect_labs.commcare_screens.tests.contract import SourceContract
from connect_labs.commcare_screens.tests.stub_hq import HOST, StubHQ
from connect_labs.connect_web import direct, formplayer, http, service
from connect_labs.connect_web.models import PoolWorker

from . import fakes

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(servers, staff, other_staff, pool_worker, monkeypatch):
    """Two labs users, each acting as a worker of their own, on the same claimed opportunity."""
    servers.opportunities = [fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"})]
    second = PoolWorker.objects.create(phone_number="+74260000002", display_name="Test Worker 2", backup_code="123456")
    hq = StubHQ("nets-deliver", "deliverapp456", fakes.BUILD_IDS["deliverapp456"])
    ana, ben = hq.person("ana"), hq.person("ben")
    whose = {}

    def connect(request):
        if request.url.host != HOST:
            return servers.handle(request)
        assert request.url.path == "/oauth/token/", f"HQ was asked outside its client: {request.url}"
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        assert form["grant_type"] == "password" and set(form["scope"].split()) == {"sync", "mobile_access"}
        token = hq.token(whose["now"], form["scope"])
        return httpx.Response(200, json={"access_token": token, "expires_in": 900})

    monkeypatch.setattr(http, "HTTP_TRANSPORT", httpx.MockTransport(connect))
    monkeypatch.setattr(hq_http, "TRANSPORT", hq.transport())
    service.check_out(staff, pool_worker)
    service.check_out(other_staff, second)
    users = {"ana": staff, "ben": other_staff}

    def make(person):
        whose["now"] = person
        session = service.current_session(users[person.username])
        source = direct.hq_client(session, formplayer.target_for(session, fakes.OPP_UUID, "deliver"))
        service.hq_token(session, "nets-deliver", source.hq_base)
        return source

    return SimpleNamespace(hq=hq, ana=ana, ben=ben, open=make)


class TestConnectWorker(SourceContract):
    pass
