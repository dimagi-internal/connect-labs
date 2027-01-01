"""A deploy is refused unless the tests passed on exactly the code it ships.

Two pull requests, each green, can break each other once both are on main, and nothing tests a merge
before it lands. A fake GitHub stands in here: runs by commit, their jobs, and a clock that only
`sleep` moves.
"""

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
_SRC = ROOT / "tools/deploy_tested.py"
_spec = importlib.util.spec_from_file_location("deploy_tested", _SRC)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

REPO = "o/r"
SHA = "a" * 40
TREE = "b" * 40
MERGE = "c" * 40  # a pull request's throwaway merge commit
GREEN = dict.fromkeys(mod.CHECKS, "success")
RED = {**GREEN, "pytest": "failure"}


class GitHub:
    """`script` is what each run started here (or re-run) does: (seconds, jobs, run conclusion)."""

    def __init__(self, *script):
        self.now, self.script, self.runs, self.calls = 0.0, list(script), {}, []
        self.tip, self.attested, self.trees, self.broken = SHA, None, {MERGE: TREE}, 0
        self.proven_repo = REPO

    def add(self, run_id, jobs=GREEN, *, ends=0, conclusion=None, attempt=1, event="workflow_dispatch"):
        conclusion = conclusion or ("success" if set(jobs.values()) == {"success"} else "failure")
        self.runs[run_id] = dict(jobs=jobs, ends=ends, conclusion=conclusion, attempt=attempt, event=event)

    def _run(self, run_id):
        run = self.runs[run_id]
        over = self.now >= run["ends"]
        return {
            "id": run_id,
            "event": run["event"],
            "run_attempt": run["attempt"],
            "status": "completed" if over else "in_progress",
            "conclusion": run["conclusion"] if over else None,
        }

    def __call__(self, *cmd):
        self.calls.append(" ".join(cmd))
        said = self.calls[-1]
        if cmd[0] == "docker":
            return json.dumps({"digest": "sha256:1"}) if self.attested else self._fail()
        if cmd[:3] == ("gh", "attestation", "verify"):
            assert f"{REPO}/.github/workflows/ci.yml" in cmd and "oci://" + mod.CI_IMAGE + "@sha256:1" in cmd
            source, run_id = self.attested
            uri = f"https://github.com/{self.proven_repo}/actions/runs/{run_id}/attempts/1"
            certificate = {"sourceRepositoryDigest": source, "runInvocationURI": uri}
            return json.dumps([{"verificationResult": {"signature": {"certificate": certificate}}}])
        if self.broken:
            self.broken -= 1
            self._fail()
        if "/git/commits/" in said:
            return json.dumps({"tree": {"sha": self.trees.get(said.rsplit("/", 1)[1], TREE)}})
        if said.endswith("/commits/main"):
            return json.dumps({"sha": self.tip})
        if said.endswith("/rerun-failed-jobs"):
            run_id = int(said.split("/")[-2])
            seconds, jobs, conclusion = self.script.pop(0)
            self.add(run_id, jobs, ends=self.now + seconds, conclusion=conclusion, attempt=2)
            return ""
        if said.endswith("/dispatches"):
            seconds, jobs, conclusion = self.script.pop(0)
            if self.tip == SHA:
                self.add(900 + len(self.runs), jobs, ends=self.now + seconds, conclusion=conclusion)
            return ""
        if "/jobs?" in said:
            run = self._run(int(said.split("/runs/")[1].split("/")[0]))
            jobs = self.runs[run["id"]]["jobs"] if run["status"] == "completed" else {"linter": "success"}
            return json.dumps({"jobs": [{"name": n, "conclusion": c} for n, c in jobs.items()]})
        if "/workflows/ci.yml/runs?" in said:
            assert f"head_sha={SHA}" in said and "branch=main" in said
            return json.dumps({"workflow_runs": [self._run(i) for i in self.runs if i != 7]})
        if "/actions/runs/" in said:
            return json.dumps(self._run(int(said.rsplit("/", 1)[1])))
        raise AssertionError(said)

    def _fail(self):
        raise mod.CommandFailed("HTTP 502")

    def sleep(self, seconds):
        self.now += seconds

    def decide(self):
        return mod.Gate(REPO, SHA, TREE, run=self, sleep=self.sleep, clock=lambda: self.now).decide()

    def did(self, what):
        return sum(what in call for call in self.calls)


def test_two_green_pull_requests_that_break_each_other_do_not_ship():
    github = GitHub((300, RED, None), (300, RED, None))  # nothing ran on this commit; the tests fail, twice
    with pytest.raises(mod.Refused, match=r"pytest.*/actions/runs/900"):
        github.decide()
    assert github.did("/dispatches") == 1 and github.did("/rerun-failed-jobs") == 1


def test_the_pull_requests_own_run_counts_when_it_tested_this_very_tree():
    github = GitHub()
    github.attested = (MERGE, 7)
    github.add(7, event="pull_request")
    assert "/actions/runs/7" in github.decide()
    assert github.now == 0 and github.did("/dispatches") == 0


@pytest.mark.parametrize("why", ["another tree", "its tests failed", "a run of another repository"])
def test_a_proof_that_is_not_about_this_tree_passing_counts_for_nothing(why):
    github = GitHub((300, GREEN, None))
    github.attested = (MERGE, 7)
    github.add(7, RED if why == "its tests failed" else GREEN, event="pull_request")
    if why == "another tree":
        github.trees[MERGE] = "d" * 40
    if why == "a run of another repository":
        github.proven_repo = "someone/else"
    assert "/actions/runs/901" in github.decide()
    assert github.did("/dispatches") == 1


def test_a_run_on_main_that_passed_counts():
    github = GitHub()
    github.add(1)
    assert "/actions/runs/1" in github.decide()
    assert github.now == 0 and github.did("/dispatches") == 0


def test_a_run_already_going_is_waited_for_not_doubled():
    github = GitHub()
    github.add(1, ends=200)
    github.decide()
    assert 200 <= github.now < 230 and github.did("/dispatches") == 0


def test_a_failure_that_passes_when_run_again_ships():
    github = GitHub((240, GREEN, None))
    github.add(1, RED)
    github.decide()
    assert github.did("/runs/1/rerun-failed-jobs") == 1


def test_a_failure_already_run_again_is_refused_at_once():
    github = GitHub()
    github.add(1, RED, attempt=2)
    with pytest.raises(mod.Refused, match="skip_tests_reason"):
        github.decide()
    assert github.now == 0


def test_a_cancelled_run_tested_nothing():
    github = GitHub((300, GREEN, None))
    github.add(1, RED, conclusion="cancelled")
    github.decide()
    assert github.did("/dispatches") == 1


def test_the_nightly_run_counts_when_green_and_not_when_its_random_order_failed():
    github = GitHub((300, GREEN, None))
    github.add(1, RED, event="schedule")
    github.decide()
    assert github.did("/dispatches") == 1
    github = GitHub()
    github.add(1, event="schedule")
    github.decide()
    assert github.now == 0


def test_only_the_checks_named_decide():
    # The night's run is red as a whole when only its moved clock failed.
    github = GitHub()
    github.add(1, {**GREEN, "pytest-shifted-clock": "failure"}, event="schedule")
    github.decide()


def test_a_commit_main_has_left_behind_cannot_be_tested_and_says_what_to_do():
    github = GitHub()
    github.tip = "e" * 40
    with pytest.raises(mod.Refused, match="main has moved on.*[Dd]eploy again"):
        github.decide()
    assert github.did("/dispatches") == 0


def test_a_few_failed_reads_are_ridden_out_and_many_refuse():
    github = GitHub()
    github.add(1)
    github.broken = 3
    github.decide()
    github.broken = 1000
    with pytest.raises(mod.Refused, match="GitHub"):
        github.decide()


def test_a_run_that_never_ends_refuses_before_the_job_is_killed():
    github = GitHub()
    github.add(1, ends=10**9)
    with pytest.raises(mod.Refused, match="still running"):
        github.decide()
    limit = yaml.safe_load((WORKFLOWS / "deploy-labs.yml").read_text())["jobs"]["tested"]["timeout-minutes"]
    assert github.now < (limit - 2) * 60


def _main(monkeypatch, tmp_path, reason):
    summary = tmp_path / "summary"
    for name, value in dict(GITHUB_REPOSITORY=REPO, GITHUB_SHA=SHA, GITHUB_STEP_SUMMARY=summary).items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.setenv("SKIP_TESTS_REASON", reason)
    monkeypatch.setattr(mod, "run_command", lambda *cmd: TREE if cmd[0] == "git" else pytest.fail("asked GitHub"))
    return mod.main(), summary


def test_a_reason_ships_untested_and_is_written_on_the_run(monkeypatch, tmp_path, capsys):
    code, summary = _main(monkeypatch, tmp_path, "site is down,\n::error::this is the fix")
    assert code == 0
    assert "site is down, ::error::this is the fix" in summary.read_text()
    [line] = capsys.readouterr().out.splitlines()
    assert line.startswith("::warning::")


@pytest.mark.parametrize("reason", ["false", "no", "true", "-"])
def test_a_word_is_not_a_reason(monkeypatch, tmp_path, reason):
    assert _main(monkeypatch, tmp_path, reason)[0] == 1


def _workflow(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def test_nothing_goes_live_before_the_tests_are_known():
    jobs = _workflow("deploy-labs.yml")["jobs"]
    assert set(jobs["release"]["needs"]) == {"build", "tested"}
    assert "if" not in jobs["release"], "a condition here could release past a red gate"
    gate = jobs["tested"]
    assert gate["needs"] == "guard", "beside the build, so the wait overlaps it"
    assert "if" not in gate and "continue-on-error" not in gate
    # Its own lane: sharing the build's would have each cancel the other.
    assert gate["concurrency"] == {"group": "deploy-labs-tested", "cancel-in-progress": True}
    assert gate["permissions"] == {
        "contents": "read",
        "actions": "write",
        "packages": "read",
        "attestations": "read",
    }
    [step] = [s for s in gate["steps"] if "deploy_tested.py" in s.get("run", "")]
    assert "continue-on-error" not in step
    # Through the environment: an expression inside `run` would execute what was typed.
    assert step["env"]["SKIP_TESTS_REASON"] == "${{ inputs.skip_tests_reason }}" and "${{" not in step["run"]


def test_the_checks_it_waits_for_are_jobs_ci_runs_on_main():
    jobs = _workflow("ci.yml")["jobs"]
    for name in mod.CHECKS:
        assert jobs[name].get("name", name) == name, "the API reports a job by its display name"
        assert jobs[name].get("if", "always()") == "always()"
