"""One lock per test worker: every Connect Web checkout takes canopy-web's test-worker lease.

Against a fake canopy (`fake_canopy_leases`) standing in for ``POST /api/sites/capability-leases``:
a checkout takes the slot's lease with a holder label and the person's email, a device session's
lease refuses it naming the device, ending a checkout releases the lease, use heartbeats it, an
idled-out lease is taken again -- or, if a device took the worker meanwhile, the checkout ends with
CHECKOUT_LOST naming the device -- and a reservation is passed through. Off, or with canopy down,
checkouts behave exactly as before.
"""

from datetime import timedelta

import httpx
import pytest
from canopy_sdk.jose import decode, unverified_header
from canopy_sdk.keys import generate_private_key, private_pem, public_jwk
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse
from django.utils import timezone

from connect_labs.connect_web import canopy_lease, http
from connect_labs.connect_web import mcp_tools as tools
from connect_labs.connect_web import service
from connect_labs.connect_web.errors import CheckoutLost, WorkerUnavailable
from connect_labs.connect_web.models import PoolWorker, WorkerSession
from connect_labs.mcp.tool_registry import MCPToolError

from .fake_canopy_leases import FakeCanopyLeases

pytestmark = pytest.mark.django_db

KEY = generate_private_key("EdDSA")
BASE = "https://canopy.example"


@pytest.fixture
def canopy(settings, monkeypatch):
    settings.CONNECT_WEB_CANOPY_POOL = "ace/test-worker"
    settings.CANOPY_SIGNING_KEY = private_pem(KEY)
    settings.CANOPY_BASE_URL = BASE
    settings.CANOPY_APP_NAME = "connect-labs"
    fake = FakeCanopyLeases(
        {
            "worker-1": {"name": "ACE Test 1", "phone": "+74260000001"},  # pool_worker, by phone
            "worker-2": {"name": "Test Worker 2", "phone": "+74260000999"},  # by name only
            "worker-3": {"name": "ACE Test 3", "phone": "+74260000003"},
        }
    )
    monkeypatch.setattr(canopy_lease, "_post", fake)
    return fake


@built_once
def worker2(db):
    return PoolWorker.objects.create(phone_number="+74260000002", display_name="Test Worker 2", backup_code="1")


def _idle(session, minutes=2):
    """The checkout was last used `minutes` ago (so the next use writes, and keeps the lease)."""
    then = timezone.now() - timedelta(minutes=minutes)
    WorkerSession.objects.filter(pk=session.pk).update(last_used_at=then)
    session.last_used_at = then


# -- taking the lease -------------------------------------------------------------------------


def test_a_persons_checkout_takes_the_slots_lease_named_for_them(canopy, other_staff, pool_worker):
    session = service.check_out(other_staff, pool_worker)
    (acquire,) = canopy.ops("acquire")
    assert acquire["slot"] == "worker-1"
    assert acquire["holder"] == "Col League in connect-web"
    assert acquire["person"] == "colleague@dimagi.com"
    assert "reservation" not in acquire
    assert (acquire["agent"], acquire["capability"]) == ("ace", "test-worker")
    session.refresh_from_db()
    assert session.canopy_slot == "worker-1"
    assert canopy.live("worker-1")["holder"] == "Col League in connect-web"
    assert canopy.leases[session.canopy_lease_id]["status"] == "ready"


def test_an_agents_checkout_names_the_agent_and_the_labs_user(canopy, other_staff, pool_worker):
    session = service.check_out(other_staff, pool_worker, holder="ace edesia-demo reset")
    assert canopy.ops("acquire")[0]["holder"] == "ace edesia-demo reset (Col League) in connect-web"
    assert session.handle is not None and session.canopy_lease_id


def test_the_holder_label_fits_canopys_120_characters():
    label = canopy_lease.holder_label("Col League", "x" * 200)
    assert len(label) == 120 and label.endswith(" (Col League) in connect-web")
    assert len(canopy_lease.holder_label("y" * 300)) == 120


def test_a_worker_is_mapped_by_name_when_the_phone_differs(canopy, staff, worker2):
    service.check_out(staff, worker2)
    assert canopy.ops("acquire")[0]["slot"] == "worker-2"


def test_a_worker_with_no_slot_takes_no_lease(canopy, staff):
    stray = PoolWorker.objects.create(phone_number="+15550000000", display_name="Not Pooled", backup_code="1")
    session = service.check_out(staff, stray)
    assert canopy.ops("acquire") == [] and session.canopy_lease_id == ""


def test_a_no_op_recheckout_takes_no_new_lease(canopy, staff, pool_worker):
    session = service.check_out(staff, pool_worker)
    assert service.check_out(staff, pool_worker) == session
    handled = service.check_out(
        staff,
        service_worker := PoolWorker.objects.create(
            phone_number="+74260000003", display_name="ACE Test 3", backup_code="1"
        ),
        holder="agent",
    )
    assert service.check_out(staff, service_worker, checkout=handled.handle) == handled
    assert len(canopy.ops("acquire")) == 2


# -- refusals ---------------------------------------------------------------------------------


def test_a_device_sessions_lease_refuses_the_checkout_naming_the_device(canopy, staff, pool_worker):
    canopy.device("worker-1")
    with pytest.raises(WorkerUnavailable) as caught:
        service.check_out(staff, pool_worker)
    assert caught.value.error_code == "WORKER_HELD"
    assert "held by ACE device session (ace@dimagi-ai.com)" in str(caught.value)
    assert not WorkerSession.objects.filter(pool_worker=pool_worker).exists()


def test_labs_refuses_before_canopy_is_asked(canopy, staff, other_staff, pool_worker):
    service.check_out(other_staff, pool_worker)
    with pytest.raises(WorkerUnavailable, match="checked out by Col League"):
        service.check_out(staff, pool_worker)
    assert len(canopy.ops("acquire")) == 1  # only the first checkout's


def test_a_lease_taken_for_a_checkout_labs_then_refuses_is_released(canopy, staff, pool_worker, monkeypatch):
    def refuse(*args, **kwargs):
        raise WorkerUnavailable("raced", error_code="WORKER_HELD")

    monkeypatch.setattr(service, "_check_out_locked", refuse)
    with pytest.raises(WorkerUnavailable):
        service.check_out(staff, pool_worker)
    assert canopy.live("worker-1") is None
    assert len(canopy.ops("release")) == 1


# -- ending a checkout -------------------------------------------------------------------------


def test_releasing_a_checkout_releases_its_lease(canopy, staff, pool_worker, django_capture_on_commit_callbacks):
    session = service.check_out(staff, pool_worker)
    with django_capture_on_commit_callbacks(execute=True):
        service.release(session)
    assert canopy.leases[session.canopy_lease_id]["status"] == "released"
    assert canopy.live("worker-1") is None


def test_moving_to_another_worker_releases_the_first_lease(
    canopy, staff, pool_worker, worker2, django_capture_on_commit_callbacks
):
    first = service.check_out(staff, pool_worker)
    with django_capture_on_commit_callbacks(execute=True):
        service.check_out(staff, worker2)
    assert canopy.leases[first.canopy_lease_id]["status"] == "released"
    assert canopy.live("worker-2") is not None


def test_taking_over_an_idle_checkout_releases_its_lease_first(
    canopy, staff, other_staff, pool_worker, django_capture_on_commit_callbacks
):
    theirs = service.check_out(other_staff, pool_worker)
    WorkerSession.objects.filter(pk=theirs.pk).update(last_used_at=timezone.now() - timedelta(hours=2))
    with django_capture_on_commit_callbacks(execute=True):
        mine = service.check_out(staff, pool_worker, take_over=True)
    assert canopy.leases[theirs.canopy_lease_id]["status"] == "released"
    assert canopy.live("worker-1")["holder"] == "staffer@dimagi.com in connect-web"
    assert mine.canopy_lease_id != theirs.canopy_lease_id


# -- keeping the lease while the checkout is used ----------------------------------------------


def test_use_heartbeats_the_lease_at_most_once_a_minute(canopy, staff, pool_worker):
    session = service.check_out(staff, pool_worker)
    service.touch(session)  # just checked out: no write, no heartbeat
    assert canopy.ops("heartbeat") == []
    _idle(session)
    service.touch(session)
    service.touch(session)
    assert [c["lease_id"] for c in canopy.ops("heartbeat")] == [session.canopy_lease_id]


def test_an_idled_out_lease_is_taken_again(canopy, staff, pool_worker):
    session = service.check_out(staff, pool_worker)
    first = session.canopy_lease_id
    canopy.idle_out(first)
    _idle(session, minutes=20)
    service.touch(session)
    session.refresh_from_db()
    assert session.canopy_lease_id != first and canopy.leases[session.canopy_lease_id]["status"] == "ready"
    assert session.is_open


def test_a_worker_a_device_took_while_idle_ends_the_checkout_naming_the_device(canopy, staff, pool_worker):
    session = service.check_out(staff, pool_worker, holder="ace demo")
    canopy.idle_out(session.canopy_lease_id)
    canopy.device("worker-1")
    _idle(session, minutes=20)
    with pytest.raises(CheckoutLost) as caught:
        service.touch(session)
    assert caught.value.error_code == "CHECKOUT_LOST"
    assert "ACE device session (ace@dimagi-ai.com)" in str(caught.value)
    session.refresh_from_db()
    assert session.ended_at is not None


def test_the_mcp_tools_fail_checkout_lost_when_canopy_gave_the_worker_away(canopy, staff, pool_worker):
    out = tools.connect_web_checkout(staff, pool_worker.pk, holder="ace demo")
    session = WorkerSession.objects.get(handle=out["checkout"])
    canopy.idle_out(session.canopy_lease_id)
    canopy.device("worker-1")
    _idle(session, minutes=20)
    with pytest.raises(MCPToolError) as caught:
        tools.connect_web_opportunities(staff, checkout=out["checkout"])
    assert caught.value.details["error_code"] == "CHECKOUT_LOST"
    assert "ACE device session" in str(caught.value)


def test_a_page_sends_a_person_whose_worker_was_taken_back_to_the_picker(client, canopy, staff, pool_worker):
    staff.is_staff = True
    staff.save()
    client.force_login(staff)
    session = service.check_out(staff, pool_worker)
    canopy.idle_out(session.canopy_lease_id)
    canopy.device("worker-1")
    _idle(session, minutes=20)
    response = client.get(reverse("connect_web:opportunities"))
    assert response.status_code == 302 and response["Location"] == reverse("connect_web:workers")


# -- reservations ------------------------------------------------------------------------------


def test_a_reserved_worker_is_refused_naming_the_reservation(canopy, staff, pool_worker):
    canopy.reserve("edesia-demo", ["worker-1"], holders=["staffer@dimagi.com"], reason="Edesia demo Tuesday")
    with pytest.raises(WorkerUnavailable, match="reservation 'edesia-demo'"):
        service.check_out(staff, pool_worker)


def test_a_reservation_is_passed_through_and_kept_on_reacquire(canopy, staff, pool_worker):
    canopy.reserve("edesia-demo", ["worker-1"], holders=["staffer@dimagi.com"])
    out = tools.connect_web_checkout(staff, pool_worker.pk, holder="ace edesia", reservation="edesia-demo")
    assert out["canopy"]["reservation"] == "edesia-demo"
    assert canopy.ops("acquire")[-1]["reservation"] == "edesia-demo"
    session = WorkerSession.objects.get(handle=out["checkout"])
    canopy.idle_out(session.canopy_lease_id)
    _idle(session, minutes=20)
    service.touch(session)
    assert canopy.ops("acquire")[-1]["reservation"] == "edesia-demo"
    assert canopy.live("worker-1")["reservation"] == "edesia-demo"


def test_someone_not_on_the_reservation_is_refused(canopy, other_staff, pool_worker):
    canopy.reserve("edesia-demo", ["worker-1"], holders=["staffer@dimagi.com"])
    with pytest.raises(WorkerUnavailable, match="not a holder") as caught:
        service.check_out(other_staff, pool_worker, reservation="edesia-demo")
    assert caught.value.error_code == "WORKER_HELD"


# -- what people and agents see ----------------------------------------------------------------


def test_connect_web_workers_shows_canopys_holder_and_reservation(canopy, staff, pool_worker, worker2):
    canopy.device("worker-1")
    canopy.reserve("edesia-demo", ["worker-2"], holders=["staffer@dimagi.com"], reason="demo")
    stray = PoolWorker.objects.create(phone_number="+15550000000", display_name="Not Pooled", backup_code="1")
    rows = {r["worker_id"]: r for r in tools.connect_web_workers(staff)["workers"]}
    one = rows[pool_worker.pk]
    assert one["state"] == "in_use_elsewhere"
    assert one["canopy"] == {
        "slot": "worker-1",
        "reservation": None,
        "held_by": "ACE device session (ace@dimagi-ai.com)",
        "held_elsewhere": True,
    }
    two = rows[worker2.pk]["canopy"]
    assert two["held_elsewhere"] is False and two["reservation"]["name"] == "edesia-demo"
    assert two["reservation"]["reason"] == "demo"
    assert rows[stray.pk]["canopy"] is None


def test_labs_own_lease_is_not_held_elsewhere(canopy, staff, pool_worker):
    service.check_out(staff, pool_worker)
    canopy_lease.forget_listing()
    row = next(r for r in tools.connect_web_workers(staff)["workers"] if r["worker_id"] == pool_worker.pk)
    assert row["canopy"]["held_elsewhere"] is False and row["state"] == "checked_out_by_you"


def test_the_picker_shows_device_holders_and_checks_reserved_workers_out_for_the_reservation(
    client, canopy, staff, pool_worker, worker2
):
    staff.is_staff = True
    staff.save()
    client.force_login(staff)
    canopy.device("worker-1")
    canopy.reserve("edesia-demo", ["worker-2"], holders=["staffer@dimagi.com"], reason="Edesia demo")
    page = client.get(reverse("connect_web:workers")).content.decode()
    assert "In use on a device: ACE device session (ace@dimagi-ai.com)" in page
    assert "Reserved: edesia-demo — Edesia demo, until 24 Dec 2026" in page
    assert "Use for edesia-demo" in page
    assert f'name="pool_worker" value="{pool_worker.pk}"' not in page  # held on a device: not offered
    response = client.post(reverse("connect_web:workers"), {"pool_worker": worker2.pk, "reservation": "edesia-demo"})
    assert response.status_code == 302
    assert canopy.ops("acquire")[-1]["reservation"] == "edesia-demo"
    assert service.current_session(staff).canopy_reservation == "edesia-demo"


# -- off, and canopy down -----------------------------------------------------------------------


def test_off_checkouts_never_call_canopy(canopy, settings, staff, pool_worker, django_capture_on_commit_callbacks):
    settings.CONNECT_WEB_CANOPY_POOL = ""
    session = service.check_out(staff, pool_worker)
    _idle(session)
    service.touch(session)
    with django_capture_on_commit_callbacks(execute=True):
        service.release(session)
    assert canopy.calls == [] and session.canopy_lease_id == ""
    assert tools.connect_web_workers(staff)["workers"][0]["canopy"] is None


def test_without_a_signing_key_canopy_is_off(canopy, settings, staff, pool_worker):
    settings.CANOPY_SIGNING_KEY = ""
    service.check_out(staff, pool_worker)
    assert canopy.calls == []


def test_canopy_down_never_blocks_a_checkout_and_the_next_use_takes_the_lease(canopy, staff, pool_worker):
    canopy.down = True
    session = service.check_out(staff, pool_worker)
    assert session.is_open and session.canopy_lease_id == ""
    canopy.down = False
    canopy_lease.lcache._delete(canopy_lease._DOWN_KEY)  # the 30 s pause after an outage has passed
    _idle(session)
    service.touch(session)
    session.refresh_from_db()
    assert session.canopy_lease_id and canopy.live("worker-1") is not None


def test_canopy_without_the_route_yet_is_unavailable_not_a_refusal(canopy, monkeypatch, staff, pool_worker):
    monkeypatch.setattr(canopy_lease, "_post", lambda claims: (404, {"detail": "Not Found"}))
    session = service.check_out(staff, pool_worker)
    assert session.is_open and session.canopy_lease_id == ""


def test_labs_not_allowed_on_the_pool_is_logged_not_a_refusal(canopy, monkeypatch, staff, pool_worker):
    monkeypatch.setattr(canopy_lease, "_post", lambda claims: (403, {"code": "not_allowed", "detail": "nope"}))
    assert service.check_out(staff, pool_worker).is_open


# -- the wire ------------------------------------------------------------------------------------


def test_the_request_is_a_jws_signed_with_labs_host_site_key(settings, monkeypatch, db):
    settings.CONNECT_WEB_CANOPY_POOL = "ace/test-worker"
    settings.CANOPY_SIGNING_KEY = private_pem(KEY)
    settings.CANOPY_BASE_URL = BASE + "/"
    settings.CANOPY_APP_NAME = "connect-labs"
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"agent": "ace", "capability": "test-worker", "slots": [], "reservations": []})

    monkeypatch.setattr(http, "HTTP_TRANSPORT", httpx.MockTransport(handler))
    assert canopy_lease.listing(fresh=True)["slots"] == []
    (request,) = seen
    assert str(request.url) == f"{BASE}/api/sites/capability-leases"
    assert request.headers["content-type"] == "application/jwt"
    token = request.content.decode()
    header = unverified_header(token)
    assert header["typ"] == "canopy-capability-lease+jwt" and header["kid"] == public_jwk(KEY)["kid"]
    claims = decode(token, KEY.public_key(), algorithms=["EdDSA"], audience=f"{BASE}/api/sites/capability-leases")
    assert claims["iss"] == "connect-labs" and claims["exp"] - claims["iat"] == 60 and claims["jti"]
    assert (claims["op"], claims["agent"], claims["capability"]) == ("list", "ace", "test-worker")


def test_the_journey_check_skips_a_worker_a_device_holds(canopy, servers, pool_worker):
    from connect_labs.connect_web import journey

    canopy.device("worker-1")
    result = journey.run(worker=pool_worker.display_name)
    assert result.status == "skipped"
    assert "ACE device session" in result.summary
    assert servers.requests == []


@pytest.mark.parametrize(
    "status,body",
    [
        (403, {"code": "refused", "detail": "ace has no grant for capability 'test-worker' in workspace 3."}),
        (409, {"code": "ambiguous_issuer", "detail": "two tenants have a site named connect-labs"}),
        (409, {"code": "workspace_mismatch", "detail": "wrong workspace"}),
    ],
)
def test_canopy_refusing_labs_itself_never_blocks_or_ends_a_checkout(
    canopy, monkeypatch, staff, pool_worker, status, body
):
    session = service.check_out(staff, pool_worker)
    real = canopy_lease._post

    def refuse_acquire(claims):
        return (status, body) if claims["op"] in ("acquire", "heartbeat") else real(claims)

    monkeypatch.setattr(canopy_lease, "_post", refuse_acquire)
    other = PoolWorker.objects.create(phone_number="+74260000003", display_name="ACE Test 3", backup_code="1")
    assert service.check_out(staff, other, holder="agent").is_open
    _idle(session, minutes=20)
    service.touch(session)  # heartbeat refused for labs' own reasons: the checkout goes on
    session.refresh_from_db()
    assert session.ended_at is None


def test_a_release_goes_through_right_after_an_outage(canopy, staff, pool_worker, django_capture_on_commit_callbacks):
    session = service.check_out(staff, pool_worker)
    canopy_lease._down("test")
    with django_capture_on_commit_callbacks(execute=True):
        service.release(session)
    assert canopy.live("worker-1") is None


def test_a_failed_take_over_leaves_the_idle_checkout_to_take_its_lease_back(canopy, staff, other_staff, pool_worker):
    theirs = service.check_out(other_staff, pool_worker)
    WorkerSession.objects.filter(pk=theirs.pk).update(last_used_at=timezone.now() - timedelta(hours=2))
    canopy.device("worker-1")  # the take-over's acquire will be refused
    with pytest.raises(WorkerUnavailable):
        service.check_out(staff, pool_worker, take_over=True)
    theirs.refresh_from_db()
    assert theirs.ended_at is None  # labs' checkout untouched; its next use re-takes or loses the slot
