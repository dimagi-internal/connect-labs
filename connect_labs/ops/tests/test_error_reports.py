"""labs' error reports to canopy (``ops/error_reports.py``): what leaves labs, and that sending cannot hurt it."""

import json
import logging
import threading

import pytest
from canopy_sdk import errors as sdk
from canopy_sdk import products
from canopy_sdk.keys import generate_private_key, private_pem
from fastmcp.exceptions import ToolError
from starlette.requests import ClientDisconnect
from urllib3.exceptions import ProtocolError

from connect_labs.audit_trail.context import audit_context
from connect_labs.labs.integrations.connect.export_client import OpportunityNotServedError
from connect_labs.ops import area_usage, error_reports

CANOPY = "https://canopy.example"
SITE_KEY = private_pem(generate_private_key("EdDSA"))
FIELDS = {"type", "file", "function", "line", "count", "first_at", "last_at", "frames", "request_id", "area"}

logger = logging.getLogger("connect_labs.something")

pytestmark = pytest.mark.django_db  # labs' site config reads the saved canopy settings


@pytest.fixture
def canopy(settings, monkeypatch):
    settings.CANOPY_BASE_URL = CANOPY
    settings.CANOPY_SIGNING_KEY = SITE_KEY
    settings.CANOPY_REPORT_ERRORS = True
    settings.APP_RELEASE = "4f2c1e9"
    got = type("Canopy", (), {"sent": [], "status": 200})()

    def send(method, url, body, headers):
        got.sent.append((url, json.loads(body)))
        return got.status, b"{}"

    monkeypatch.setattr(products, "_send", send)
    # The test decides when to send, so no thread of its own.
    monkeypatch.setattr(sdk.Reporter, "start", lambda self: None)
    sentry_logger = logging.getLogger("sentry_sdk.errors")
    was_disabled = sentry_logger.disabled
    yield got
    sentry_logger.disabled = was_disabled
    sdk.uninstall()


def _review(visit):
    raise PermissionError(f"the key was refused for visit {visit} of person@example.org")


def _task():
    for visit in range(40):
        try:
            _review(visit)
        except PermissionError as e:
            logger.error("Review of visit %s failed: %s", visit, e)


def test_a_failure_a_background_job_catches_and_logs_is_one_problem_without_its_data(canopy):
    assert error_reports.install() is True
    job = threading.Thread(target=_task)
    job.start()
    job.join()
    assert sdk._installed.send() is True
    [(url, body)] = canopy.sent
    assert url == f"{CANOPY}/api/product/v1/errors"
    assert set(body) == {"product", "report_id", "release", "problems"}
    [problem] = body["problems"]
    assert (body["product"], body["release"], problem["count"]) == ("connect-labs", "4f2c1e9", 40)
    assert (problem["type"], problem["function"]) == ("PermissionError", "_review")
    assert problem["file"] == "connect_labs/ops/tests/test_error_reports.py"
    assert set(problem) <= FIELDS
    assert all(set(frame) == {"file", "function", "line"} for frame in problem["frames"])
    assert not any(word in json.dumps(body) for word in ("example.org", "refused", "visit "))


def test_the_area_and_request_id_come_from_the_audit_context(canopy):
    error_reports.install()
    area = next(a for a in area_usage.load_manifest().areas if a.routes)
    with audit_context(
        source="web", request_id="0b9f6f0e-8c1d-4f6a-a1b2-c3d4e5f60718", path=f"{area.routes[0]}12345/"
    ):
        logger.error("one")
    sdk._installed.send()
    [problem] = canopy.sent[0][1]["problems"]
    assert problem["area"] == area.key
    assert problem["request_id"] == "0b9f6f0e-8c1d-4f6a-a1b2-c3d4e5f60718"
    assert "12345" not in json.dumps(problem)


def test_a_refusal_a_tool_makes_on_purpose_is_not_a_problem(canopy):
    error_reports.install()
    try:
        raise ToolError("Provide exactly one of the two ids")
    except ToolError:
        logger.exception("Error calling tool")
    sdk._installed.send()
    assert [p for _, body in canopy.sent for p in body["problems"]] == []


def test_labs_refusing_an_opportunity_that_is_turned_off_is_not_a_problem(canopy):
    error_reports.install()
    try:
        raise OpportunityNotServedError("turned off")
    except OpportunityNotServedError:
        logger.exception("a catch-all handler")
    sdk._installed.send()
    assert [p for _, body in canopy.sent for p in body["problems"]] == []


def test_an_mcp_client_that_hung_up_is_not_a_problem(canopy):
    """The MCP library catches the disconnect and logs it at ERROR before labs' own handler could see it."""
    error_reports.install()
    try:
        raise ClientDisconnect()
    except ClientDisconnect:
        logging.getLogger("mcp.server.streamable_http").exception("Error handling POST request")
    sdk._installed.send()
    assert [p for _, body in canopy.sent for p in body["problems"]] == []


def test_sentrys_own_failed_send_is_not_a_problem_but_the_same_error_in_labs_is(canopy):
    error_reports.install()
    for name in ("sentry_sdk.errors", "connect_labs.something"):
        try:
            raise ProtocolError("Connection aborted.")
        except ProtocolError:
            logging.getLogger(name).exception("cut off")
    sdk._installed.send()
    [problem] = [p for _, body in canopy.sent for p in body["problems"]]
    assert (problem["type"].rsplit(".", 1)[-1], problem["count"]) == ("ProtocolError", 1)


def test_a_canopy_without_the_route_costs_nothing(canopy, caplog):
    canopy.status = 404
    error_reports.install()
    logger.error("one")
    caplog.clear()
    assert sdk._installed.send() is False
    assert caplog.text == ""


def test_off_or_not_connected_sends_nothing(canopy, settings):
    settings.CANOPY_REPORT_ERRORS = False
    assert error_reports.install() is False
    settings.CANOPY_REPORT_ERRORS, settings.CANOPY_SIGNING_KEY = True, ""
    error_reports.install()
    logger.error("one")
    assert sdk._installed.send() is False
    assert canopy.sent == []


@pytest.mark.parametrize(
    ("argv", "source"),
    [
        (["/usr/local/bin/gunicorn", "config.asgi:application"], "web"),
        (["/usr/local/bin/celery", "-A", "config.celery_app", "worker", "--beat"], "worker"),
        (["manage.py", "run_synthetic_job"], None),
    ],
)
def test_a_report_says_only_which_tier_sent_it(canopy, monkeypatch, argv, source):
    """How labs' tiers start (``docker/start``, ``docker/start_celery``). A one-off job says neither."""
    monkeypatch.setattr("sys.argv", argv)
    error_reports.install()
    logger.error("one")
    assert sdk._installed.send() is True
    assert canopy.sent[0][1].get("source") == source
