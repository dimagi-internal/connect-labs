"""A task that "succeeded" while its result lists failures must be reported as failing."""

import importlib.util
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "worker_failures.py"


@pytest.fixture(scope="module")
def wf():
    spec = importlib.util.spec_from_file_location("worker_failures", _SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _done(task, result):
    return f"[2026-12-02 16:00:38,944: INFO/ForkPoolWorker-38] Task {task}[ae99-7d] succeeded in 38.7s: {result}"


@pytest.mark.parametrize(
    "result",
    [
        "{'synced': [1], 'failed': {371: 'unsupported operand'}, 'skipped': 0}",
        "{'warmed': [], 'failed': [765]}",
        "{'created': 4, 'errors': 1}",
    ],
)
def test_a_success_that_lists_failures_is_one(wf, result):
    kind, task, detail = wf.classify(_done("commcare_connect.workers.tasks.sync_due", result))
    assert (kind, task) == ("returned failures", "connect_labs.workers.tasks.sync_due")
    assert detail.startswith(("'failed'", "'errors'"))


@pytest.mark.parametrize("result", ["{'synced': [1], 'failed': {}}", "{'failed': []}", "{'errors': 0}", "None"])
def test_a_clean_success_is_not_a_failure(wf, result):
    assert wf.classify(_done("connect_labs.workers.tasks.sync_due", result)) is None


def test_raised_and_unregistered_tasks(wf):
    raised = "[...: ERROR/ForkPoolWorker-1] Task connect_labs.a.tasks.b[1-2] raised unexpected: RuntimeError('401')"
    assert wf.classify(raised) == ("raised", "connect_labs.a.tasks.b", "RuntimeError('401')")
    unknown = "[...: ERROR/MainProcess] Received unregistered task of type 'connect_labs.gone.tasks.sweep'."
    assert wf.classify(unknown) == ("unregistered", "connect_labs.gone.tasks.sweep", "")


def test_groups_count_span_and_keep_the_latest_example(wf):
    rows = [
        ("2026-12-02 10:00", _done("connect_labs.x.tasks.y", "{'failed': [2]}")),
        ("2026-12-01 10:00", _done("commcare_connect.x.tasks.y", "{'failed': [1]}")),
        ("2026-12-02 11:00", _done("connect_labs.x.tasks.y", "{'failed': []}")),
    ]
    (group,) = wf.summarize(rows)
    assert (group["count"], group["first"], group["last"]) == (2, "2026-12-01 10:00", "2026-12-02 10:00")
    assert group["example"] == "'failed': [2]}"
