"""The ``send_push_notification`` action: a one-way push notification sent through Connect."""

from unittest.mock import patch

import httpx
import pytest
from django.core.cache import cache

from connect_labs.workflow import actions, connect_messages
from connect_labs.workflow.actions import ActionError, commit, preview
from connect_labs.workflow.models import WorkflowActionExecution
from connect_labs.workflow.tests.test_actions import RUN, _definition, _wda, user  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db

OPP10 = "2f1c6a52-4c9e-4bfb-9a43-0a3f2d1e5b77"
OTHER = "8b7e0c1d-1111-4222-8333-944455566677"
PUSH = {
    "key": "push",
    "type": "send_push_notification",
    "label": "Send push notification",
    "defaults": {"opportunity_uuids": {"10": OPP10}},
}
TEXT = {"message_title": "Photo check", "message": "Please retake the photo."}


@pytest.fixture(autouse=True)
def _real_opps(monkeypatch):
    monkeypatch.setattr("connect_labs.labs.synthetic.registry.get_synthetic_opp", lambda opp: None)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No test may reach Connect."""

    def refuse(*a, **kw):
        raise AssertionError("a test tried to reach Connect")

    monkeypatch.setattr(httpx, "post", refuse)
    monkeypatch.setattr(httpx, "get", refuse)


def _preview(user, action=PUSH, **arguments):  # noqa: F811
    return preview(user, wda=_wda(), run=RUN, definition=_definition(action), key="push", arguments=arguments)


def _commit(user, out, **changed):  # noqa: F811
    with patch("connect_labs.workflow.tasks.execute_workflow_action.delay"):
        return commit(
            user,
            wda=_wda(),
            run=RUN,
            definition=_definition(PUSH),
            key="push",
            arguments={**out["arguments"], **changed},
            confirm=out["confirm"],
            via="page",
        )


def test_the_preview_shows_who_and_the_exact_text(user):  # noqa: F811
    out = _preview(user, workers=[{"key": "10::a10"}, {"key": "10::b10"}], **TEXT)
    assert out["needs"] == [] and out["confirm"]
    assert out["summary"] == "Send push notification for 2 workers"
    assert [w["name"] for w in out["workers"]] == ["Asha 10", "Binta 10"]
    assert {w["prompt"] for w in out["workers"]} == {"Photo check\nPlease retake the photo."}


def test_a_blank_title_is_shown_as_connect_will_show_it_not_as_the_button_label(user):  # noqa: F811
    out = _preview(user, workers=[{"key": "10::a10"}], message="  Hello  ")
    assert out["workers"][0]["prompt"] == "Notification from Connect\nHello"
    assert out["arguments"]["message_title"] == "" and "title" not in out["arguments"]


@pytest.mark.parametrize("message", ["", "   \n "])
def test_an_empty_message_is_refused(user, message):  # noqa: F811
    with pytest.raises(ActionError, match="write the message"):
        _preview(user, workers=[{"key": "10::a10"}], message=message)


def test_a_worker_on_an_opportunity_without_a_uuid_is_refused(user):  # noqa: F811
    with pytest.raises(ActionError, match="not set up for opportunity 11"):
        _preview(user, workers=[{"key": "10::a10"}, {"key": "11::a11"}], **TEXT)


def test_the_caller_cannot_point_it_at_another_opportunity(user):  # noqa: F811
    with pytest.raises(ActionError, match="not by the caller"):
        _preview(user, workers=[{"key": "10::a10"}], opportunity_uuids={"10": OTHER}, **TEXT)


def test_someone_not_on_the_report_is_refused(user):  # noqa: F811
    with pytest.raises(ActionError, match="not workers on this run"):
        _preview(user, workers=[{"key": "10::stranger"}], **TEXT)


def test_what_was_previewed_is_what_is_committed(user):  # noqa: F811
    out = _preview(user, workers=[{"key": "10::a10"}], **TEXT)
    execution = _commit(user, out)
    assert execution.action_type == "send_push_notification"
    assert execution.arguments["message"] == TEXT["message"]


def test_changed_text_or_a_second_confirm_is_refused(user):  # noqa: F811
    out = _preview(user, workers=[{"key": "10::a10"}], **TEXT)
    with pytest.raises(ActionError) as e:
        _commit(user, out, message="Something else")
    assert e.value.code == "confirm_mismatch"
    _commit(user, out)
    with pytest.raises(ActionError) as e:
        _commit(user, out)
    assert e.value.code == "confirm_used"


def test_the_declaration_is_checked():
    assert actions.declaration_problems([PUSH]) == []
    assert actions.declaration_problems([{**PUSH, "defaults": {"opportunity_uuids": {"10": "765"}}}])
    assert actions.declaration_problems([{**PUSH, "defaults": {"opportunity_uuids": {"opp": OPP10}}}])


@pytest.fixture(autouse=True)
def _no_claims_left_over():
    cache.clear()


def _execution(user, *names):  # noqa: F811
    return WorkflowActionExecution.objects.create(
        user=user,
        via="page",
        definition_id=7,
        run_id=70,
        program_id=25,
        action_key="push",
        action_type="send_push_notification",
        arguments={
            "workers": [{"key": f"10::{n}"} for n in names or ("a10",)],
            "opportunity_uuids": {"10": OPP10},
            **TEXT,
        },
    )


def _run(execution, send=lambda **kw: None):
    calls = []

    def fake(token, uuid, **kw):
        calls.append({"token": token, "uuid": uuid, **kw})
        return send(**kw)

    with (
        patch("connect_labs.labs.connect_tokens.get_valid_access_token", return_value="ct"),
        patch("connect_labs.tasks.data_access.TaskDataAccess") as tda,
        patch.object(connect_messages, "send_push_notification", side_effect=fake),
    ):
        actions.execute(execution.pk)
        assert not tda.return_value.create_task.called  # a notification files no Labs task
    execution.refresh_from_db()
    return calls


def _redeliver(execution):
    WorkflowActionExecution.objects.filter(pk=execution.pk).update(status="running")


def test_each_worker_is_sent_the_text_once(user):  # noqa: F811
    execution = _execution(user, "a10", "b10")
    calls = _run(execution)
    assert execution.status == "completed"
    assert calls == [
        {"token": "ct", "uuid": OPP10, "usernames": [n], "title": TEXT["message_title"], "body": TEXT["message"]}
        for n in ("a10", "b10")
    ]
    rec = execution.results["10::a10"]
    assert rec["sent"] is True and rec["message"] == TEXT["message"]
    _redeliver(execution)
    assert _run(execution) == []


def test_one_refusal_leaves_the_others_sent_and_is_not_resent_to_them(user):  # noqa: F811
    execution = _execution(user, "a10", "b10")

    def refuse_a(**kw):
        if kw["usernames"] == ["a10"]:
            raise connect_messages.ConnectMessageError(
                "Connect sent nothing: not on this opportunity", http_status=400
            )

    _run(execution, refuse_a)
    assert execution.status == "completed_with_errors"
    assert execution.results["10::a10"]["error"] == "Connect sent nothing: not on this opportunity"
    assert "sent" not in execution.results["10::a10"] and execution.results["10::b10"]["sent"] is True
    _redeliver(execution)
    assert [c["usernames"] for c in _run(execution)] == [["a10"]]


def test_an_unconfirmed_send_is_never_sent_again(user):  # noqa: F811
    execution = _execution(user)

    def lost(**kw):
        raise connect_messages.ConnectMessageError(connect_messages.MAYBE_SENT, maybe_sent=True)

    _run(execution, lost)
    assert execution.results["10::a10"]["maybe_sent"] is True
    _redeliver(execution)
    assert _run(execution) == []
    rec = execution.results["10::a10"]
    assert rec["status"] == "failed" and rec["maybe_sent"] is True and "may have been sent" in rec["error"]


def test_a_crash_after_the_send_never_sends_a_second_copy(user):  # noqa: F811
    execution = _execution(user, "a10", "b10")

    def killed(**kw):
        raise SystemExit  # the process dies after the request went out, before the result is saved

    with pytest.raises(SystemExit):
        _run(execution, killed)
    execution.refresh_from_db()
    assert execution.status == "running" and execution.results["10::a10"]["maybe_sent"] is True
    assert [c["usernames"] for c in _run(execution)] == [["b10"]]
    assert execution.status == "completed_with_errors"
    assert "may have been sent" in execution.results["10::a10"]["error"]
    assert execution.results["10::b10"]["sent"] is True and "maybe_sent" not in execution.results["10::b10"]


def test_two_overlapping_deliveries_send_once(user):  # noqa: F811
    execution = _execution(user)
    inner = []

    def overlap(**kw):
        # The second delivery starts while the first is still sending, with results read before its marker.
        WorkflowActionExecution.objects.filter(pk=execution.pk).update(results={})
        inner.extend(_run(WorkflowActionExecution.objects.get(pk=execution.pk)))

    assert len(_run(execution, overlap)) == 1 and inner == []
    # A third, whose copy of the results lost the outcome, still learns that it was sent.
    WorkflowActionExecution.objects.filter(pk=execution.pk).update(status="running", results={})
    assert _run(execution) == []
    assert execution.status == "completed" and execution.results["10::a10"]["sent"] is True


def test_nothing_is_sent_while_the_claim_cannot_be_taken(user):  # noqa: F811
    execution = _execution(user)
    with patch.object(cache, "add", return_value=None):  # what a cache that is down answers
        assert _run(execution) == []
    rec = execution.results["10::a10"]
    assert "nothing was sent" in rec["error"] and not rec.get("maybe_sent")


def test_a_preview_says_which_workers_are_on_synthetic_data(user, monkeypatch):  # noqa: F811
    monkeypatch.setattr(actions, "_all_synthetic", lambda args: args["workers"] == [{"key": "10::b10"}])
    out = _preview(user, workers=[{"key": "10::a10"}, {"key": "10::b10"}], **TEXT)
    assert out["workers"][0]["prompt"] == "Photo check\nPlease retake the photo."
    assert out["workers"][1]["prompt"] == actions.SYNTHETIC_PUSH_NOTE


def test_a_404_keeps_its_own_reason(user):  # noqa: F811
    execution = _execution(user)

    def not_admin(**kw):
        raise connect_messages.ConnectMessageError("Only an admin can send", http_status=404)

    _run(execution, not_admin)
    assert execution.results["10::a10"]["error"] == "Only an admin can send"


def test_synthetic_data_is_never_sent(user, monkeypatch):  # noqa: F811
    monkeypatch.setattr("connect_labs.labs.synthetic.registry.get_synthetic_opp", lambda opp: object())
    out = _preview(user, workers=[{"key": "10::a10"}], **TEXT)
    assert out["synthetic"] is True and "no notification is sent" in out["synthetic_note"]
    execution = _execution(user)
    with patch("connect_labs.labs.synthetic.access.labs_only_scope_denied_reason", return_value=None):
        assert _run(execution) == []
    assert execution.results["10::a10"]["synthetic"] is True and "sent" not in execution.results["10::a10"]


# ---------------------------------------------------------------------------
# The HTTP client, against Connect's contract (WorkerMessageView)
# ---------------------------------------------------------------------------


def _post(monkeypatch, handler):
    """Send through a real httpx client whose transport is ``handler``."""
    seen = []

    def record(request):
        seen.append(request)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(record))
    monkeypatch.setattr(httpx, "post", client.post)
    try:
        connect_messages.send_push_notification("tok", OPP10, usernames=["u1"], title="T", body="B")
    except connect_messages.ConnectMessageError as e:
        return e, seen
    return None, seen


def test_it_posts_connects_fields_with_the_persons_token(settings, monkeypatch):
    import json

    settings.CONNECT_PRODUCTION_URL = "https://connect.example/"
    err, seen = _post(monkeypatch, lambda r: httpx.Response(202, json=["u1"]))
    assert err is None and len(seen) == 1
    assert str(seen[0].url) == f"https://connect.example/api/opportunities/{OPP10}/workers/message/"
    assert json.loads(seen[0].content) == {"usernames": ["u1"], "title": "T", "body": "B"}
    assert seen[0].headers["Authorization"] == "Bearer tok"


@pytest.mark.parametrize(
    "status,body,says,maybe",
    [
        (400, {"usernames": ["u1"], "error": "Not a worker here."}, "Connect sent nothing: Not a worker here.", False),
        (400, {"body": ["This field may not be blank."]}, "This field may not be blank.", False),
        (401, {"detail": "x"}, "Sign out of Labs and sign in again", False),
        (403, {"detail": "x"}, "Sign out of Labs and sign in again", False),
        (404, {"detail": "Not found."}, "Only an admin", False),
        (429, {}, "HTTP 429", False),
        (302, {}, "HTTP 302", False),
        (200, ["u1"], "HTTP 200", False),
        (502, {}, "may have been sent", True),
    ],
)
def test_each_answer_becomes_a_plain_reason(monkeypatch, status, body, says, maybe):
    err, _ = _post(monkeypatch, lambda r: httpx.Response(status, json=body))
    assert says in err.public_message and err.maybe_sent is maybe


@pytest.mark.parametrize(
    "error,maybe", [(httpx.ConnectError, False), (httpx.ConnectTimeout, False), (httpx.ReadTimeout, True)]
)
def test_no_answer_says_whether_it_may_have_gone_out(monkeypatch, error, maybe):
    def fail(request):
        raise error("down", request=request)

    err, _ = _post(monkeypatch, fail)
    assert err.maybe_sent is maybe
    assert ("nothing was sent" in err.public_message) is not maybe
