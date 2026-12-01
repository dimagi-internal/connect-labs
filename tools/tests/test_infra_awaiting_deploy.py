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
