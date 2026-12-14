"""Every MCP tool call writes the per-route metric, as route ``mcp:<tool>``.

``/mcp/`` never reaches Django's middleware, so without this the ALB counts slow tool
calls in labs' latency and no labs metric can say which tool it was.
"""

import json
import logging

import pytest
from fastmcp.exceptions import ToolError

from connect_labs.mcp import server
from connect_labs.mcp.tool_registry import _REGISTRY, MCPToolError, get_tool, register
from connect_labs.utils import request_telemetry

pytestmark = pytest.mark.django_db

GOOD, BAD = "test_tool_metric_good", "test_tool_metric_bad"


@pytest.fixture(autouse=True)
def tools():
    def good(user, *, note=""):
        return {"ok": True}

    def bad(user, *, note=""):
        raise MCPToolError("INVALID_SCHEMA", "no")

    schema = {"type": "object", "properties": {"note": {"type": "string"}}, "additionalProperties": False}
    register(name=GOOD, description="t", input_schema=schema)(good)
    register(name=BAD, description="t", input_schema=schema)(bad)
    yield
    _REGISTRY.pop(GOOD, None)
    _REGISTRY.pop(BAD, None)


@pytest.fixture
def emf(caplog):
    metrics_logger = logging.getLogger("connect_labs.telemetry.metrics")
    metrics_logger.addHandler(caplog.handler)
    previous = metrics_logger.level
    metrics_logger.setLevel(logging.INFO)
    yield lambda: [json.loads(r.message) for r in caplog.records if r.name == "connect_labs.telemetry.metrics"]
    metrics_logger.removeHandler(caplog.handler)
    metrics_logger.setLevel(previous)


@pytest.fixture(autouse=True)
def permitted(monkeypatch):
    monkeypatch.setattr(server, "allowed_tools", lambda token: None)


def test_a_call_is_one_line_naming_the_tool_and_nothing_the_caller_sent(emf):
    server._run_registry_tool(get_tool(GOOD), {"note": "secret-value"})
    (line,) = emf()
    assert (line["route"], line["method"], line["status_class"]) == (f"mcp:{GOOD}", "POST", "2xx")
    assert line["RequestCount"] == 1 and isinstance(line["RequestLatency"], int)
    assert set(line) == {"_aws", "route", "method", "status_class", "RequestLatency", "RequestCount"}
    assert "secret-value" not in json.dumps(line)


def test_a_failed_call_is_a_tool_error_not_a_5xx(emf):
    with pytest.raises(ToolError):
        server._run_registry_tool(get_tool(BAD), {})
    (line,) = emf()
    assert (line["route"], line["status_class"]) == (f"mcp:{BAD}", "tool_error")


def test_the_kill_switch_covers_tool_calls(emf, monkeypatch):
    monkeypatch.setattr(request_telemetry, "ROUTE_METRICS_ENABLED", False)
    server._run_registry_tool(get_tool(GOOD), {})
    assert emf() == []


def test_a_slow_call_also_counts_one_dimensionless_slow_tool_call(emf):
    """#3588: labs-jj-alb-latency-high subtracts SlowToolCalls from the ALB's slow count,
    so it must have NO dimensions (the alarm reads one series) and be written only once a
    call passes the alarm's 10s bound."""
    request_telemetry.emit_tool_metric(GOOD, 12_000, ok=False)
    route_line, slow_line = emf()
    assert (route_line["route"], route_line["status_class"]) == (f"mcp:{GOOD}", "tool_error")
    (directive,) = slow_line["_aws"]["CloudWatchMetrics"]
    assert directive["Namespace"] == "Labs/Requests"
    assert directive["Dimensions"] == [[]]
    assert slow_line["SlowToolCalls"] == 1
    assert set(slow_line) == {"_aws", "SlowToolCalls"}


def test_a_fast_call_writes_no_slow_tool_call(emf):
    server._run_registry_tool(get_tool(GOOD), {})
    assert [line for line in emf() if "SlowToolCalls" in line] == []


@pytest.mark.parametrize(
    "duration_ms, stamped_back_ms",
    [(9_999, None), (10_000, 0), (14_000, 0), (15_000, 0), (40_000, 25_000)],
)
def test_slow_tool_call_is_stamped_when_the_alb_saw_its_first_byte(duration_ms, stamped_back_ms):
    """A call past the 15s keepalive reads to the ALB as a ~15s request, timed from its
    start; stamping the count at the call's end would put it in a later minute than the
    ALB's, under-subtract one minute and hide a real web-slow minute in the next."""
    now = 1_000_000_000
    line = request_telemetry.slow_tool_call_line(duration_ms, now)
    if stamped_back_ms is None:
        assert line is None
    else:
        assert line["_aws"]["Timestamp"] == now - stamped_back_ms
