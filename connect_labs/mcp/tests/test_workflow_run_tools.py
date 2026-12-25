"""The workflow run tools: read a run's grading, run its actions."""

from unittest.mock import MagicMock

import pytest
from canopy_sdk.testing.built_once import built_once
from django.contrib.auth import get_user_model
from django.core.signing import TimestampSigner

import connect_labs.mcp.tools.workflow_run as wa
from connect_labs.mcp.tool_registry import MCPToolError, get_tool
from connect_labs.workflow.data_access import WorkflowDefinitionRecord, WorkflowRunRecord
from connect_labs.workflow.models import WorkflowActionExecution

pytestmark = pytest.mark.django_db

PAYLOAD = {
    "cMeasures": [
        {"indicator": "wt", "label": "Weighed", "direction": "higher", "bands": [80, 60], "unit": "%"},
        {"indicator": "fu", "label": "Followed up", "direction": "higher", "bands": [90, 70], "unit": "%"},
    ],
    "programInd": {},
    "byLLO": [],
    "byOpp": [],
    "byFLW": [
        {
            "key": "10::asha",
            "opp": 10,
            "username": "asha",
            "llo": "Org A",
            "n": 30,
            "reds": 1,
            "rows": [0, 1],
            "ind": {"wt": {"band": "red", "value": 0.4, "n": 30}, "fu": {"band": "green", "value": 0.95, "n": 30}},
        },
        {
            "key": "10::binta",
            "opp": 10,
            "username": "binta",
            "llo": "Org A",
            "n": 22,
            "reds": 0,
            "rows": [],
            "ind": {"wt": {"band": "green", "value": 0.9, "n": 22}, "fu": {"band": "yellow", "value": 0.8, "n": 22}},
        },
    ],
    "cases": [{"entity_id": "c1"}, {"entity_id": "c2"}],
    "display": {"worker": "community health worker"},
}


@built_once
def user():
    return get_user_model().objects.create_user(username="manager", password="p")


COACH = {
    "key": "initiate_ai_coach",
    "type": "start_ocs_outreach",
    "label": "Initiate AI coach",
    "defaults": {"prompt": "Talk with them.", "bot": "bot-1"},
}


def _definition(share=True, actions=(COACH,), template_type="indicator_programme_report"):
    config = {"templateType": template_type, "agent": {"share": share}, "actions": list(actions)}
    return WorkflowDefinitionRecord(
        {
            "id": 7,
            "experiment": "workflows",
            "type": "WorkflowDefinition",
            "opportunity_id": None,
            "program_id": 25,
            "data": {"name": "Programme report", "templateType": template_type, "config": config},
        }
    )


def _completed_run():
    return WorkflowRunRecord(
        {
            "id": 70,
            "experiment": "workflow_runs",
            "type": "WorkflowRun",
            "opportunity_id": None,
            "program_id": 25,
            "data": {
                "definition_id": 7,
                "status": "completed",
                "state": {},
                "snapshot": {"state": {"snapshot": PAYLOAD}, "pipelines": {}, "workers": []},
            },
        }
    )


@pytest.fixture
def wda(monkeypatch):
    fake = MagicMock()
    fake.get_run.return_value = _completed_run()
    fake.get_definition.return_value = _definition()
    fake.access_token = "tok"
    monkeypatch.setattr(wa, "_wda_for_user", lambda user, opportunity_id=None, program_id=None: fake)
    monkeypatch.setattr(wa, "_delegated_token", lambda: None)
    return fake


def _call(name, user, **kwargs):
    return get_tool(name).handler(user=user, **kwargs)


def _as_the_persons_view():
    """canopy's verified ``Canopy-View`` for this call: the person's own View is calling
    (``mcp/server.py`` binds it once per call; here it is bound by hand)."""
    from connect_labs.mcp import execution

    return execution.bound_view(execution.CallView(view=object()))


def test_context_names_the_indicators_bands_and_the_workflows_actions(user, wda):
    out = _call("workflow_run_context", user, run_id=70, program_id=25)
    assert [i["id"] for i in out["indicators"]] == ["wt", "fu"]
    assert out["indicators"][0]["bands"] == [80, 60]
    assert [(a["key"], a["label"]) for a in out["actions"]] == [("initiate_ai_coach", "Initiate AI coach")]
    assert out["grading"]["source"] == "stored"
    assert out["page_url"] == "/labs/workflow/7/run/?run_id=70&program_id=25"
    assert out["nouns"] == {"worker": "community health worker"}


def test_red_workers_come_from_the_runs_own_grading(user, wda):
    out = _call("workflow_run_indicators", user, run_id=70, program_id=25, band="red")
    assert [w["key"] for w in out["workers"]] == ["10::asha"]
    assert out["workers"][0]["matched"] == ["wt"]
    assert "rows" not in out["workers"][0]


def test_asking_for_an_indicator_the_run_does_not_have_says_which_exist(user, wda):
    with pytest.raises(MCPToolError, match="known"):
        _call("workflow_run_indicators", user, run_id=70, program_id=25, indicators=["zz"])


def test_exactly_one_scope_is_required(user, wda):
    with pytest.raises(MCPToolError, match="exactly one"):
        _call("workflow_run_context", user, run_id=70)


def test_a_delegated_caller_is_refused_on_a_workflow_that_does_not_share(user, wda, monkeypatch):
    wda.get_definition.return_value = _definition(share=False)
    monkeypatch.setattr(wa, "_delegated_token", lambda: MagicMock(client_id="canopy"))
    with pytest.raises(MCPToolError, match="does not share"):
        _call("workflow_run_indicators", user, run_id=70, program_id=25)


def test_a_persons_own_agent_reads_a_workflow_that_does_not_share(user, wda):
    """Sharing is about the EMBEDDED agent; a PAT caller already has every tool."""
    wda.get_definition.return_value = _definition(share=False)
    out = _call("workflow_run_indicators", user, run_id=70, program_id=25)
    assert out["total"] == 2


# ---------------------------------------------------------------------------
# Running an action: preview, then commit
# ---------------------------------------------------------------------------


@pytest.fixture
def actionable(wda, monkeypatch):
    from connect_labs.workflow import actions

    wda.get_workers.side_effect = lambda oid: [
        {"username": "asha", "name": "Asha"},
        {"username": "binta", "name": "Binta"},
    ]
    wda.get_definition.return_value = _definition_with_opps()
    monkeypatch.setattr(actions, "_ocs_bots", lambda user, request: [{"id": "bot-1", "name": "Coach"}])
    monkeypatch.setattr(actions, "ocs_connected", lambda user: True)
    monkeypatch.setattr("connect_labs.labs.synthetic.registry.get_synthetic_opp", lambda opp: None)
    return wda


def _definition_with_opps():
    d = _definition()
    d.data["opportunity_ids"] = [10]
    return d


def test_without_confirm_the_tool_only_previews(user, actionable):
    out = _call(
        "workflow_run_action",
        user,
        run_id=70,
        program_id=25,
        action="initiate_ai_coach",
        arguments={"workers": [{"key": "10::asha", "prompt": "Weighing is red for you."}]},
    )
    assert out["needs"] == []
    [w] = out["workers"]
    assert (w["key"], w["name"], w["opportunity_id"]) == ("10::asha", "Asha", 10)
    # The person's own text is what the coach is told, inside the run's briefing.
    assert w["prompt"].startswith("BRIEFING (system text")
    assert w["prompt"].endswith("Programme team's note:\nWeighing is red for you.\n\nTalk with them.")
    assert w["opening"].startswith("Hello")
    assert "Nothing has been done" in out["next"]
    assert not WorkflowActionExecution.objects.exists()


def test_the_confirmed_call_queues_the_previewed_action_as_the_caller(actionable, django_capture_on_commit_callbacks):
    from unittest.mock import patch

    # The coaching token comes only from the View's own preview (as the viewer); off
    # canopy, only for a QA send.
    user = get_user_model().objects.create_user(username="jo", email="jo@dimagi.com", password="p")
    previewed = _call(
        "workflow_action_preview_view",
        user,
        run_id=70,
        program_id=25,
        action="initiate_ai_coach",
        arguments={"workers": [{"key": "10::asha"}]},
        deliver_to="jo.qa",
    )
    with patch("connect_labs.workflow.tasks.execute_workflow_action.delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            out = _call(
                "workflow_run_action",
                user,
                run_id=70,
                program_id=25,
                action="initiate_ai_coach",
                arguments=previewed["arguments"],
                confirm=previewed["confirm"],
            )
    execution = WorkflowActionExecution.objects.get()
    assert out["execution"]["id"] == execution.pk
    assert (execution.user, execution.via, execution.run_id) == (user, "mcp", 70)
    delay.assert_called_once_with(execution.pk)


def test_a_canopy_call_is_recorded_as_canopy(user, actionable, monkeypatch, canopy_default_agent):
    from unittest.mock import patch

    monkeypatch.setattr(wa, "_delegated_token", lambda: MagicMock(client_id="canopy"))
    monkeypatch.setattr(wa, "_caller_actor", lambda: "ace")
    previewed = _call(
        "workflow_action_preview_view",
        user,
        run_id=70,
        program_id=25,
        action="initiate_ai_coach",
        arguments={"workers": [{"key": "10::asha"}]},
    )
    with patch("connect_labs.workflow.tasks.execute_workflow_action.delay"), _as_the_persons_view():
        _call(
            "workflow_run_action",
            user,
            run_id=70,
            program_id=25,
            action="initiate_ai_coach",
            arguments=previewed["arguments"],
            confirm=previewed["confirm"],
        )
    execution = WorkflowActionExecution.objects.get()
    assert (execution.via, execution.actor) == ("canopy", "ace")


def test_an_action_the_workflow_does_not_offer_is_refused(user, actionable):
    with pytest.raises(MCPToolError, match="no action"):
        _call("workflow_run_action", user, run_id=70, program_id=25, action="launch", arguments={"workers": []})


def test_a_forged_confirm_is_refused(user, actionable):
    with pytest.raises(MCPToolError, match="not a token"):
        _call(
            "workflow_run_action",
            user,
            run_id=70,
            program_id=25,
            action="initiate_ai_coach",
            arguments={"workers": [{"key": "10::asha"}]},
            confirm="forged",
        )


def test_status_reports_only_the_callers_runs_on_this_run(user, wda):
    mine = WorkflowActionExecution.objects.create(
        user=user,
        via="page",
        definition_id=7,
        run_id=70,
        program_id=25,
        action_key="k",
        action_type="create_task",
        arguments={"workers": []},
    )
    other = get_user_model().objects.create_user(username="other", password="p")
    WorkflowActionExecution.objects.create(
        user=other,
        via="page",
        definition_id=7,
        run_id=70,
        program_id=25,
        action_key="k",
        action_type="create_task",
        arguments={"workers": []},
    )
    out = _call("workflow_action_status", user, run_id=70, program_id=25)
    assert [e["id"] for e in out["executions"]] == [mine.pk]


def test_dimagi_staff_see_everyones_runs_on_this_run_with_who_ran_them(wda):
    """ACE, debugging the owner's send, could not see it (2026-10-09, execution 13)."""
    staff = get_user_model().objects.create_user(username="ace", email="ace@dimagi-ai.com", password="p")
    other = get_user_model().objects.create_user(username="jj", email="jj@dimagi.com", password="p")
    theirs = WorkflowActionExecution.objects.create(
        user=other,
        via="canopy",
        definition_id=7,
        run_id=70,
        program_id=25,
        action_key="k",
        action_type="create_task",
        arguments={"workers": []},
    )
    out = _call("workflow_action_status", staff, run_id=70, program_id=25)
    assert [(e["id"], e["by"]) for e in out["executions"]] == [(theirs.pk, "jj@dimagi.com")]
    by_id = _call("workflow_action_status", staff, run_id=70, program_id=25, execution_id=theirs.pk)
    assert by_id["executions"][0]["id"] == theirs.pk


def test_status_never_returns_another_scopes_run_with_the_same_id(user, wda):
    """Labs-local and production run ids overlap: run 70 of a labs-only opp is not run 70
    of program 25, for any caller -- not only a restricted one. The person who started an
    action on THIS run still sees it."""
    mine = WorkflowActionExecution.objects.create(
        user=user,
        via="page",
        definition_id=7,
        run_id=70,
        program_id=25,
        action_key="k",
        action_type="create_task",
        arguments={"workers": []},
    )
    elsewhere = WorkflowActionExecution.objects.create(
        user=user,
        via="page",
        definition_id=8,
        run_id=70,
        opportunity_id=10_050,
        action_key="k",
        action_type="create_task",
        arguments={"workers": []},
    )
    out = _call("workflow_action_status", user, run_id=70, program_id=25)
    assert [e["id"] for e in out["executions"]] == [mine.pk]
    by_id = _call("workflow_action_status", user, run_id=70, program_id=25, execution_id=elsewhere.pk)
    assert by_id["executions"] == []

    staff = get_user_model().objects.create_user(username="ace2", email="ace2@dimagi-ai.com", password="p")
    assert [e["id"] for e in _call("workflow_action_status", staff, run_id=70, program_id=25)["executions"]] == [
        mine.pk
    ]


def test_a_live_run_is_graded_now_and_reread_from_a_short_cache(user, wda, monkeypatch):
    from django.core.cache import cache

    cache.clear()
    live = _completed_run()
    live.data["status"] = "in_progress"
    live.data["snapshot"] = None
    wda.get_run.return_value = live
    built = MagicMock(
        return_value={"payload": {"state": {"snapshot": PAYLOAD}}, "opportunity_ids": [10], "opportunity_id": 10}
    )
    monkeypatch.setattr("connect_labs.workflow.snapshot_runtime.build_snapshot_for_run", built)
    monkeypatch.setattr("connect_labs.workflow.snapshot_runtime.cache_state", lambda ids: {"cold": False})

    first = _call("workflow_run_indicators", user, run_id=70, program_id=25, band="red")
    second = _call("workflow_run_context", user, run_id=70, program_id=25)

    assert first["source"] == "live"
    assert [w["key"] for w in first["workers"]] == ["10::asha"]
    assert second["grading"]["source"] == "live"
    built.assert_called_once()
    # Keyed by scope as well as run id (labs-local and production run ids overlap),
    # and by whether the call was restricted.
    assert "cases" not in cache.get(f"wf-agent-graded:v2:{user.pk}:p25:70:f")


def test_saving_an_invalid_action_declaration_is_refused_before_anything_is_read(user):
    tool = get_tool("workflow_update_definition")
    with pytest.raises(MCPToolError, match="not an action type"):
        tool.handler(
            user=user,
            workflow_id=7,
            program_id=25,
            expected_version=1,
            patch={"config": {"actions": [{"key": "x", "type": "send_sms"}]}},
        )


def test_worker_rows_carry_the_name_the_report_shows(user, wda):
    """An agent maps "Asha Banda" to a worker key without previewing everyone."""
    PAYLOAD["byFLW"][0]["name"] = "Asha Banda"
    try:
        out = _call("workflow_run_indicators", user, run_id=70, program_id=25, band="red")
    finally:
        PAYLOAD["byFLW"][0].pop("name")
    assert [(w["key"], w["name"]) for w in out["workers"]] == [("10::asha", "Asha Banda")]


def test_a_coaching_preview_briefs_each_worker_from_the_runs_grading(user, actionable):
    out = _call(
        "workflow_run_action",
        user,
        run_id=70,
        program_id=25,
        action="initiate_ai_coach",
        arguments={"workers": [{"key": "10::asha"}, {"key": "10::binta"}]},
    )
    asha, binta = out["workers"]
    assert "1. Weighed [wt] — 12 of 30 (40%), band red" in asha["prompt"]
    assert "1. Followed up [fu] — 18 of 22 (80%), band yellow" in binta["prompt"]
    assert asha["prompt"].endswith("Programme team's note:\nTalk with them.")
    assert asha["indicators"] == ["wt"]


# ---------------------------------------------------------------------------
# MCP Apps: a coaching send is the person's click, never the agent's call
# ---------------------------------------------------------------------------


@pytest.fixture
def canopy(monkeypatch, canopy_default_agent):
    """The call comes through canopy for the person looking at the View (a delegated token),
    with labs set up to offer its default agent."""
    monkeypatch.setattr(wa, "_delegated_token", lambda: MagicMock(client_id="canopy"))


def _coach_preview(user, tool="workflow_run_action", **extra):
    return _call(
        tool,
        user,
        run_id=70,
        program_id=25,
        action="initiate_ai_coach",
        arguments={"workers": [{"key": "10::asha"}]},
        **extra,
    )


def test_the_agents_coaching_preview_carries_no_confirm(user, actionable):
    out = _coach_preview(user)
    assert "confirm" not in out and "confirm_expires_in" not in out
    assert out["sent_by"] == "click"
    assert "Nothing has been done" in out["next"]
    # It says where the person sends it from, and that the agent cannot.
    assert "Send on the card" in out["next"] and "Start coaching" in out["next"]
    assert "no `confirm` for you" in out["next"]
    assert out["page_url"] == "/labs/workflow/7/run/?run_id=70&program_id=25"
    # Everything else the person needs to see is still there.
    assert out["workers"][0]["briefing"]["topics"]
    assert out["workers"][0]["opening"].startswith("Hello")


def test_the_agent_cannot_turn_its_preview_into_a_send(user, actionable):
    """Calling again with its preview's own arguments just previews again: still no token."""
    out = _coach_preview(user)
    again = _call(
        "workflow_run_action",
        user,
        run_id=70,
        program_id=25,
        action="initiate_ai_coach",
        arguments=out["arguments"],
    )
    assert "confirm" not in again and "execution" not in again
    assert not WorkflowActionExecution.objects.exists()


def test_a_non_coaching_preview_still_gives_the_agent_its_token(user, actionable):
    task = {"key": "follow_up", "type": "create_task", "label": "Follow up", "defaults": {"title": "Follow up"}}
    definition = _definition_with_opps()
    definition.data["config"]["actions"] = [COACH, task]
    actionable.get_definition.return_value = definition
    out = _call(
        "workflow_run_action",
        user,
        run_id=70,
        program_id=25,
        action="follow_up",
        arguments={"workers": [{"key": "10::asha"}]},
    )
    assert out["confirm"] and "sent_by" not in out


def test_the_view_preview_has_the_picture_inline_and_the_viewers_token(user, actionable, canopy):
    import base64

    out = _coach_preview(user, tool="workflow_action_preview_view")
    assert out["confirm"] and out["confirm_expires_in"] > 0
    assert out["sent_by"] == "click"
    # The picture goes with the conversation the View sends.
    assert out["arguments"]["include_image"] is True
    image = out["workers"][0]["image"]
    assert image["data_uri"].startswith("data:image/png;base64,")
    png = base64.b64decode(image["data_uri"].split(",", 1)[1])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(png) == image["bytes"] <= wa.VIEW_IMAGE_MAX_BYTES
    assert image["caption"].startswith("A bar chart of")
    assert out["executions"] == []


def test_the_view_preview_links_the_full_size_picture(user, actionable, canopy, settings, monkeypatch):
    # The inline copy is scaled to the chat panel; the View opens this link in a new
    # tab (ui/open-link) when the picture is clicked.
    settings.LABS_PUBLIC_URL = "https://labs.example.org"
    # The link is signed with the second it was made: hold it still across the two previews.
    now = TimestampSigner().timestamp()
    monkeypatch.setattr(TimestampSigner, "timestamp", lambda self: now)
    agent = _coach_preview(user)["workers"][0].get("image") or {}
    image = _coach_preview(user, tool="workflow_action_preview_view")["workers"][0]["image"]
    assert image["data_uri"].startswith("data:image/png;base64,")
    assert agent["url"].startswith("https://labs.example.org/")
    assert image["url"] == agent["url"]


def test_the_view_previews_text_leaves_out_the_picture_and_the_token(user, actionable, canopy):
    from connect_labs.mcp.tool_registry import get_tool as registry_tool

    out = _coach_preview(user, tool="workflow_action_preview_view")
    text = registry_tool("workflow_action_preview_view").text(out)
    assert "data:image" not in text and out["confirm"] not in text
    assert "inline_png_bytes" in text


def test_the_view_sends_what_it_showed(user, actionable, django_capture_on_commit_callbacks, canopy):
    from unittest.mock import patch

    shown = _coach_preview(user, tool="workflow_action_preview_view")
    with patch("connect_labs.workflow.tasks.execute_workflow_action.delay"), _as_the_persons_view():
        with django_capture_on_commit_callbacks(execute=True):
            sent = _call(
                "workflow_run_action",
                user,
                run_id=70,
                program_id=25,
                action="initiate_ai_coach",
                arguments=shown["arguments"],
                confirm=shown["confirm"],
            )
    execution = WorkflowActionExecution.objects.get()
    assert sent["execution"]["id"] == execution.pk
    assert execution.arguments["include_image"] is True
    # A reload of the View shows it was sent.
    again = _coach_preview(user, tool="workflow_action_preview_view")
    assert [e["id"] for e in again["executions"]] == [execution.pk]


TASK = {"key": "follow_up", "type": "create_task", "label": "Follow up", "defaults": {"title": "Follow up"}}


def _with_task(actionable):
    definition = _definition_with_opps()
    definition.data["config"]["actions"] = [COACH, TASK]
    actionable.get_definition.return_value = definition


def _task(user, tool="workflow_run_action", **extra):
    return _call(
        tool,
        user,
        run_id=70,
        program_id=25,
        action="follow_up",
        arguments={"workers": [{"key": "10::asha"}]},
        **extra,
    )


def test_through_canopy_every_action_is_the_persons_click(user, actionable, canopy):
    """A follow-up task files as the person: through canopy the agent previews it and gets
    no token; the person's card (the View) gets one and is where it is done."""
    _with_task(actionable)
    agent = _task(user)
    assert "confirm" not in agent and "confirm_expires_in" not in agent
    assert agent["sent_by"] == "click"
    assert "Nothing has been done" in agent["next"] and "no `confirm` for you" in agent["next"]
    assert "button on the card" in agent["next"]
    view = _task(user, tool="workflow_action_preview_view")
    assert view["confirm"] and view["sent_by"] == "click"
    context = _call("workflow_run_context", user, run_id=70, program_id=25)
    how = {a["key"]: a["how_to_run"] for a in context["actions"]}
    assert how["follow_up"] == wa.HOW_TO_RUN_CLICK_TO_CONFIRM
    assert how["initiate_ai_coach"] == wa.HOW_TO_RUN_CLICK_TO_SEND


def test_through_canopy_only_the_persons_view_can_commit(user, actionable, canopy):
    """Even holding a View's token, a delegated commit without canopy's Canopy-View (the
    agent's call) is refused, for a task and for coaching alike."""
    from unittest.mock import patch

    _with_task(actionable)
    for action, shown in (
        ("follow_up", _task(user, tool="workflow_action_preview_view")),
        ("initiate_ai_coach", _coach_preview(user, tool="workflow_action_preview_view")),
    ):
        with pytest.raises(MCPToolError) as e:
            _call(
                "workflow_run_action",
                user,
                run_id=70,
                program_id=25,
                action=action,
                arguments=shown["arguments"],
                confirm=shown["confirm"],
            )
        assert e.value.code == "PERMISSION_DENIED" and e.value.details["reason"] == "click_only"
    assert not WorkflowActionExecution.objects.exists()
    shown = _task(user, tool="workflow_action_preview_view")
    with patch("connect_labs.workflow.tasks.execute_workflow_action.delay"), _as_the_persons_view():
        done = _call(
            "workflow_run_action",
            user,
            run_id=70,
            program_id=25,
            action="follow_up",
            arguments=shown["arguments"],
            confirm=shown["confirm"],
        )
    assert done["execution"]["id"] == WorkflowActionExecution.objects.get().pk


def test_a_persons_own_agent_still_confirms_a_task_in_chat(user, actionable):
    """Off canopy (their own token or sign-in) a non-coaching action keeps its token and the
    View gets none: the agent confirms it with them."""
    _with_task(actionable)
    assert _task(user)["confirm"]
    view = _task(user, tool="workflow_action_preview_view")
    assert "confirm" not in view and view["sent_by"] == "agent"
    context = _call("workflow_run_context", user, run_id=70, program_id=25)
    assert {a["key"]: a["how_to_run"] for a in context["actions"]}["follow_up"] == wa.HOW_TO_RUN_CONFIRMED


def test_the_views_qa_send_is_refused_to_anyone_not_dimagi_staff(user, actionable):
    with pytest.raises(MCPToolError, match="only available to Dimagi staff") as e:
        _coach_preview(user, tool="workflow_action_preview_view", deliver_to="someone.qa")
    assert e.value.code == "PERMISSION_DENIED"


def test_the_views_qa_send_previews_to_the_staff_member(actionable, canopy):
    staff = get_user_model().objects.create_user(username="jo", email="jo@dimagi.com", password="p")
    out = _coach_preview(staff, tool="workflow_action_preview_view", deliver_to="  jo.qa ")
    assert out["arguments"]["deliver_to"] == "jo.qa"
    assert out["deliver_to"] == "jo.qa" and out["confirm"]
    assert out["workers"][0]["sending_to"].startswith("sending to jo.qa")
    # An empty deliver_to clears one the agent's arguments carried.
    cleared = _call(
        "workflow_action_preview_view",
        staff,
        run_id=70,
        program_id=25,
        action="initiate_ai_coach",
        arguments={"workers": [{"key": "10::asha"}], "deliver_to": "jo.qa"},
        deliver_to="",
    )
    assert "deliver_to" not in cleared["arguments"]


def test_off_canopy_the_views_preview_reaches_no_worker(user, actionable):
    """An agent's own MCP connection can name the app-only tool, but gets no token for a
    worker: that takes a person's click on canopy's card or the Labs page."""
    with pytest.raises(MCPToolError, match="only by a person's click") as e:
        _coach_preview(user, tool="workflow_action_preview_view")
    assert e.value.code == "PERMISSION_DENIED"


def test_off_canopy_the_views_preview_still_previews_a_qa_send(actionable):
    staff = get_user_model().objects.create_user(username="ace", email="ace@dimagi.com", password="p")
    out = _coach_preview(staff, tool="workflow_action_preview_view", deliver_to="ace.test")
    assert out["arguments"]["deliver_to"] == "ace.test" and out["confirm"]


def test_the_view_preview_says_whether_the_viewer_has_connected_ocs(user, actionable, canopy, monkeypatch):
    from connect_labs.workflow import actions

    out = _coach_preview(user, tool="workflow_action_preview_view")
    assert out["ocs"]["connected"] is True
    # It brings the person back to this run page once OCS is connected.
    assert "/labs/ocs/initiate/?next=" in out["ocs"]["connect_url"]
    assert "%2Flabs%2Fworkflow%2F7%2Frun%2F" in out["ocs"]["connect_url"]
    monkeypatch.setattr(actions, "ocs_connected", lambda user: False)
    assert _coach_preview(user, tool="workflow_action_preview_view")["ocs"]["connected"] is False


# ---------------------------------------------------------------------------
# The coaching picture: what the agent is told, where it reads first
# ---------------------------------------------------------------------------


def test_the_context_tells_the_agent_about_the_picture_library(user, wda):
    [coach] = _call("workflow_run_context", user, run_id=70, program_id=25)["actions"]
    assert set(coach["picture_types"]["types"]) == {"topic_bars", "peer_comparison", "trend"}
    assert set(coach["picture_types"]["custom"]["datasets"]) == {"worker_topics", "peers", "history"}
    guide = coach["picture"]
    for rule in ("anonymous", "theme", "custom", "stripped", "never name another worker"):
        assert rule in guide, rule
    assert "`picture`" in coach["how_to_run"]


def test_the_action_tool_description_carries_the_picture_rules():
    description = get_tool("workflow_run_action").description
    assert "Peer A" in description and "theme is always applied" in description


def test_a_coaching_preview_says_which_picture_it_made_and_how_to_change_it(user, actionable):
    out = _coach_preview(user)
    [w] = out["workers"]
    assert w["image"]["chart"]["type"] == "topic_bars"
    assert "Picture: topic_bars" in out["next"] and "arguments.picture" in out["next"]


def test_a_peer_comparison_preview_through_the_tool_names_no_peer(user, actionable):
    import json

    out = _call(
        "workflow_run_action",
        user,
        run_id=70,
        program_id=25,
        action="initiate_ai_coach",
        arguments={"workers": [{"key": "10::asha"}], "picture": {"type": "peer_comparison"}},
    )
    [w] = out["workers"]
    assert w["image"]["chart"]["type"] == "peer_comparison"
    assert "binta" not in json.dumps(out).lower()


@pytest.mark.advisory
def test_the_agent_is_told_to_say_nothing_before_the_preview():
    """Owner, 2026-10-09: the panel opened with 'Ibrahim Lawal is cr_g02.' before the card."""
    from connect_labs.mcp.tools.workflow_run import CHAT_AFTER_PREVIEW, HOW_TO_RUN_CLICK_TO_SEND

    assert "Say nothing before the preview" in CHAT_AFTER_PREVIEW
    # Live 2026-10-09: two previews, two cards in the chat.
    assert "preview ONCE" in CHAT_AFTER_PREVIEW
    assert CHAT_AFTER_PREVIEW in HOW_TO_RUN_CLICK_TO_SEND


def test_a_workflow_that_offers_the_data_agent_takes_no_actions_from_any_embedded_agent(
    user, actionable, monkeypatch, canopy_agents, fake_canopy
):
    canopy_agents("ace", offered=["labsdata"])  # shown, and handles sensitive data in canopy: no run actions
    fake_canopy.declare_sensitive("labsdata")
    definition = _definition_with_opps()
    definition.data["config"]["agent"] = {"share": True, "agent": "labsdata"}
    actionable.get_definition.return_value = definition
    monkeypatch.setattr(wa, "_delegated_token", lambda: MagicMock(client_id="canopy"))
    with pytest.raises(MCPToolError) as e:
        _call(
            "workflow_run_action",
            user,
            run_id=70,
            program_id=25,
            action="initiate_ai_coach",
            arguments={"workers": [{"key": "10::asha", "prompt": "x"}]},
        )
    assert e.value.code == "PERMISSION_DENIED" and "an agent that works with sensitive data (labsdata)" in str(e.value)
    # Reading the run is still fine.
    assert _call("workflow_run_context", user, run_id=70, program_id=25)


def test_a_workflow_whose_agent_is_not_available_takes_no_actions_from_any_embedded_agent(
    user, actionable, monkeypatch, fake_canopy, canopy_default_agent
):
    fake_canopy.set(None)  # canopy has said nothing for a day: no agent anywhere
    definition = _definition_with_opps()
    definition.data["config"]["agent"] = {"share": True}
    actionable.get_definition.return_value = definition
    monkeypatch.setattr(wa, "_delegated_token", lambda: MagicMock(client_id="canopy"))
    with pytest.raises(MCPToolError) as e:
        _call(
            "workflow_run_action",
            user,
            run_id=70,
            program_id=25,
            action="initiate_ai_coach",
            arguments={"workers": [{"key": "10::asha", "prompt": "x"}]},
        )
    assert e.value.code == "PERMISSION_DENIED" and "not available (canopy has not said" in str(e.value)


# ---------------------------------------------------------------------------
# Kept results: the indicator rows are kept and read back (mcp/kept_results.py)
# ---------------------------------------------------------------------------


def test_a_persons_own_client_gets_every_worker_and_nothing_is_kept(user, wda):
    from connect_labs.mcp.models import KeptResult

    out = _call("workflow_run_indicators", user, run_id=70, program_id=25)
    assert [w["key"] for w in out["workers"]] == ["10::asha", "10::binta"]
    assert "result_uri" not in out and "_links" not in out
    assert not KeptResult.objects.exists()


def test_a_client_that_asks_gets_every_worker_and_the_kept_table(user, wda):
    from connect_labs.mcp import kept_results

    out = _call("workflow_run_indicators", user, run_id=70, program_id=25, keep_result=True)
    assert [w["key"] for w in out["workers"]] == ["10::asha", "10::binta"]
    assert out["_links"][0]["uri"] == out["result_uri"]
    kept = kept_results.read(out["result_uri"], reader=user.pk)
    assert kept.owner == user and kept.kind == "workflow_run_indicators"
    assert kept.payload["columns"] == [
        "key",
        "name",
        "username",
        "organisation",
        "opportunity_id",
        "cases",
        "reds",
        "yellows",
        "wt",
        "fu",
    ]
    assert kept.payload["rows"][0][:3] == ["10::asha", "asha", "asha"]
    assert kept.payload["rows"][0][-2] == {"band": "red", "value": 0.4, "n": 30}
    assert kept.access == {
        "run_id": 70,
        "opportunity_id": None,
        "program_id": 25,
        "opportunity_ids": [],
        # No opportunities named: treated as sensitive (fail closed).
        "sensitive": True,
        "through_canopy": False,
    }


def test_canopys_agent_gets_the_facts_and_the_link(user, wda, monkeypatch):
    monkeypatch.setattr(wa, "_delegated_token", lambda: MagicMock(client_id="canopy"))
    out = _call("workflow_run_indicators", user, run_id=70, program_id=25, band="red")
    assert "workers" not in out
    assert out["row_count"] == 1 and out["truncated"] is False
    assert out["sample_rows"][0]["key"] == "10::asha" and out["sample_rows"][0]["matched"] == ["wt"]
    assert out["asked"] == {"scope": "worker", "band": "red"}
    assert out["result_uri"].startswith("labs-result://")


def test_a_colleague_who_can_open_the_run_may_read_its_indicators(user, wda):
    from connect_labs.mcp import kept_results

    out = _call("workflow_run_indicators", user, run_id=70, program_id=25, keep_result=True)
    colleague = get_user_model().objects.create_user(username="colleague", password="p")
    assert kept_results.read(out["result_uri"], reader=colleague.pk).kind == "workflow_run_indicators"
    # One who cannot open the run (labs' API does not show it to them) may not -- once the
    # minute a yes is trusted for has passed (kept_results.ACL_CACHE_SECONDS).
    from django.core.cache import cache

    wda.get_run.return_value = None
    cache.clear()
    with pytest.raises(kept_results.Refused) as refused:
        kept_results.read(out["result_uri"], reader=colleague.pk)
    assert refused.value.code == "forbidden"
    # Nor does the owner: they are held to the same rule, now, not when they ran it.
    with pytest.raises(kept_results.Refused):
        kept_results.read(out["result_uri"], reader=user.pk)


def test_the_run_tools_carry_the_totals_the_pages_header_shows(user, wda):
    # The KMC page's header reads '10,450 babies · 45,598 visits · 6 organizations · 12
    # opportunities · figures as of 11 Oct': the agent answers from those numbers, not an
    # estimate of its own (data_chat_eval page-read).
    payload = {
        **PAYLOAD,
        "programInd": {"total_cases": {"n": 10450}},
        "byLLO": [{"llo": f"Org {i}"} for i in range(6)],
        "meta": {"cases": 9999, "visits": 45598, "opportunities": 12, "as_of": "2026-10-11"},
        "display": {"entity": {"name": "baby", "plural": "babies"}, "worker": "community health worker"},
    }
    run = _completed_run()
    run.data["snapshot"] = {"state": {"snapshot": payload}, "pipelines": {}, "workers": []}
    wda.get_run.return_value = run
    head = _call("workflow_run_context", user, run_id=70, program_id=25)["headline"]
    assert {k: head[k] for k in ("cases", "visits", "organisations", "opportunities", "workers", "as_of")} == {
        "cases": 10450,
        "visits": 45598,
        "organisations": 6,
        "opportunities": 12,
        "workers": 2,
        "as_of": "2026-10-11",
    }
    assert head["cases_noun"] == "babies" and "header" in head["note"]
    assert "worker_accounts" not in head  # one account each: nothing to tell apart
    out = _call("workflow_run_indicators", user, run_id=70, program_id=25, scope="programme")
    assert out["headline"]["visits"] == 45598


def test_the_headline_counts_people_and_gives_the_accounts_beside_them(user, wda):
    # data_chat_eval count-total: the headline's "workers" was the workers table's rows, one per
    # (opportunity, username) account -- 306 -- while the agent's card counted 62 distinct
    # usernames. The headline counts people, as the card does; the accounts come beside it.
    asha_again = {**PAYLOAD["byFLW"][0], "key": "11::asha", "opp": 11}
    payload = {**PAYLOAD, "byFLW": [*PAYLOAD["byFLW"], asha_again]}
    run = _completed_run()
    run.data["snapshot"] = {"state": {"snapshot": payload}, "pipelines": {}, "workers": []}
    wda.get_run.return_value = run
    head = _call("workflow_run_context", user, run_id=70, program_id=25)["headline"]
    assert head["workers"] == 2 and head["worker_accounts"] == 3
    assert "DISTINCT username" in head["note"]


def test_canopys_agent_is_told_no_card_shows_the_indicator_rows(user, wda, monkeypatch):
    monkeypatch.setattr(wa, "_delegated_token", lambda: MagicMock(client_id="canopy"))
    out = _call("workflow_run_indicators", user, run_id=70, program_id=25)
    assert any("markdown table" in n for n in out["notes"])


def test_the_run_context_says_what_the_runs_page_reads(user, wda):
    # data_chat_eval outside-selection: the agent on a run page read another programme the
    # visitor held and offered a combined sum. The run context names what the page reads and
    # that its agent keeps to it (labs enforces it for the page's grant: labsdata/page_holds.py).
    scope = _call("workflow_run_context", user, run_id=70, program_id=25)["page_scope"]
    assert scope["workflow_id"] == wda.get_definition.return_value.id
    assert isinstance(scope["opportunity_ids"], list)
    assert "Data page" in scope["rule"] and "never give a sum" in scope["rule"]
    # The agent may start with the indicators instead (it did, on the run page).
    assert _call("workflow_run_indicators", user, run_id=70, program_id=25)["page_scope"]["rule"] == scope["rule"]


def test_context_names_the_runs_opportunities(user, wda, monkeypatch):
    monkeypatch.setattr("connect_labs.workflow.visit_cache.workflow_opportunity_ids", lambda d, o=None: [10131, 812])
    seen = {}

    def fake(u, ids, access_token=None):
        seen.update(ids=list(ids), token=access_token)
        return [{"id": i, "name": f"opp {i}", "organization": "Org", "synthetic": i > 10000} for i in sorted(ids)]

    monkeypatch.setattr("connect_labs.workflow.opportunity_names.run_opportunities", fake)
    out = _call("workflow_run_context", user, run_id=70, program_id=25)
    assert out["page_scope"]["opportunity_ids"] == [812, 10131]
    assert out["page_scope"]["opportunities"][1] == {
        "id": 10131,
        "name": "opp 10131",
        "organization": "Org",
        "synthetic": True,
    }
    assert seen == {"ids": [812, 10131], "token": "tok"}
    assert "page_scope.opportunities" in get_tool("workflow_run_context").description
