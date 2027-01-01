"""A deploy is refused while an open issue labelled `deploy-hold` exists, naming it.

A deploy ships whatever main is, so a merged change that needs a chosen moment goes live in the next
session's deploy unless something stops that deploy.
"""

import os
import subprocess
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/deploy-labs.yml"


def _jobs():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def _run(tmp_path, gh):
    """Run the guard's step as Actions does, with this `gh` in place of the real one."""
    [step] = [s for s in _jobs()["guard"]["steps"] if "deploy-hold" in s.get("run", "")]
    assert set(step["env"]) == {"GH_TOKEN", "GH_REPO"}
    fake = tmp_path / "gh"
    fake.write_text(f'#!/bin/bash\necho "$@" >> {tmp_path}/args\n{gh}\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    done = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, timeout=30)
    return done, (tmp_path / "args").read_text()


def test_an_open_hold_refuses_the_deploy_and_is_named(tmp_path):
    done, asked = _run(tmp_path, "echo 'Redis switch: https://example.test/1'; echo 'Second: https://example.test/2'")
    assert done.returncode == 1
    # One annotation is one line: every hold has to be on it.
    [error] = [line for line in done.stdout.splitlines() if line.startswith("::error::")]
    assert "Redis switch: https://example.test/1" in error and "https://example.test/2" in error
    assert "--label deploy-hold" in asked and "--state open" in asked
    # Somebody who put the label on a pull request has held nothing, and has to be told so.
    assert "Only an open issue holds deploys" in error and "on a pull request does nothing" in error


def test_no_hold_lets_it_through(tmp_path):
    assert _run(tmp_path, "true")[0].returncode == 0


def test_issues_that_cannot_be_read_refuse_too(tmp_path):
    assert _run(tmp_path, "echo 'HTTP 403' >&2; exit 1")[0].returncode != 0


def test_the_guard_may_read_issues_and_everything_waits_for_it():
    jobs = _jobs()
    assert jobs["guard"]["permissions"] == {"contents": "read", "issues": "read"}
    assert jobs["build"]["needs"] == "guard"
    assert jobs["tested"]["needs"] == "guard"
    assert set(jobs["release"]["needs"]) == {"build", "tested"}
