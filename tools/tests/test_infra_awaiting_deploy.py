"""infra_awaiting_deploy must flag exactly the templates nothing deploys, under one stable title.

The title is the dedup key (a second merge comments on the open issue rather than opening
another), so it must come from infra_drift's own stack naming, and the template filter must
match the set infra_drift scans: a template it skips would merge silently, which is the
failure this tool exists to end.
"""

import importlib.util
import json
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "infra_awaiting_deploy.py"
_spec = importlib.util.spec_from_file_location("infra_awaiting_deploy", _SRC)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_only_top_level_labs_templates_count():
    files = [
        "infra/labs-monitoring.yml",
        "infra/README.md",
        "infra/labs-monitoring.yml",
        "infra/sub/labs-x.yml",
        "docs/PERFORMANCE_RUNBOOK.md",
        "infra/labs-observe-readonly.yml",
    ]
    assert mod.changed_templates(files) == [
        "infra/labs-monitoring.yml",
        "infra/labs-observe-readonly.yml",
    ]


def test_filter_covers_every_template_in_the_repo():
    on_disk = [f"infra/{p.name}" for p in (REPO_ROOT / "infra").glob("labs-*.yml")]
    assert on_disk, "no infra/labs-*.yml found; the path filter is checking nothing"
    assert mod.changed_templates(on_disk) == sorted(on_disk)


def test_title_uses_infra_drift_stack_names():
    assert mod.TITLE.format(stack=mod.infra_drift.stack_for("infra/labs-monitoring.yml")) == (
        "Deploy labs-jj-monitoring: merged template changes are not live on AWS"
    )
    assert "labs-jj-observe:" in mod.TITLE.format(stack=mod.infra_drift.stack_for("infra/labs-observe-readonly.yml"))


def test_body_names_the_commits_and_how_to_confirm():
    body = mod.issue_body(
        "o/r",
        "infra/labs-monitoring.yml",
        "labs-jj-monitoring",
        [("7466531700000", "monitoring: retune (#3321)")],
    )
    assert "- 746653170 monitoring: retune (#3321)" in body
    assert "python3 tools/infra_drift.py" in body
    assert "https://github.com/o/r/blob/main/infra/README.md#deploy" in body


def test_lookup_lists_issues_and_never_searches(monkeypatch):
    # Search lags a just-created issue: two merges seconds apart opened #3326 and #3327
    # for one stack. The lookup must read the listing, which is consistent.
    calls = []
    title = mod.TITLE.format(stack="labs-jj-monitoring")

    def fake_gh(*args):
        calls.append(args)
        issues = [{"number": 3327, "title": title}, {"number": 3326, "title": title}, {"number": 1, "title": "x"}]
        return json.dumps(issues)

    monkeypatch.setattr(mod, "_gh", fake_gh)
    assert mod._open_issue_number("o/r", title) == 3326
    assert not any("--search" in c for c in calls)


def test_no_exact_title_match_means_none():
    assert mod.matching_issue([{"number": 5, "title": "Deploy labs-jj-monitoring: other"}], "Deploy x") is None


def _result(stack, state="in_sync", stale=()):
    undeployed = [{"sha": "bbb222", "date": "2026-12-01", "subject": "s"}] if state == "behind" else []
    return {
        "template": f"infra/{stack}.yml",
        "stack": stack,
        "state": state,
        "deployed_sha": "aaa111",
        "undeployed": undeployed,
        "stale_parameters": [{"name": n, "live": "1", "default": "2"} for n in stale],
    }


def _confirm(monkeypatch, *, main="m1", fetched="m1", dry_run=False):
    """Run --close-deployed over one stack of each kind; returns (exit code, the gh calls that closed an issue)."""
    results = [
        _result("live"),
        _result("behind", "behind"),
        _result("stale", stale=["Threshold"]),
        _result("branch", "unknown"),
        _result("gone", "not_deployed"),
    ]
    issues = [{"number": n, "title": mod.TITLE.format(stack=r["stack"])} for n, r in enumerate(results, 10)]
    issues.append({"number": 99, "title": "Something about live"})
    closed = []

    def fake_gh(*args):
        if args[:2] == ("issue", "close"):
            closed.append(args)
            return ""
        return json.dumps({"sha": main} if args[0] == "api" else issues)

    monkeypatch.setattr(mod, "_gh", fake_gh)
    monkeypatch.setattr(mod.infra_drift, "_run", lambda cmd: fetched + "\n")
    monkeypatch.setattr(mod.infra_drift, "survey", lambda ref, profile: results)
    args = ["--repo", "o/r", "--close-deployed"] + (["--dry-run"] if dry_run else [])
    return mod.main(args), closed


def test_confirming_a_deploy_closes_only_the_issues_of_stacks_that_are_live(monkeypatch, capsys):
    code, closed = _confirm(monkeypatch)
    assert [c[2] for c in closed] == ["10"]
    assert code == 1  # others are still waiting
    out = capsys.readouterr().out
    assert "still open #11: behind behind, not deployed: bbb222" in out
    assert "still open #12: stale in_sync, STALE PARAM Threshold" in out


def test_a_checkout_behind_main_closes_nothing(monkeypatch, capsys):
    # The stack matches the main we fetched, but a merge we have not fetched is not deployed.
    code, closed = _confirm(monkeypatch, main="m2")
    assert (code, closed) == (2, [])
    assert "git fetch" in capsys.readouterr().err


def test_a_dry_run_closes_nothing(monkeypatch):
    assert _confirm(monkeypatch, dry_run=True)[1] == []


def test_the_issue_names_the_command_that_closes_it():
    body = mod.issue_body("o/r", "infra/labs-monitoring.yml", "labs-jj-monitoring", [("a" * 12, "x")])
    assert "infra_awaiting_deploy.py --repo o/r --close-deployed" in body
