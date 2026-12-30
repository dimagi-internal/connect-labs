"""An answer longer than Claude Code can receive comes back as an outline that says how to read each part.

Every caller that is not Claude Code (a script, a View, canopy) gets the whole answer, as before."""

import json

import httpx
import pytest
from fastmcp.exceptions import ToolError

from connect_labs.mcp import server
from connect_labs.mcp.outline import AGENT_ANSWER_CHARS, cut, part_at
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.mcp.tool_registry import _REGISTRY, MCPToolError, get_tool, register
from connect_labs.users.models import User

LONG = "test_long_answer"
WRITES = "test_long_answer_write"
ANSWER = {
    "name": "Big",
    "view": {"title": "kept", "areas": [{"id": i, "outline": "x" * 100} for i in range(2_000)]},
    "code": "line\n" * 30_000,
}


@pytest.fixture(autouse=True)
def tools():
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    register(name=LONG, description="t", input_schema=schema)(lambda user: ANSWER)
    register(name=WRITES, description="t", input_schema=schema, is_write=True)(lambda user: ANSWER)
    yield
    del _REGISTRY[LONG], _REGISTRY[WRITES]


def _ask(monkeypatch, name=LONG, limit=AGENT_ANSWER_CHARS, **arguments):
    monkeypatch.setattr(server, "current_user", lambda: None)
    result = server._run_registry_tool(get_tool(name), arguments, answer_limit=limit)
    [block] = json.loads(result.content[0].text)  # the text is the same answer, not the whole one beside its outline
    assert json.loads(block["text"]) == result.structured_content
    return result.structured_content


@pytest.mark.django_db
def test_a_long_answer_is_outlined_and_every_part_can_be_read(monkeypatch):
    short = _ask(monkeypatch)
    assert len(json.dumps(short)) < 3_000
    assert short["name"] == "Big" and short["view"]["title"] == "kept"
    assert short["view"]["areas"]["omitted"] == "list" and short["view"]["areas"]["items"] == 2_000
    assert short["code"]["omitted"] == "text"
    said = short["answer_cut"]
    assert said["chars"] == len(json.dumps(ANSWER)) and said["limit"] == AGENT_ANSWER_CHARS
    assert LONG in said["how"] and "'view.areas.0:" in said["how"]

    # The path the note offers works, and fits.
    offered = said["how"].split("e.g. '")[1].split("'")[0]
    some = _ask(monkeypatch, answer_path=offered)
    assert "answer_cut" not in some and some["value"] == ANSWER["view"]["areas"][: len(some["value"])]
    assert _ask(monkeypatch, answer_path="view.areas.7.id")["value"] == 7
    assert _ask(monkeypatch, answer_path="code.0:9")["value"] == "line\nline"

    # A part that is itself too long is outlined the same way, with a path from the top of the whole answer.
    again = _ask(monkeypatch, answer_path="view.areas")
    assert again["value"]["items"] == 2_000 and "'view.areas.0:" in again["answer_cut"]["how"]
    assert _ask(monkeypatch, answer_path="*") == ANSWER


@pytest.mark.django_db
def test_a_path_to_nothing_names_what_is_there(monkeypatch):
    with pytest.raises(ToolError, match="no 'maps'. There: areas, title"):
        _ask(monkeypatch, answer_path="view.maps")


@pytest.mark.django_db
def test_an_answer_that_fits_and_a_writes_answer_are_left_alone(monkeypatch):
    assert _ask(monkeypatch, limit=10**7) == ANSWER
    # Asking again for part of a write's answer would write again, so it has no such argument and is never cut.
    assert _ask(monkeypatch, name=WRITES) == ANSWER
    assert "answer_path" not in get_tool(WRITES).input_schema["properties"]
    assert "answer_path" in get_tool(LONG).input_schema["properties"]


@pytest.mark.parametrize(
    "answer",
    [
        {f"k{i}": {f"j{n}": "x" * 900 for n in range(50)} for i in range(50)},  # many middling parts
        {f"k{i}": "x" * 900 for i in range(5_000)},  # more keys than fit
        {"value": [["x" * 900] * 50] * 50},
    ],
)
def test_whatever_its_shape_the_outline_fits(answer):
    short = cut(answer, "t", AGENT_ANSWER_CHARS)
    assert len(json.dumps(short)) <= AGENT_ANSWER_CHARS and "answer_cut" in short


def test_only_the_largest_parts_go_when_that_is_enough():
    answer = {"index": ["x" * 90] * 900, "rules": "r" * 7_500, "columns": [{"name": "c" * 80}] * 90}
    short = cut(answer, "t", AGENT_ANSWER_CHARS)
    assert short["index"]["omitted"] == "list"
    assert short["rules"] == answer["rules"] and short["columns"] == answer["columns"]


def _offered(short):
    return short["answer_cut"]["how"].split("e.g. '")[1].split("'")[0]


@pytest.mark.parametrize(
    "answer",
    [
        {f"k{i}": "x" * 900 for i in range(5_000)},  # its keys are counted, under a name that is not in the answer
        {"last": {"omitted": "custom", "chars": 1, "report": "x" * 60_000}},  # stored data that looks like a marker
    ],
)
def test_the_path_offered_is_in_the_answer(answer):
    assert part_at(answer, _offered(cut(answer, "t", AGENT_ANSWER_CHARS)))


@pytest.mark.django_db
def test_what_an_answer_says_about_itself_is_never_cut(monkeypatch):
    notes = ["INCOMPLETE: do not compute from it. " + "y" * 1_200, "z" * 5_000]
    for shape in ({"rows": [[1] * 9] * 9_000}, {f"k{i}": "x" * 900 for i in range(5_000)}):
        monkeypatch.setattr(get_tool(LONG), "handler", lambda user, shape=shape: {**shape, "notes": notes})
        short = _ask(monkeypatch)
        assert "answer_cut" in short and short["notes"][0] == notes[0]
        assert len(json.dumps(short)) <= AGENT_ANSWER_CHARS
        assert _ask(monkeypatch, answer_path=_offered(short))["notes"][0] == notes[0]


def test_a_path_with_dotted_keys_and_one_too_long():
    assert part_at({"a": {"x": 1}, "a.b": {"c": 2}}, "a.b.c") == 2
    with pytest.raises(MCPToolError, match="over 1000 characters"):
        part_at({"a": 1}, "x." * 40_000)


@pytest.mark.django_db
def test_a_caller_with_no_limit_gets_the_whole_answer():
    _, raw = mint_token(User.objects.create(username="script"), name="t")
    assert call_tool(raw, LONG)["result"]["structuredContent"] == ANSWER


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "client, whole",
    [
        ({"User-Agent": "claude-code/2.1.358 (cli)"}, False),
        ({"User-Agent": "python-httpx/0.28", "Canopy-Execution": "an agent's turn"}, False),
        ({"User-Agent": "python-httpx/0.28", "Canopy-View": "a person's view"}, True),
        ({"User-Agent": "node"}, True),
    ],
)
def test_only_an_agent_is_sent_the_outline(monkeypatch, client, whole):
    """Over HTTP: ACE's scripts and a person's View call the same tools and read fields straight out of the answer."""
    import anyio

    from config.asgi import build_application

    monkeypatch.setattr(get_tool("list_templates"), "handler", lambda user: ANSWER)
    _, raw = mint_token(User.objects.create(username="over-http"), name="t")
    app = build_application()
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {raw}",
        **client,
        "MCP-Protocol-Version": "2025-06-18",
    }
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_templates", "arguments": {}}}

    async def run():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
                return await c.post("/mcp/", headers=headers, json=call)

    body = anyio.run(run).text
    data = next((line[5:] for line in body.splitlines() if line.startswith("data:")), body)
    got = json.loads(data)["result"]["structuredContent"]
    assert (got == ANSWER) is whole and ("answer_cut" in got) is not whole
