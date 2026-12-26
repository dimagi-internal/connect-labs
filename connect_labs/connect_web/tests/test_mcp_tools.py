"""The connect_web_* MCP tools, against the fake PersonalID / Connect / HQ / Formplayer.

What matters: the same access rule as the pages, the caller's own checkout (the pages' one), the
form-session scoping table, and no token, HQ username, domain or build id in any result.
"""

import json

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.connect_web import mcp_tools as tools
from connect_labs.connect_web import service
from connect_labs.connect_web.models import FormSession, PoolWorker, WorkerSession
from connect_labs.mcp.tool_registry import MCPToolError, get_tool

from . import fake_formplayer, fakes

pytestmark = pytest.mark.django_db

OPP = fakes.OPP_UUID
SESSION_ID = fake_formplayer.fixture("form")["session_id"]


@built_once
def acting(staff, pool_worker):
    service.check_out(staff, pool_worker)
    return staff


def _claim(servers):
    servers.opportunities = [fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"})]


def _open_form(user, kind="learn"):
    screen = tools.connect_web_form_open(user, OPP, kind)
    assert screen["screen"] == "menu"
    screen = tools.connect_web_form_select(
        user, OPP, kind, selection=screen["items"][0]["select"], path=screen["path"]
    )
    assert screen["screen"] == "menu"  # Module 1: Intro → its forms
    form = tools.connect_web_form_select(user, OPP, kind, selection="0", path=screen["path"])
    assert form["screen"] == "form" and form["session_id"] == SESSION_ID
    return form


def _no_secrets(result, servers):
    text = json.dumps(result)
    for secret in ("hq-1", "pid-access", fakes.BUILD_IDS["learnapp123"], "pooluserone@", "nets-learn"):
        assert secret not in text, secret


# -- registration and access -----------------------------------------------------------------


TOOLS = [
    "connect_web_workers",
    "connect_web_checkout",
    "connect_web_release",
    "connect_web_opportunities",
    "connect_web_opportunity",
    "connect_web_start_learning",
    "connect_web_claim",
    "connect_web_confirm_payment",
    "connect_web_form_open",
    "connect_web_form_select",
    "connect_web_form_answer",
    "connect_web_form_repeat",
    "connect_web_form_submit",
    "connect_web_form_instance",
    "connect_web_form_discard",
    "connect_web_work_areas",
]
WRITES = {
    "connect_web_checkout",
    "connect_web_release",
    "connect_web_start_learning",
    "connect_web_claim",
    "connect_web_confirm_payment",
    "connect_web_form_submit",
    "connect_web_form_discard",
}


def test_every_tool_is_registered_with_its_write_flag():
    from connect_labs.mcp import tools as _all  # noqa: F401 -- the catalogue imports connect_web's

    for name in TOOLS:
        spec = get_tool(name)
        assert spec is not None, name
        assert spec.is_write == (name in WRITES), name


def test_no_restricted_caller_reaches_them():
    from connect_labs.mcp import token_scopes

    assert not set(TOOLS) & set(token_scopes.RESTRICTED_TOOLS)


@pytest.mark.parametrize("name", TOOLS)
def test_someone_connect_web_is_not_open_to_is_refused(name, outsider):
    args = {
        "connect_web_checkout": {"worker": "Test Worker 1"},
        "connect_web_opportunity": {"opportunity_id": OPP},
        "connect_web_start_learning": {"opportunity_id": OPP},
        "connect_web_claim": {"opportunity_id": OPP},
        "connect_web_confirm_payment": {"opportunity_id": OPP, "payment_id": "x"},
        "connect_web_form_open": {"opportunity_id": OPP, "app_kind": "learn"},
        "connect_web_form_select": {"opportunity_id": OPP, "app_kind": "learn"},
        "connect_web_form_answer": {"session_id": SESSION_ID, "ix": "1", "answer": "x"},
        "connect_web_form_repeat": {"session_id": SESSION_ID, "ix": "15_1", "action": "add"},
        "connect_web_form_submit": {"session_id": SESSION_ID},
        "connect_web_form_instance": {"session_id": SESSION_ID},
        "connect_web_form_discard": {"session_id": SESSION_ID},
        "connect_web_work_areas": {"opportunity_id": OPP},
    }.get(name, {})
    with pytest.raises(MCPToolError) as err:
        get_tool(name).handler(user=outsider, **args)
    assert err.value.code == "PERMISSION_DENIED"


def test_an_allow_listed_email_may_use_them(settings, outsider, pool_worker):
    settings.CONNECT_WEB_ALLOWED_EMAILS = ["outsider@example.com"]
    assert tools.connect_web_workers(outsider)["workers"][0]["state"] == "available"


def test_tools_that_act_as_the_worker_need_a_checkout(staff, pool_worker):
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_opportunities(staff)
    assert err.value.code == "NO_WORKER"


# -- the pool ----------------------------------------------------------------------------------


def test_workers_show_who_holds_each(staff, other_staff, pool_worker):
    second = PoolWorker.objects.create(phone_number="+74260000002", display_name="Test Worker 2", backup_code="1")
    service.check_out(other_staff, second)
    result = tools.connect_web_workers(staff)
    rows = {r["name"]: r for r in result["workers"]}
    assert rows["Test Worker 1"]["state"] == "available"
    assert rows["Test Worker 2"]["state"] == "in_use" and rows["Test Worker 2"]["held_by"] == "Col League"
    assert rows["Test Worker 2"]["can_take_over"] is False
    assert "phone" not in json.dumps(result) and "+7426" not in json.dumps(result)


def test_checkout_by_name_is_the_pages_checkout_and_release_ends_it(staff, pool_worker):
    result = tools.connect_web_checkout(staff, "test worker 1")
    assert result["checked_out"] == "Test Worker 1"
    assert service.current_session(staff).pool_worker == pool_worker  # the same WorkerSession the pages use
    assert tools.connect_web_workers(staff)["workers"][0]["state"] == "checked_out_by_you"
    assert tools.connect_web_release(staff) == {"released": "Test Worker 1"}
    assert service.current_session(staff) is None
    assert tools.connect_web_release(staff) == {"released": None}


def test_someone_elses_worker_is_refused_unless_idle_and_taken_over(staff, other_staff, pool_worker):
    service.check_out(other_staff, pool_worker)
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_checkout(staff, pool_worker.pk, take_over=True)
    assert err.value.code == "CONFLICT" and "Col League" in err.value.message
    WorkerSession.objects.update(last_used_at="2000-01-01T00:00:00Z")
    tools.connect_web_checkout(staff, pool_worker.pk, take_over=True)
    assert service.current_session(staff).pool_worker == pool_worker


# -- handled checkouts: one labs user, several agent sessions (ace#3631) -------------------------


@pytest.fixture
def second_worker(db):
    return PoolWorker.objects.create(phone_number="+74260000002", display_name="Test Worker 2", backup_code="1")


def test_two_sessions_of_one_labs_user_each_hold_their_own_worker(staff, pool_worker, second_worker, servers):
    a = tools.connect_web_checkout(staff, pool_worker.pk, holder="session A")
    b = tools.connect_web_checkout(staff, second_worker.pk, holder="session B")
    assert a["checkout"] != b["checkout"] and a["holder"] == "session A"
    # B's checkout did not end A's: both are open, and neither is the user's default checkout.
    assert WorkerSession.objects.filter(ended_at__isnull=True).count() == 2
    assert service.current_session(staff) is None
    # (The fakes sign in only Test Worker 1, so worker 2's checkout is read, not driven.)
    assert tools.connect_web_opportunities(staff, checkout=a["checkout"])["worker"] == "Test Worker 1"
    assert service.handled_session(staff, b["checkout"]).pool_worker == second_worker
    # A default checkout (the pages', or a caller with no handle) leaves both alone.
    third = PoolWorker.objects.create(phone_number="+74260000003", display_name="Test Worker 3", backup_code="1")
    tools.connect_web_checkout(staff, third.pk)
    assert WorkerSession.objects.filter(ended_at__isnull=True).count() == 3
    assert service.current_session(staff).pool_worker == third
    assert tools.connect_web_opportunities(staff, checkout=a["checkout"])["worker"] == "Test Worker 1"


def test_a_worker_another_of_your_sessions_holds_is_refused_naming_the_holder(staff, pool_worker):
    tools.connect_web_checkout(staff, pool_worker.pk, holder="session A")
    for kwargs in ({"holder": "session B"}, {}):
        with pytest.raises(MCPToolError) as err:
            tools.connect_web_checkout(staff, pool_worker.pk, take_over=True, **kwargs)
        assert err.value.code == "CONFLICT" and "session A" in err.value.message


def test_a_call_on_a_lost_checkout_fails_and_names_who_holds_the_worker_now(staff, pool_worker, servers):
    a = tools.connect_web_checkout(staff, pool_worker.pk, holder="session A")
    WorkerSession.objects.update(last_used_at="2000-01-01T00:00:00Z")
    tools.connect_web_checkout(staff, pool_worker.pk, holder="session B", take_over=True)
    before = len(servers.requests)
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_opportunities(staff, checkout=a["checkout"])
    assert err.value.code == "CONFLICT"
    assert err.value.details["error_code"] == "CHECKOUT_LOST"
    assert "Test Worker 1" in err.value.message and "session B" in err.value.message
    assert len(servers.requests) == before  # nothing was done as the worker
    assert tools.connect_web_release(staff, checkout=a["checkout"])["released"] is None


def test_a_handle_moves_to_another_worker_and_releases(staff, pool_worker, second_worker):
    a = tools.connect_web_checkout(staff, pool_worker.pk, holder="session A")
    moved = tools.connect_web_checkout(staff, second_worker.pk, checkout=a["checkout"])
    assert moved["checkout"] == a["checkout"] and moved["holder"] == "session A"
    assert pool_worker.active_session() is None and second_worker.active_session().handle is not None
    again = tools.connect_web_checkout(staff, second_worker.pk, checkout=a["checkout"])
    assert again["since"] == moved["since"]  # the same checkout, not a new one
    assert tools.connect_web_release(staff, checkout=a["checkout"]) == {"released": "Test Worker 2"}
    assert WorkerSession.objects.filter(ended_at__isnull=True).count() == 0


def test_a_handle_is_its_labs_users_own(staff, other_staff, pool_worker):
    a = tools.connect_web_checkout(staff, pool_worker.pk, holder="session A")
    for handle in (a["checkout"], "not-a-handle"):
        with pytest.raises(MCPToolError) as err:
            tools.connect_web_opportunities(other_staff, checkout=handle)
        assert err.value.details["error_code"] == "CHECKOUT_UNKNOWN"


def test_workers_show_the_holder_of_a_handled_checkout(staff, pool_worker):
    tools.connect_web_checkout(staff, pool_worker.pk, holder="ace edesia-demo reset")
    row = tools.connect_web_workers(staff)["workers"][0]
    assert row["state"] == "in_use" and row["holder"] == "ace edesia-demo reset" and row["your_labs_user"] is True
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_opportunities(staff)
    assert err.value.code == "NO_WORKER" and "checkout" in err.value.message


def test_an_unknown_worker_is_not_found(staff, pool_worker):
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_checkout(staff, "Nobody")
    assert err.value.code == "NOT_FOUND"


# -- opportunities -------------------------------------------------------------------------------


def test_opportunities_and_detail(acting, servers):
    listed = tools.connect_web_opportunities(acting)
    assert listed["opportunities"][0]["opportunity_id"] == OPP
    assert listed["opportunities"][0]["stage"] == "learn"
    detail = tools.connect_web_opportunity(acting, OPP)
    assert detail["learn"]["modules"] == [{"name": "Intro", "done": True}, {"name": "Using nets", "done": False}]
    assert detail["can_claim"] is False and "delivery" not in detail
    assert "claim_budget" not in detail  # Connect said nothing about the budget
    _no_secrets(detail, servers)


def test_an_unclaimed_opportunity_says_how_many_workers_its_budget_covers(acting, servers):
    servers.opportunities = [fakes.opportunity(total_budget=120000, budget_per_user=60000)]
    detail = tools.connect_web_opportunity(acting, OPP)
    assert detail["claim_budget"].startswith("the budget covers 2 workers in all")


def test_a_claimed_opportunity_has_deliveries_and_payments(acting, servers):
    _claim(servers)
    detail = tools.connect_web_opportunity(acting, 77)
    assert detail["delivery"]["visits"] == 2
    assert detail["delivery"]["statuses"] == {"approved": 1, "pending": 1}
    assert detail["payments"] == [
        {"payment_id": "9b0c-pay-uuid", "amount": 6, "date_paid": "2026-11-15", "state": "unconfirmed"}
    ]


def test_an_opportunity_the_worker_does_not_have_is_not_found(acting, servers):
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_opportunity(acting, "00000000-0000-4000-8000-00000000dead")
    assert err.value.code == "NOT_FOUND"


def test_start_learning_claim_and_confirm_payment(acting, servers):
    assert tools.connect_web_start_learning(acting, OPP)["started"] is True
    assert servers.calls("/users/start_learn_app/")
    with pytest.raises(MCPToolError) as err:  # learning isn't complete
        tools.connect_web_claim(acting, OPP)
    assert err.value.code == "CONFLICT" and err.value.details["error_code"] == "LEARNING_INCOMPLETE"
    servers.learn_progress = {
        "completed_modules": [{"module": 1}, {"module": 2}],
        "assessments": [{"date": "2026-11-03", "score": 90, "passed": True}],
    }
    assert tools.connect_web_claim(acting, OPP) == {"claimed": True, "newly_claimed": True}
    _claim(servers)
    assert tools.connect_web_confirm_payment(acting, OPP, "9b0c-pay-uuid", confirmed=False)["confirmed"] is False
    sent = servers.body(servers.calls("/api/payment/confirm")[-1])
    assert sent == {"payments": [{"id": "9b0c-pay-uuid", "confirmed": "false"}]}


# -- forms ---------------------------------------------------------------------------------------


def test_open_walk_answer_and_submit_a_learn_form(acting, servers):
    form = _open_form(acting)
    _no_secrets(form, servers)
    assert servers.formplayer.body_for("sync-db")  # the first open resyncs the worker, as the player's does
    row = FormSession.objects.get(session_id=SESSION_ID)
    assert (row.opportunity_id, row.app_kind) == (OPP, "learn")
    assert row.get_tree() is not None  # kept (encrypted) for the submit

    answered = tools.connect_web_form_answer(acting, SESSION_ID, "1", "Amina")
    assert answered["accepted"] is True
    assert answered["question"]["ix"] == "1" and answered["question"]["answer"] == "Amina"
    assert "form" not in answered and isinstance(answered["required_unanswered"], list)
    # A select by its label: sent as its 1-based number.
    tools.connect_web_form_answer(acting, SESSION_ID, "9", "Yes")
    assert servers.formplayer.body_for("answer")[-1]["answer"] == 1

    result = tools.connect_web_form_submit(acting, SESSION_ID, location="9.07 7.49 500 10")
    assert result["submitted"] is True and "Thanks for submitting" in result["message"]
    body = servers.formplayer.body_for("submit-all")[-1]
    assert body["answers"]["1"] == "Amina" and body["answers"]["9"] == 1 and body["answers"]["0"] == "OK"
    assert body["prevalidated"] is True and body["meta_location"] == "9.07 7.49 500 10"
    from connect_labs.connect_web import cache as lcache

    assert lcache.awaiting(service.current_session(acting), OPP)  # the opportunity page reads Connect fresh
    assert not FormSession.objects.filter(session_id=SESSION_ID).exists()


def test_a_refused_answer_says_why_and_keeps_the_form(acting, servers):
    _open_form(acting)
    result = tools.connect_web_form_answer(acting, SESSION_ID, "2", 50)
    assert result["accepted"] is False and result["error"] == "Must be between 1 and 30"
    hh_size = result["question"]
    assert hh_size["answer"] == 4 and hh_size["error"] == "Must be between 1 and 30"
    full = tools.connect_web_form_answer(acting, SESSION_ID, "2", 50, full_form=True)
    assert {q["ix"]: q for q in full["form"]["questions"]}["2"]["error"] == "Must be between 1 and 30"


def _answers(*pairs):
    return [{"ix": ix, "answer": answer} for ix, answer in pairs]


def test_several_answers_go_in_one_call_in_order(acting, servers):
    """One registration form took more than twenty calls, one per question."""
    _open_form(acting)
    got = tools.connect_web_form_answer(acting, SESSION_ID, answers=_answers(("1", "Amina"), ("2", 6), ("9", "Yes")))
    assert got["accepted"] is True and got["applied"] == ["1", "2", "9"] and "stopped_at" not in got
    assert [b["answer"] for b in servers.formplayer.body_for("answer")] == ["Amina", 6, 1]
    assert isinstance(got["required_unanswered"], list) and "form" not in got


def test_several_answers_stop_at_the_first_refused_one(acting, servers):
    _open_form(acting)
    got = tools.connect_web_form_answer(acting, SESSION_ID, answers=_answers(("1", "Amina"), ("2", 50), ("9", "Yes")))
    assert got["accepted"] is False and got["applied"] == ["1"]
    assert got["stopped_at"] == {"ix": "2", "error": "Must be between 1 and 30"}
    assert got["question"]["error"] == "Must be between 1 and 30"
    assert len(servers.formplayer.body_for("answer")) == 2


def test_several_answers_stop_when_an_ix_names_another_question(acting, servers, monkeypatch):
    """An answer can add a question above the next one, and the next answer would land on the wrong one."""
    _open_form(acting)
    edit = servers.formplayer._edit

    def shifting(endpoint, body, tree, session_id):
        out = edit(endpoint, body, tree, session_id)
        node, _ = servers.formplayer._find(tree, "2")
        node["question_id"] = "appeared"
        return {**out, "tree": json.loads(json.dumps(tree))}

    monkeypatch.setattr(servers.formplayer, "_edit", shifting)
    got = tools.connect_web_form_answer(acting, SESSION_ID, answers=_answers(("1", "Amina"), ("2", 6)))
    assert (
        got["applied"] == ["1"]
        and got["stopped_at"]["ix"] == "2"
        and "2" in {q["ix"] for q in got["form"]["questions"]}
    )
    assert len(servers.formplayer.body_for("answer")) == 1
    unknown = tools.connect_web_form_answer(acting, SESSION_ID, answers=_answers(("99", "x")))
    assert unknown["applied"] == [] and unknown["stopped_at"]["ix"] == "99"


@pytest.mark.parametrize("args", [{}, {"ix": "1", "answers": [{"ix": "1", "answer": "x"}]}])
def test_one_answer_or_several_never_both(acting, args):
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_form_answer(acting, SESSION_ID, **args)
    assert err.value.code == "INVALID_SCHEMA"


def test_an_answer_returns_what_it_changed_not_the_whole_form(acting, servers):
    form = _open_form(acting)
    answered = tools.connect_web_form_answer(acting, SESSION_ID, "1", "Amina")
    assert set(answered) <= {"accepted", "question", "appeared", "changed", "gone", "required_unanswered", "note"}
    assert len(json.dumps(answered)) < len(json.dumps(form))
    full = tools.connect_web_form_answer(acting, SESSION_ID, "1", "Amina", full_form=True)
    assert {q["ix"] for q in full["form"]["questions"]} == {q["ix"] for q in form["questions"]}


def test_form_changes_lists_what_appeared_changed_and_went():
    before = [
        {"type": "question", "ix": "0", "datatype": "str", "caption": "Name", "answer": None},
        {"type": "question", "ix": "1", "datatype": "info", "caption": "You got 0 of 2 right"},
        {"type": "question", "ix": "2", "datatype": "info", "caption": "Read module 1 again"},
    ]
    after = [
        {"type": "question", "ix": "0", "datatype": "str", "caption": "Name", "answer": "A"},
        {"type": "question", "ix": "1", "datatype": "info", "caption": "You got 1 of 2 right"},
        {"type": "question", "ix": "3", "datatype": "str", "caption": "Age", "answer": None, "required": 1},
    ]
    out = tools._form_changes("s", before, after, "0", {})
    assert out["question"]["answer"] == "A"
    assert [q["label"] for q in out["changed"]] == ["You got 1 of 2 right"]
    assert [q["ix"] for q in out["appeared"]] == ["3"] and out["gone"] == ["2"]
    assert out["required_unanswered"] == ["3"]


def test_repeats(acting, servers):
    _open_form(acting)
    result = tools.connect_web_form_repeat(acting, SESSION_ID, "15_1", "add")
    assert any(q["ix"] == "15_1,0" for q in result["form"]["questions"])
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_form_repeat(acting, SESSION_ID, "15_1", "explode")
    assert err.value.code == "BAD_REQUEST"


def test_a_validation_error_on_submit_names_the_questions(acting, servers):
    _open_form(acting)
    servers.formplayer.responses["submit-all"] = "submit_validation_error"
    result = tools.connect_web_form_submit(acting, SESSION_ID)
    assert result["submitted"] is False
    assert result["errors"]["1"]["error"] == "An answer is required."


def test_a_case_list_and_its_pages(acting, servers):
    _claim(servers)
    root = tools.connect_web_form_open(acting, OPP, "deliver")
    cases = tools.connect_web_form_select(acting, OPP, "deliver", selection="1", path=root["path"])
    assert cases["screen"] == "case_list" and cases["rows"]
    tools.connect_web_form_select(acting, OPP, "deliver", path=["1"], page=2, search="Amina")
    sent = servers.formplayer.body_for("navigate_menu")[-1]
    assert (sent["offset"], sent["cases_per_page"], sent["search_text"]) == (20, 10, "Amina")


def test_deliver_needs_a_claim(acting, servers):
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_form_open(acting, OPP, "deliver")
    assert err.value.code == "CONFLICT" and err.value.details["error_code"] == "NOT_CLAIMED"


def test_a_form_session_from_another_checkout_is_refused(acting, other_staff, servers):
    _open_form(acting)
    other = PoolWorker.objects.create(phone_number="+74260000002", display_name="Test Worker 2", backup_code="1")
    service.check_out(other_staff, other)
    for call in (
        lambda: tools.connect_web_form_answer(other_staff, SESSION_ID, "1", "x"),
        lambda: tools.connect_web_form_submit(other_staff, SESSION_ID),
        lambda: tools.connect_web_form_instance(other_staff, SESSION_ID),
        lambda: tools.connect_web_form_discard(other_staff, SESSION_ID),
    ):
        with pytest.raises(MCPToolError) as err:
            call()
        assert err.value.details["error_code"] == "SESSION_UNKNOWN"
    assert not servers.formplayer.body_for("answer")
    assert not servers.formplayer.body_for("get-instance")


def test_a_released_checkout_forgets_its_forms(acting, servers):
    _open_form(acting)
    tools.connect_web_release(acting)
    tools.connect_web_checkout(acting, "Test Worker 1")
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_form_answer(acting, SESSION_ID, "1", "x")
    assert err.value.details["error_code"] == "SESSION_UNKNOWN"


def test_a_form_opened_in_the_browser_is_not_submitted_blind(acting, servers):
    session = service.current_session(acting)
    FormSession.objects.create(worker_session=session, session_id=SESSION_ID, opportunity_id=OPP, app_kind="learn")
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_form_submit(acting, SESSION_ID)
    assert err.value.code == "BAD_REQUEST"
    assert not servers.formplayer.body_for("submit-all")


# -- reading the instance, and closing a form without submitting ------------------------------


def test_the_instance_is_read_without_submitting(acting, servers):
    _open_form(acting)
    tools.connect_web_form_answer(acting, SESSION_ID, "1", "Amina")
    result = tools.connect_web_form_instance(acting, SESSION_ID)
    assert set(result) == {"session_id", "opportunity_id", "app_kind", "xmlns", "instance_xml"}
    assert result["session_id"] == SESSION_ID and result["opportunity_id"] == OPP and result["app_kind"] == "learn"
    assert result["xmlns"] == fake_formplayer.FakeFormplayer.XMLNS
    xml = result["instance_xml"]
    assert "<hh_name>Amina</hh_name>" in xml and "<n0:timeStart>" in xml and "<n0:instanceID>" in xml
    assert servers.formplayer.body_for("get-instance")[-1]["session_id"] == SESSION_ID
    assert not servers.formplayer.body_for("submit-all")
    assert FormSession.objects.filter(session_id=SESSION_ID).exists()  # still open: answer or submit on
    for secret in ("hq-1", "pid-access", fakes.BUILD_IDS["learnapp123"]):
        assert secret not in json.dumps(result), secret
    # The other tools' responses don't start carrying the XML.
    answered = tools.connect_web_form_answer(acting, SESSION_ID, "1", "Amina", full_form=True)
    assert "instance" not in json.dumps(answered).lower()


def test_an_instance_formplayer_has_lost_says_start_again(acting, servers):
    _open_form(acting)
    servers.formplayer.open_sessions.discard(SESSION_ID)
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_form_instance(acting, SESSION_ID)
    assert err.value.details["error_code"] == "SESSION_EXPIRED"


def test_an_empty_instance_is_an_upstream_error(acting, servers):
    _open_form(acting)
    servers.formplayer.responses["get-instance"] = {"output": "", "xmlns": None}
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_form_instance(acting, SESSION_ID)
    assert err.value.code == "UPSTREAM_ERROR"


def test_a_discarded_form_is_closed_and_never_submitted(acting, servers):
    _open_form(acting)
    result = tools.connect_web_form_discard(acting, SESSION_ID)
    assert result == {"discarded": True, "session_id": SESSION_ID, "opportunity_id": OPP, "app_kind": "learn"}
    assert not FormSession.objects.filter(session_id=SESSION_ID).exists()
    assert not servers.formplayer.body_for("submit-all")
    for call in (
        lambda: tools.connect_web_form_answer(acting, SESSION_ID, "1", "x"),
        lambda: tools.connect_web_form_submit(acting, SESSION_ID),
        lambda: tools.connect_web_form_instance(acting, SESSION_ID),
        lambda: tools.connect_web_form_discard(acting, SESSION_ID),
    ):
        with pytest.raises(MCPToolError) as err:
            call()
        assert err.value.details["error_code"] == "SESSION_UNKNOWN"
    assert service.current_session(acting) is not None  # the checkout is untouched


def test_instance_and_discard_act_as_the_handles_worker(staff, pool_worker):
    handle = tools.connect_web_checkout(staff, pool_worker.pk, holder="ace edesia-demo reset")["checkout"]
    screen = tools.connect_web_form_open(staff, OPP, "learn", checkout=handle)
    screen = tools.connect_web_form_select(staff, OPP, "learn", selection="0", path=screen["path"], checkout=handle)
    tools.connect_web_form_select(staff, OPP, "learn", selection="0", path=screen["path"], checkout=handle)
    assert tools.connect_web_form_instance(staff, SESSION_ID, checkout=handle)["session_id"] == SESSION_ID
    assert tools.connect_web_form_discard(staff, SESSION_ID, checkout=handle)["discarded"] is True
    assert not FormSession.objects.filter(session_id=SESSION_ID).exists()
