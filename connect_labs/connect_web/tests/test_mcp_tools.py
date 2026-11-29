"""The connect_web_* MCP tools, against the fake PersonalID / Connect / HQ / Formplayer.

What matters: the same access rule as the pages, the caller's own checkout (the pages' one), the
form-session scoping table, and no token, HQ username, domain or build id in any result.
"""

import json

import pytest

from connect_labs.connect_web import mcp_tools as tools
from connect_labs.connect_web import service
from connect_labs.connect_web.models import FormSession, PoolWorker, WorkerSession
from connect_labs.mcp.tool_registry import MCPToolError, get_tool

from . import fake_formplayer, fakes

pytestmark = pytest.mark.django_db

OPP = fakes.OPP_UUID
SESSION_ID = fake_formplayer.fixture("form")["session_id"]


@pytest.fixture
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
    "connect_web_work_areas",
]
WRITES = {
    "connect_web_checkout",
    "connect_web_release",
    "connect_web_start_learning",
    "connect_web_claim",
    "connect_web_confirm_payment",
    "connect_web_form_submit",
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
    ):
        with pytest.raises(MCPToolError) as err:
            call()
        assert err.value.details["error_code"] == "SESSION_UNKNOWN"
    assert not servers.formplayer.body_for("answer")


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
