"""Run state is writable by opportunity members, so templates that draw it must
escape it for the context it lands in (a JS string inside an HTML attribute, or
HTML text)."""

import re
import time
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.template import Context, Engine
from django.urls import reverse

LIST_TEMPLATE = Path(settings.APPS_DIR) / "templates" / "workflow" / "list.html"

HOSTILE = "x'};alert(1);//</tr>"


def _active_job_lines():
    """The run row's live-job x-data lines, exactly as list.html has them."""
    source = LIST_TEMPLATE.read_text()
    lines = [
        line for line in source.splitlines() if re.match(r"\s*(jobStatus|jobId|stageName|processed|total):", line)
    ]
    assert len(lines) == 5, lines
    return "\n".join(lines)


def _render_active_job(active_job):
    # autoescape on, like the real page: HTML escaping alone is NOT enough here,
    # because the browser decodes entities in the attribute before Alpine runs it.
    engine = Engine.get_default()
    template = engine.from_string(_active_job_lines())
    run = mock.Mock(state={"active_job": active_job})
    return template.render(Context({"run": run}, autoescape=True))


def test_list_active_job_strings_cannot_break_out_of_the_js_string():
    out = _render_active_job({"status": HOSTILE, "job_id": HOSTILE, "stage_name": HOSTILE})
    # escapejs turns the quote into \u0027; entity-escaping alone would leave
    # &#x27;, which the browser decodes back into a live quote.
    assert "x'" not in out
    assert "&#x27;" not in out
    assert out.count("x\\u0027}\\u003Balert(1)") == 3


def test_list_active_job_counts_cannot_inject_code():
    out = _render_active_job({"processed": "0, x: alert(1)", "total": "1}; alert(1)"})
    lines = [line.strip() for line in out.splitlines()]
    # A non-number only ever lands inside a quoted, escaped string given to Number().
    assert "processed: Number('0, x: alert(1)') || 0," in lines
    assert "total: Number('1}\\u003B alert(1)') || 0," in lines


def test_list_active_job_counts_still_render_numbers():
    out = _render_active_job({"status": "running", "job_id": "abc", "processed": 3, "total": 10})
    assert "jobStatus: 'running'" in out
    assert "processed: Number('3') || 0," in out
    assert "total: Number('10') || 0," in out


@pytest.mark.django_db
def test_run_detail_escapes_instance_state(client, django_user_model):
    user = django_user_model.objects.create(username="tester", email="t@example.com")
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {"access_token": "test-token", "expires_at": time.time() + 3600}
    session.save()

    run = mock.Mock(id=1, data={"state": {"note": "</pre><script>alert(1)</script>"}})
    run.state = run.data["state"]
    access = mock.Mock()
    access.get_run.return_value = run
    with (
        mock.patch("connect_labs.workflow.views.WorkflowDataAccess", return_value=access),
        mock.patch("connect_labs.tasks.data_access.TaskDataAccess"),
    ):
        resp = client.get(reverse("labs:workflow:run_detail", kwargs={"run_id": 1}))

    assert resp.status_code == 200
    body = resp.content.decode()
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    # Pretty-printed JSON, not a Python repr.
    assert "&quot;note&quot;" in body
