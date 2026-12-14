"""Messaging someone directly: no opportunity, no invite, and the limits on it.

Every name, number and message here is invented.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from connect_labs.labs.access import scopes
from connect_labs.mcp.tool_registry import MCPToolError, get_tool
from connect_labs.messaging import direct, playbooks, router, service
from connect_labs.messaging.canopy_bridge import brief
from connect_labs.messaging.canopy_bridge.erasure import erase_worker
from connect_labs.messaging.models import DirectRecipient, PersonalIDLookupCredentials, Thread
from connect_labs.messaging.service import MessagingError
from connect_labs.messaging.tests.conftest import PROGRAM
from connect_labs.messaging.tests.fake_connectid import LOOKUP_CLIENT_ID, LOOKUP_SECRET
from connect_labs.workers.models import ConnectWorker, WorkerMembership

pytestmark = pytest.mark.django_db

PHONE = "+221770000001"
GUEST = "guest77"
PLAYBOOK = {
    "version": 1,
    "direction": "outbound",
    "trigger": {"type": "person"},
    "handler": {"kind": "human"},
    "opening": "Hello {first_name}, ready for tomorrow?",
    "approval": {"mode": "per_send"},
}


def _set(key="coach", **over):
    return playbooks.set_playbook(scopes.SYSTEM, PROGRAM, key, {**PLAYBOOK, **over})


@pytest.fixture
def staff(django_user_model, monkeypatch):
    user = django_user_model.objects.create_user(username="nurse.joy", email="joy@dimagi.com", password="x")
    user.outsider = django_user_model.objects.create_user(username="outsider", password="x")

    def holdings(caller):
        held = {PROGRAM} if scopes._user_of(caller).username == "nurse.joy" else {123}
        return scopes.Holdings(frozenset(), frozenset(), frozenset(held))

    monkeypatch.setattr(scopes, "holdings", holdings)
    monkeypatch.setattr("connect_labs.messaging.mcp_tools.require_connect_token", lambda user: "token")
    return user


@pytest.fixture
def world(fake_connectid, messaging_on, run_now, settings):
    settings.CONNECTID_CLIENT_ID = settings.CONNECTID_CLIENT_SECRET = ""
    fake_connectid.add_user(GUEST)
    fake_connectid.phones[PHONE] = GUEST
    _set()
    return fake_connectid


@pytest.fixture
def lookup_on(world):
    PersonalIDLookupCredentials.objects.create(pk=1, client_id=LOOKUP_CLIENT_ID, secret=LOOKUP_SECRET)


def _add(staff, **over):
    named = {} if "phone" in over else {"username": GUEST}
    return direct.add(staff, PROGRAM, **{"name": "Fatou Example", "agreed": "asked by email", **named, **over})


def _start(staff, key="coach", username=GUEST):
    args = dict(program_id=PROGRAM, playbook_key=key, workers=[username])
    shown = router.preview(staff, **args)
    return shown, router.commit(staff, **args, confirm=shown.get("confirm", ""))


def test_someone_on_no_opportunity_gets_the_opening_and_can_answer(staff, world):
    _add(staff)
    assert not world.messages  # adding sends nothing
    shown, done = _start(staff)
    assert shown["workers"][0]["opening"] == "Hello Fatou, ready for tomorrow?" and shown["workers"][0]["direct"]
    thread = Thread.objects.get(pk=done["started"][0]["thread_id"])
    assert len(world.messages) == 1
    assert (thread.program_id, thread.opportunity_id) == (PROGRAM, None)
    assert not WorkerMembership.objects.exists()


def test_without_being_added_a_stranger_is_still_left_out(staff, world):
    ConnectWorker.objects.create(username=GUEST)
    shown = router.preview(staff, program_id=PROGRAM, playbook_key="coach", workers=[GUEST])
    assert "not on an opportunity in this program" in shown["workers"][0]["blocked"] and "confirm" not in shown


def test_it_holds_for_that_program_only(staff, world):
    worker = _add(staff).worker
    assert direct.recipient(worker, PROGRAM + 1) is None


def test_only_people_holding_the_program_may_add_list_or_remove(staff, world):
    _add(staff)
    for call in (
        lambda: _add(staff.outsider),
        lambda: direct.listing(staff.outsider, PROGRAM),
        lambda: direct.remove(staff.outsider, PROGRAM, GUEST),
    ):
        with pytest.raises(MessagingError) as e:
            call()
        assert e.value.code == "forbidden"


@pytest.mark.parametrize(
    "over",
    [{"agreed": " "}, {"name": ""}, {"username": ""}, {"username": "a b"}, {"username": GUEST, "phone": PHONE}],
)
def test_adding_needs_one_way_to_name_them_a_name_and_how_they_agreed(staff, world, over):
    with pytest.raises(MessagingError):
        _add(staff, **over)
    assert not DirectRecipient.objects.exists()


def test_nothing_automatic_reaches_them(staff, world):
    _add(staff)
    _set("auto", trigger={"type": "api"}, approval={"mode": "auto_within_caps", "approved_by": "j"})
    result = router.start_automatic(program_id=PROGRAM, playbook_key="auto", username=GUEST, trigger="api")
    assert "only a person" in result and not Thread.objects.exists()


def test_a_playbook_about_connect_work_leaves_them_out(staff, world):
    _add(staff)
    _set("stalled", eligible={"stages": ["learning"]})
    shown = router.preview(staff, program_id=PROGRAM, playbook_key="stalled", workers=[GUEST])
    assert "work in Connect" in shown["workers"][0]["blocked"]


def test_stop_still_holds_and_adding_them_again_does_not_undo_it(staff, world):
    _add(staff)
    _start(staff)
    thread = Thread.objects.get()
    service.record_inbound(thread.address, transport_message_id="m1", text="STOP")
    _add(staff)
    shown = router.preview(staff, program_id=PROGRAM, playbook_key="coach", workers=[GUEST])
    assert "STOP" in shown["workers"][0]["blocked"]


def test_writing_in_reaches_the_programs_inbound_playbook(staff, world):
    _add(staff)
    _start(staff)
    thread = Thread.objects.get()
    service.close_thread(thread, "done")
    _set("help", direction="inbound", trigger=None, opening=None, approval=None)
    service.record_inbound(thread.address, transport_message_id="m2", text="One more question")
    assert Thread.objects.latest("pk").playbook_key == "help"


def test_removing_closes_the_conversation_and_stops_new_ones(staff, world):
    _add(staff)
    _start(staff)
    assert direct.remove(staff, PROGRAM, GUEST.upper()) == 1
    assert Thread.objects.get().state == "closed"
    shown = router.preview(staff, program_id=PROGRAM, playbook_key="coach", workers=[GUEST])
    assert shown["workers"][0]["blocked"]


def test_a_connect_worker_of_the_program_is_not_added(staff, world, worker):
    WorkerMembership.objects.create(worker=worker, opportunity_id=9001, program_id=PROGRAM)
    with pytest.raises(MessagingError, match="already a Connect Worker"):
        _add(staff, username=worker.username)


def test_dry_run_lists_them(staff, world):
    _add(staff)
    out = router.dry_run(staff, program_id=PROGRAM, playbook_key="coach")
    assert [w["username"] for w in out["eligible"]] == [GUEST]


def test_the_agent_is_told_there_is_no_work_record(staff, world):
    _add(staff)
    _start(staff)
    lines = "\n".join(brief._who(Thread.objects.get(), None, None))
    assert "messaged directly" in lines and "no learning, delivery or payment record" in lines


def test_erasure_takes_them_off_and_they_cannot_be_added_again(staff, world):
    worker = _add(staff).worker
    erase_worker(worker, by="nurse.joy")
    assert not DirectRecipient.objects.exists()
    with pytest.raises(MessagingError, match="erased"):
        _add(staff)


# --- by phone number ------------------------------------------------------------------------------


def test_a_phone_number_finds_their_username_and_is_not_kept(staff, lookup_on):
    row = _add(staff, phone="+221 77 000-00-01")
    assert row.worker.username == GUEST and not row.worker.phone


def test_without_lookup_credentials_a_phone_number_says_what_to_do(staff, world):
    with pytest.raises(MessagingError, match="Use their PersonalID username") as e:
        _add(staff, phone=PHONE)
    assert e.value.code == "lookup_off"


@pytest.mark.parametrize("phone,code", [("0770000001", "invalid"), ("+221779999999", "not_found")])
def test_a_number_that_cannot_be_found(staff, lookup_on, phone, code):
    with pytest.raises(MessagingError) as e:
        _add(staff, phone=phone)
    assert e.value.code == code


def test_a_refused_lookup_is_said_without_the_number(staff, world):
    PersonalIDLookupCredentials.objects.create(pk=1, client_id="wrong", secret="wrong")
    with pytest.raises(MessagingError) as e:
        _add(staff, phone=PHONE)
    assert e.value.code == "lookup_failed" and PHONE not in str(e.value)


# --- the tools and the page -----------------------------------------------------------------------


def test_the_tools_add_list_and_remove(staff, world):
    def tool(tool_name, user=staff, **kw):
        return get_tool(tool_name).handler(user=user, program_id=PROGRAM, **kw)

    added = tool("messaging_direct_add", username=GUEST, name="Fatou", agreed="asked by email")
    assert added["username"] == GUEST and added["added_by"] == "nurse.joy"
    assert [p["name"] for p in tool("messaging_direct_list")["people"]] == ["Fatou"]
    with pytest.raises(MCPToolError):
        tool("messaging_direct_list", user=staff.outsider)
    assert tool("messaging_direct_remove", username=GUEST)["removed"]


def test_the_page_adds_shows_the_opening_then_sends(client, staff, world):
    url = reverse("messaging:direct")
    client.force_login(staff)
    assert client.get(url).status_code == 200
    assert b"phone number" not in client.get(url, {"program": PROGRAM}).content  # labs cannot look one up here
    body = {"program": PROGRAM, "who": GUEST, "name": "Fatou Example", "agreed": "asked by email", "action": "add"}
    assert b"Added Fatou Example" in client.post(url, body, follow=True).content
    pick = {"program": PROGRAM, "username": GUEST, "playbook": "coach"}
    page = client.post(url, {**pick, "action": "preview"})
    assert b"Hello Fatou, ready for tomorrow?" in page.content and not world.messages
    sent = client.post(url, {**pick, "action": "start", "confirm": page.context["preview"]["confirm"]})
    assert sent.status_code == 302 and "/thread/" in sent.url and len(world.messages) == 1


def test_the_page_keeps_what_was_typed_when_adding_fails(client, staff, world):
    client.force_login(staff)
    body = {"program": PROGRAM, "who": PHONE, "name": "Fatou Example", "agreed": "asked by email", "action": "add"}
    html = client.post(reverse("messaging:direct"), body).content.decode()
    assert "Use their PersonalID username instead" in html and 'value="Fatou Example"' in html


def test_the_page_offers_a_phone_number_once_labs_can_look_one_up(client, staff, lookup_on):
    client.force_login(staff)
    assert b"or phone number" in client.get(reverse("messaging:direct"), {"program": PROGRAM}).content


def test_the_page_is_not_found_for_someone_without_the_program(client, staff, world):
    client.force_login(staff.outsider)
    url = reverse("messaging:direct")
    assert client.get(url, {"program": PROGRAM}).status_code == 404
    assert client.post(url, {"program": PROGRAM, "action": "add"}).status_code == 404
