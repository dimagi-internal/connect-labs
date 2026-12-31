"""Unit tests for the fast and usage tiers and the synthetic chat suite (no browser, no network)."""

import json
from pathlib import Path

import httpx
import pytest

from tools.data_chat_eval import __main__ as cli
from tools.data_chat_eval import canopy_api, checks, fast, page_api, suite, usage
from tools.data_chat_eval.driver import TurnCapture
from tools.data_chat_eval.page_api import Answer

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"


class Page:
    """Answers each path from a list of canned answers, in order; the last one repeats."""

    def __init__(self, **answers):
        self.answers = {k: list(v) for k, v in answers.items()}
        self.sent = []

    def post(self, path, body):
        self.sent.append((path, body))
        queue = self.answers[path.strip("/").replace("-", "_")]
        return queue.pop(0) if len(queue) > 1 else queue[0]


def ok(**data):
    return Answer(200, data, 0.1)


def rows(*values, ms=10):
    return ok(rows=[list(values)], elapsed_ms=ms, row_count=1)


def one(page, **check):
    spec = {"selections": {"s": {"program_ids": [10121]}}, "checks": [{"id": "c", "over": "s", **check}]}
    return fast.run(page, spec)["checks"][0]


# ---- fast ----


def test_the_shipped_suites_load():
    assert len(fast.load(SCENARIOS / "fast.yaml")["checks"]) >= 16
    chats = suite.load(SCENARIOS / "synthetic.yaml")
    assert all("assistant=synthetic" in s.page.url and s.page.truth_workflow for s in chats)
    assert [t.take_offer for t in chats[0].turns] == [False, True]


@pytest.mark.parametrize(
    "chosen", [{"program_ids": [184]}, {"workflow": {"id": 1, "opportunity_id": 900}}, {"opportunity_ids": []}]
)
def test_fast_refuses_anything_but_synthetic_data(tmp_path, chosen):
    path = tmp_path / "s.yaml"
    path.write_text(json.dumps({"selections": {"s": chosen}, "checks": []}))
    with pytest.raises(fast.NotSynthetic):
        fast.load(path)


def test_two_queries_that_disagree_fail():
    check = {"kind": "same", "a": "x", "b": "y"}
    assert one(Page(query=[rows(5), rows(5.0)]), **check)["ok"]
    assert not one(Page(query=[rows(5), rows(6)]), **check)["ok"]
    assert not one(Page(query=[rows(5), rows(None)]), **check)["ok"]


def test_a_right_answer_that_is_too_slow_fails():
    got = one(Page(query=[rows(1, ms=900)]), kind="timed", sql="x", within_ms=500)
    assert not got["ok"] and "over 500" in got["detail"]


def test_slow_only_the_first_time_passes_and_says_so():
    got = one(Page(query=[rows(1, ms=900), rows(1, ms=20)]), kind="timed", repeat=1, sql="x", within_ms=500)
    assert got["ok"] and got["ms"] == 20 and "first try 900 ms" in got["detail"]


def test_an_offer_that_brings_no_indicators_fails():
    offer = {"id": 1, "name": "R", "scope": {"program_id": 10121}, "covers": [1], "chosen": 1, "also_reads": 0}
    offers = [ok(workflows=[offer])]
    good = Page(indicator_workflows=offers, describe=[ok(semantic={"relations": {"sem_indicators": {}}})])
    assert one(good, kind="offer", covers_all=True)["ok"]
    assert good.sent[-1] == ("describe/", {"workflow": {"id": 1, "program_id": 10121}})
    twice = Page(indicator_workflows=[ok(workflows=[offer, offer])], describe=[good.answers["describe"][0]])
    assert not one(twice, kind="offer", at_most=1)["ok"]
    empty = Page(indicator_workflows=offers, describe=[ok(relations={"visits": {}})])
    assert not one(empty, kind="offer", covers_all=True)["ok"]


def test_a_refusal_must_have_its_code_and_say_what_helps():
    refused = Page(query=[Answer(400, {"error": "table_not_allowed", "message": "Choose a workflow."}, 0.1)])
    check = {"kind": "refused", "sql": "x", "code": "table_not_allowed"}
    assert one(refused, says=["workflow"], **check)["ok"]
    assert not one(refused, says=["column"], **check)["ok"]
    assert not one(Page(query=[rows(1)]), **check)["ok"]


def test_a_check_that_cannot_run_is_a_failure_not_a_crash():
    assert not one(Page(), kind="timed", sql="x")["ok"]


def test_fast_compare_names_what_changed():
    def result(**checks_):
        return {"checks": [{"id": k, "ok": o, "ms": ms, "detail": ""} for k, (o, ms) in checks_.items()]}

    before = result(a=(True, 100), b=(False, 1), c=(True, 1000), d=(True, 100))
    said = fast.compare(result(a=(False, 100), b=(True, 1), c=(True, 4000), d=(True, 180)), before)
    assert [s.split(":")[0] for s in said] == ["BROKE", "fixed", "slower"]  # d moved, but by nothing worth saying


# ---- usage ----


def event(sql, opps="1", who="p", **more):
    return {"sql": sql, "opps": opps, "who": who, "semantic": "not_offered", "ms": "100", **more}


def test_usage_counts_queries_over_opportunities_whose_indicators_are_defined():
    got = usage.summarise(
        [
            event("a", semantic="offered", workflow="9", relations='"sem_indicators"', ms="9000"),
            event("b"),  # opportunity 1 is covered: someone queried it with indicators
            event("c", opps="2"),
            event("d", opps="3"),  # covered by a registry on disk
        ],
        covered={3},
    )
    assert (got["queries"], got["without_a_workflow"], got["covered_without_indicators"]) == (4, 3, 2)
    assert got["most_by_one_person"] == 4 and usage.summarise([])["most_by_one_person"] == 0
    assert got["read_indicators"] == 1 and got["ms"]["indicators"]["median"] == 9000


def test_usage_counts_a_repeated_query_once_and_keeps_its_failure():
    got = usage.summarise([event("a"), event("a", error="timeout"), event("a", who="tester")], ours={"tester"})
    assert got["queries"] == 1 and got["failed_by_cause"] == {"timeout": 1}


def test_usage_names_nobody():
    got = usage.summarise([event("a", who="someone@example.org", opps="777")])
    assert "someone" not in json.dumps(got) and "777" not in json.dumps(got)


def test_usage_compares_shares_not_counts():
    base = {"queries": 100, "covered_without_indicators": 30, "read_indicators": 2, "failed": 10}
    said = usage.compare({**base, "queries": 200}, base)
    assert said[0].startswith("covered without indicators: 30% -> 15%")


def test_registries_on_disk_name_opportunities():
    assert usage.registry_opportunities()


# ---- the command, and the chat tier's additions ----


def test_fast_exits_by_result_and_keeps_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(page_api, "LabsPage", lambda *_: None)
    monkeypatch.setattr(cli, "load_visits", lambda *_: None)
    monkeypatch.setattr(fast, "run", lambda *_: {"passed": 1, "total": 2, "seconds": 1, "checks": []})
    out = tmp_path / "r.json"
    assert cli.main(["fast", "--out", str(out)]) == 1
    assert json.loads(out.read_text())["total"] == 2
    assert cli.main(["fast", "--out", str(out), "--compare", str(out)]) == 1
    assert "no change" in capsys.readouterr().out


def test_no_session_is_said_not_raised(monkeypatch, capsys):
    def expired(*_):
        raise page_api.PageError("the labs session has expired: sign in again")

    monkeypatch.setattr(page_api, "LabsPage", expired)
    assert cli.main(["fast"]) == 2
    assert "sign in again" in capsys.readouterr().err


def test_truth_is_read_with_the_pages_workflow():
    asked = []

    class Labs:
        def query(self, sql, ids, max_rows, workflow=None):
            asked.append(workflow)
            return {"columns": ["n"], "rows": [[1]]}

    chat = suite.load(SCENARIOS / "synthetic.yaml")[0]
    suite.resolve_truth(chat, Labs())
    assert asked == [{"id": 9027, "program_id": 10121}] and not chat.truth_error


def test_a_turn_canopy_never_ran_is_told_from_one_still_waiting():
    ended = {"turn_status": {"state": "cancelled", "settled": True, "claimed_at": None}, "messages": []}
    assert canopy_api.never_ran(ended)
    assert not canopy_api.never_ran({**ended, "messages": [{"role": "user"}]})
    assert not canopy_api.never_ran({"turn_status": {"state": "queued", "settled": False}, "messages": []})
    needs_key = "waits for a passkey confirmation: hal's test key is off (Settings, Test vault key)"
    assert "turns on its test key" in checks.blocked_route(needs_key)
    assert "access list" in checks.blocked_route("not run: you are not on x's access list.")


def test_sql_check_wants_an_indicator_table_really_read():
    def turn(sql, failed=False):
        t = TurnCapture(say="q")
        t.tool_calls = [{"short": "data_query", "input": {"sql": sql}, "is_error": failed}]
        return t

    spec = {"sql": {"reads": "sem_"}}
    assert checks.run(spec, turn('select value from "sem_indicators"'), {}).passed
    assert not checks.run(spec, turn("select 1 from visits -- not sem_baby"), {}).passed
    assert not checks.run(spec, turn("select 1 from sem_baby", failed=True), {}).passed


def test_only_the_visits_labs_has_dropped_are_loaded():
    asked = []

    class Labs:
        def call(self, name, args):
            asked.append(args)
            return {
                "opportunities": [{"opportunity_id": 1, "cached_visits": 5}, {"opportunity_id": 2, "cached_visits": 0}]
            }

    cli.load_visits(Labs(), [1, 2])
    assert asked[1:] == [{"opportunity_ids": [2], "load_missing": True}]
    assert 10132 in fast.opportunities(fast.load(SCENARIOS / "fast.yaml"))


@pytest.mark.parametrize(
    "waiting, status, expected",
    [
        ([], 200, (False, "")),
        ([{"id": 7, "agent": "other", "requested": True}], 200, (False, "")),
        ([{"id": 7, "agent": "a", "requested": True}], 200, (True, "")),
        ([{"id": 7, "agent": "a", "requested": True}], 403, (False, "test key is off")),
    ],
)
def test_only_its_own_waiting_permission_is_confirmed_and_a_refusal_is_said(waiting, status, expected):
    def answer(request):
        if request.method == "GET":
            return httpx.Response(200, json=waiting)
        assert request.url.path == "/api/me/host-grants/7/confirm-as-agent"
        return httpx.Response(status, json={"detail": "test key is off"})

    api = canopy_api.CanopyAPI(token="t")
    api._http = httpx.Client(transport=httpx.MockTransport(answer))
    assert api.confirm_own_permission("a") == expected


def test_a_permission_another_conversation_just_confirmed_counts_as_confirmed():
    reads = iter([[{"id": 7, "agent": "a", "requested": True}], []])

    def answer(request):
        if request.method == "GET":
            return httpx.Response(200, json=next(reads))
        return httpx.Response(409, json={"detail": "this permission is already confirmed"})

    api = canopy_api.CanopyAPI(token="t")
    api._http = httpx.Client(transport=httpx.MockTransport(answer))
    assert api.confirm_own_permission("a") == (True, "")


def test_a_run_that_checks_nothing_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(page_api, "LabsPage", lambda session: Page())
    argv = ["fast", "--only", "no-such-check", "--skip-prepare", "--out", str(tmp_path / "r.json")]
    assert cli.main(argv) == 1
    assert "nothing was checked" in capsys.readouterr().err
    monkeypatch.setenv("LABS_EVAL_SESSION", "a-session")
    assert cli.main(["run", "--only", "no-such-scenario"]) == 1
    assert "nothing to run" in capsys.readouterr().err


def test_someone_elses_session_runs_the_default_suites_data_page_scenarios(monkeypatch, capsys):
    monkeypatch.setenv("LABS_EVAL_SESSION", "a-session")
    monkeypatch.setattr(page_api.LabsPage, "__init__", lambda self, session: None)
    assert cli.main(["list"]) == 0
    said = capsys.readouterr()
    assert "data_page" in said.out and "workflow_run" not in said.out
    assert "latest run need ace's MCP token; skipped" in said.err
