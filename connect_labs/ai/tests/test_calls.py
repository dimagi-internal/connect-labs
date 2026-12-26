"""The one way labs makes an AI call: what goes out, who it goes to, and what comes back.

The calls run for real against a local server that answers as Anthropic does.
"""

import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anthropic
import pytest
from pydantic import BaseModel

from connect_labs.ai import calls, checks, claude, tasks
from connect_labs.labs.models import AICallChoice

KEY = "sk-ant-invented"
SONNET = "anthropic:claude-sonnet-4-6"


class Answer(BaseModel):
    label: str
    score: int


def _events(text, stop):
    usage = {"input_tokens": 9, "output_tokens": 1}
    message = {"id": "m", "type": "message", "role": "assistant", "model": "m", "content": []}
    yield "message_start", {"message": {**message, "stop_reason": None, "stop_sequence": None, "usage": usage}}
    yield "content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}
    for piece in text.split("|"):
        yield "content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": piece}}
    yield "content_block_stop", {"index": 0}
    yield "message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": usage}
    yield "message_stop", {}


@pytest.fixture
def claude_says(monkeypatch):
    """Answer calls on the key with `.text`, stopping for `.stop`, or with `.status` when it is an error.

    `.asked` holds the requests.
    """

    class Handler(BaseHTTPRequestHandler):
        text, stop, status, asked = "", "end_turn", 200, []

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            self.asked.append((self.headers, body))
            kind = "application/json"
            if self.status != 200:
                out = json.dumps({"type": "error", "error": {"type": "invented", "message": "no"}})
            elif body.get("stream"):
                kind = "text/event-stream"
                out = "".join(
                    f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n"
                    for name, data in _events(self.text, self.stop)
                )
            else:
                message = {"id": "m", "type": "message", "role": "assistant", "model": "m"}
                message |= {"content": [{"type": "text", "text": self.text}], "stop_reason": self.stop}
                out = json.dumps(message | {"usage": {"input_tokens": 9, "output_tokens": 2}})
            self.send_response(self.status)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(out.encode())))
            self.end_headers()
            self.wfile.write(out.encode())

        def log_message(self, *args):
            pass

    Handler.asked = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(claude, "api_key", lambda: KEY)
    yield Handler
    server.shutdown()
    server.server_close()


def test_a_text_call_sends_its_limits_and_logs_how_it_went_but_not_what_was_said(claude_says, caplog):
    claude_says.text = "secret answer"
    with caplog.at_level(logging.INFO, logger=calls.__name__):
        assert calls.run("criteria", "secret question", instructions="Be brief.", via=SONNET) == "secret answer"
    [(headers, body)] = claude_says.asked
    assert headers["x-api-key"] == KEY
    assert (body["model"], body["max_tokens"]) == ("claude-sonnet-4-6", 2000)
    assert "Be brief." in json.dumps(body["system"]) and "temperature" not in body
    [line] = [r.getMessage() for r in caplog.records if r.name == calls.__name__]
    assert line.startswith(f"ai call: criteria via {SONNET}: ok in") and "9 tokens in, 2 out" in line
    assert "secret" not in line


@pytest.mark.parametrize("stop, finished", [("end_turn", True), ("max_tokens", False), ("refusal", False)])
def test_a_text_answer_says_whether_it_came_to_its_end(claude_says, stop, finished):
    """An answer cut off at `max_tokens` is returned like any other: help pages lost their ends."""
    claude_says.text, claude_says.stop = "Pages and pip", stop
    assert calls.run_text("docs", "q", via=SONNET) == ("Pages and pip", finished)


def test_a_structured_call_asks_for_the_schema_and_returns_the_model(claude_says):
    claude_says.text = '{"label": "data", "score": 7}'
    assert calls.run("area_choice", "text", output=Answer, via=SONNET) == Answer(label="data", score=7)
    [(_, body)] = claude_says.asked
    assert set(body["output_config"]["format"]["schema"]["properties"]) == {"label", "score"}
    assert body["temperature"] == 0 and body["max_tokens"] == 300


def test_a_model_that_thinks_gets_room_to_and_no_temperature(claude_says):
    claude_says.text = '{"label": "data", "score": 7}'
    calls.run("area_choice", "text", output=Answer, via="anthropic:claude-sonnet-5-6")
    [(_, body)] = claude_says.asked
    assert "temperature" not in body and body["max_tokens"] == 300 + calls.THINKING_ROOM


@pytest.mark.parametrize("image, kind", [(b"\xff\xd8jpeg", "image/jpeg"), (checks.red_square(), "image/png")])
def test_an_image_goes_before_the_question(claude_says, image, kind):
    claude_says.text = "Red"
    calls.run("ors_pack_check", "What is it?", image=image, via=SONNET)
    [(_, body)] = claude_says.asked
    photo, question = body["messages"][0]["content"]
    assert photo["source"]["media_type"] == kind and question["text"] == "What is it?"


def test_a_call_never_answered_is_given_up(claude_says, monkeypatch, caplog):
    monkeypatch.setattr(calls, "RUN_TIMEOUT", 0.3)
    monkeypatch.setattr(claude_says, "do_POST", lambda self: time.sleep(1))
    with pytest.raises(TimeoutError):
        _run()
    assert "TimeoutError" in caplog.text


def test_a_streamed_call_gives_each_piece(claude_says):
    claude_says.text = "one |two |three"
    assert list(calls.stream("fund_report", "count", via=SONNET)) == ["one ", "two ", "three"]


def _run():
    calls.run("criteria", "hi", via=SONNET)


def _stream():
    list(calls.stream("fund_report", "hi", via=SONNET))


@pytest.mark.parametrize("call", [_run, _stream])
@pytest.mark.parametrize("status, alarmed", [(401, True), (403, True), (400, False)])
def test_a_failure_is_raised_and_a_refused_key_logs_the_line_the_alarm_counts(
    claude_says, caplog, call, status, alarmed
):
    """2026-12-10: a dead key failed every AI feature for twelve days and nothing said so."""
    claude_says.status = status
    with caplog.at_level(logging.WARNING), pytest.raises(Exception):
        call()
    lines = [r.getMessage() for r in caplog.records if r.name == claude.__name__]
    assert lines == ([f"{claude.REFUSED} (HTTP {status})"] if alarmed else [])
    assert "ai call:" in caplog.text and KEY not in caplog.text


def test_a_call_through_canopy_uses_canopys_client_and_no_key(claude_says, monkeypatch):
    client = anthropic.AsyncAnthropic(auth_token="signed-by-labs")
    monkeypatch.setattr(claude, "canopy_client", lambda: client)
    claude_says.text = "42"
    assert calls.run("criteria", "hi", via="canopy:claude-sonnet-4-6") == "42"
    [(headers, _)] = claude_says.asked
    assert headers["authorization"] == "Bearer signed-by-labs"


def test_openai_is_offered_only_with_a_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert set(calls.choices()) == {"canopy", "anthropic"}
    monkeypatch.setenv("OPENAI_API_KEY", "sk-invented")
    assert "openai:gpt-5.2" in calls.choices()["openai"]


def test_canopy_is_the_default_except_for_what_can_carry_personal_data():
    on_the_key = {key for key, use in calls.USES.items() if use.default.startswith("anthropic:")}
    assert on_the_key == {"ors_pack_check", "call_notes"}


@pytest.mark.django_db
def test_what_staff_chose_is_in_force_and_a_choice_no_longer_offered_is_not(caplog):
    assert calls.choice("criteria") == "canopy:claude-sonnet-4-6"
    assert calls.model_name("criteria") == "anthropic:claude-sonnet-4-6"
    row = AICallChoice.objects.create(use="criteria", choice="anthropic:claude-opus-5-6")
    assert calls.choice("criteria") == row.choice
    row.choice = "anthropic:claude-gone"
    row.save()
    assert calls.choice("criteria") == "canopy:claude-sonnet-4-6"
    assert "no longer offers" in caplog.text


@pytest.mark.parametrize(
    "use, text, passed",
    [
        ("criteria", "42", True),
        ("criteria", "41", False),
        ("area_choice", '{"score": 6, "reason": "Clear"}', True),
        ("ors_pack_check", "Red.", True),
        ("fund_report", "one, |twenty", True),
        ("fund_report", "one, |two", False),
    ],
)
def test_a_check_asks_the_same_kind_of_question_and_reads_the_answer(claude_says, use, text, passed):
    claude_says.text = text
    assert checks.check(use, via=SONNET)["passed"] is passed


def test_a_check_that_cannot_connect_is_a_failure_that_says_why(monkeypatch):
    monkeypatch.setattr(claude, "api_key", lambda: (_ for _ in ()).throw(claude.NoClaudeKey()))
    result = checks.check("criteria", via=SONNET)
    assert not result["passed"] and "No Claude API key is set" in result["said"]


@pytest.mark.parametrize("configured, passed, said", [(True, False, True), (True, True, False), (False, False, False)])
def test_the_schedule_runs_only_on_a_canopy_site_and_an_error_names_what_failed(
    monkeypatch, caplog, configured, passed, said
):
    result = {"use": "criteria", "via": SONNET, "passed": passed, "said": "x", "seconds": 1}
    monkeypatch.setattr(tasks.conf, "site_configured", lambda: configured)
    monkeypatch.setattr(checks, "check_all", lambda: [result])
    with caplog.at_level(logging.ERROR, logger=tasks.__name__):
        tasks.check_ai_calls()
    assert ("criteria via anthropic:claude-sonnet-4-6: FAILED" in caplog.text) is said
