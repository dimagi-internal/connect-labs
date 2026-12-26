"""A run a newer push cancelled must stop: the new run waits for it."""

from pathlib import Path

import yaml

CI = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"


def test_no_step_keeps_running_after_a_cancel():
    jobs = yaml.safe_load(CI.read_text())["jobs"]
    kept = [
        f"{job}: {step.get('name')}"
        for job, spec in jobs.items()
        for step in spec.get("steps", [])
        if "always()" in str(step.get("if", ""))
    ]
    assert kept == [], "use !cancelled(), which still runs after a failure"


def test_the_required_check_still_reports_when_cancelled():
    # A skipped required check counts as passed, so this job alone keeps always().
    assert yaml.safe_load(CI.read_text())["jobs"]["pytest"]["if"] == "always()"
