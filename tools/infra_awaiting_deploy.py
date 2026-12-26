#!/usr/bin/env python3
"""Open one GitHub issue per hand-deployed infra stack that a push to main changed.

Every `infra/labs-*.yml` is applied by hand (infra/README.md § Deploy); merging its PR
changes nothing on AWS. `tools/infra_drift.py` can tell you a stack is BEHIND, but only
if someone thinks to run it, and nobody does at the moment it matters: the merge. So a
merged alarm fix keeps paging on its old rule while its PR reads as done. That happened
twice in November 2026: three `labs-jj-monitoring` changes sat undeployed for days, and
then the free-storage retune (#3321) merged while the alarm kept firing at its old 20 GiB
threshold through two app deploys, because `deploy-labs` does not touch `infra/`.

This runs on every push to main that touches a template (`.github/workflows/
infra-awaiting-deploy.yml`) and leaves a durable, visible owner: an open issue per stack,
titled exactly `TITLE`, that says the change is not live and how to make it live. A later
merge to the same template adds a comment to the open issue instead of a second one.

That push run is GitHub only: it needs no AWS credentials, so it cannot itself prove the
stack is behind; it reports the one fact it is sure of, that main changed a template
nothing deploys.

`--close-deployed` is the other half, run after a deploy to confirm it: it reads every
stack (`infra_drift`, read-only) and closes the issue of each one whose merged changes are
all live. Closing was left to whoever deployed, as a step of its own, and it was not done:
on 2026-12-26, 8 of the 9 open issues were for stacks already in sync, so the one real gap
read like the rest.

  python3 tools/infra_awaiting_deploy.py --repo OWNER/REPO --before SHA --after SHA [--dry-run]
  python3 tools/infra_awaiting_deploy.py --repo OWNER/REPO --close-deployed [--profile P] [--dry-run]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

_DRIFT = Path(__file__).resolve().parent / "infra_drift.py"
_spec = importlib.util.spec_from_file_location("infra_drift", _DRIFT)
infra_drift = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(infra_drift)

TITLE = "Deploy {stack}: merged template changes are not live on AWS"
TEMPLATE_RE = re.compile(r"infra/labs-[^/]+\.yml")


def changed_templates(files: list[str]) -> list[str]:
    """The hand-deployed templates among a push's changed files (the set infra_drift scans)."""
    return sorted({f for f in files if TEMPLATE_RE.fullmatch(f)})


def commit_lines(commits: list[tuple[str, str]]) -> str:
    return "\n".join(f"- {sha[:9]} {subject}" for sha, subject in commits)


def issue_body(repo: str, template: str, stack: str, commits: list[tuple[str, str]]) -> str:
    readme = f"https://github.com/{repo}/blob/main/infra/README.md#deploy"
    return (
        f"`{template}` changed on main, and **nothing deploys it**: templates under `infra/` "
        f"are applied by hand ([infra/README.md § Deploy]({readme})). Until someone runs that "
        f"deploy, AWS keeps running the old `{stack}` template, so an alarm or IAM fix in it "
        "is not in effect yet, whatever its PR says.\n\n"
        f"Merged and not deployed:\n{commit_lines(commits)}\n\n"
        "To make it live: follow § Deploy (carry existing parameters forward and review the "
        "change set before executing). Run `python3 tools/infra_drift.py` first: a changed "
        "parameter `Default` is NOT applied by carrying parameters forward, and it prints the "
        "override to pass for each `STALE PARAM`.\n"
        f"To confirm: `python3 tools/infra_awaiting_deploy.py --repo {repo} --close-deployed` closes this issue "
        f"once `{stack}` is `in sync` with no `STALE PARAM`, and says what is missing if it is not.\n\n"
        "Later merges to the same template are added below as comments. "
        "(Opened by `tools/infra_awaiting_deploy.py`.)"
    )


def comment_body(template: str, commits: list[tuple[str, str]]) -> str:
    return f"Another change to `{template}` merged and is not deployed:\n{commit_lines(commits)}"


def _gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def _open_issue_number(repo: str, title: str) -> int | None:
    # List, never `--search`: search reads GitHub's index, which lags a just-created issue,
    # so two merges seconds apart each "found nothing" and opened #3326 and #3327 for one
    # stack. The plain listing reads the issues themselves.
    return matching_issue(_open_issues(repo), title)


def matching_issue(issues: list[dict], title: str) -> int | None:
    """The oldest open issue whose title is exactly `title` (the dedup key), else None."""
    exact = [i["number"] for i in issues if i["title"] == title]
    return min(exact) if exact else None


def _open_issues(repo: str) -> list[dict]:
    return json.loads(
        _gh("issue", "list", "--repo", repo, "--state", "open", "--limit", "1000", "--json", "number,title")
    )


def closable(issues: list[dict], results: list[dict]) -> list[tuple[int, dict]]:
    """The open awaiting-deploy issues whose stack has everything merged live, with that stack's result."""
    by_title = {TITLE.format(stack=r["stack"]): r for r in results if infra_drift.live(r)}
    return sorted(((i["number"], by_title[i["title"]]) for i in issues if i["title"] in by_title), key=lambda x: x[0])


def close_deployed(repo: str, profile: str, dry_run: bool) -> int:
    """Close the issue of every stack that is live. Exit 0 when none is left open, 1 when some are, 2 unread."""
    # The issues first: one opened by a merge after this listing is never closed by what we read next.
    issues = _open_issues(repo)
    here = infra_drift._run(["git", "-C", str(infra_drift.REPO), "rev-parse", "origin/main"]).strip()
    main_now = json.loads(_gh("api", f"repos/{repo}/commits/main"))["sha"]
    if here != main_now:
        print(
            f"origin/main here is {here[:9]}, on GitHub it is {main_now[:9]}: a merge you have not fetched "
            "would read as deployed. Run `git fetch origin` and try again.",
            file=sys.stderr,
        )
        return 2
    try:
        results = infra_drift.survey(main_now, profile)
    except (subprocess.CalledProcessError, RuntimeError, FileNotFoundError) as exc:
        print(f"could not read AWS: {(getattr(exc, 'stderr', '') or str(exc)).strip()}", file=sys.stderr)
        return 2

    done = closable(issues, results)
    for number, r in done:
        print(f"close #{number}: {r['stack']} is live at {r['deployed_sha']}")
        if not dry_run:
            text = (
                f"Live: `{r['stack']}` runs `{r['template']}` as of {r['deployed_sha']}, the last change to it on "
                f"main ({main_now[:9]}), with no `STALE PARAM`. (`tools/infra_awaiting_deploy.py --close-deployed`)"
            )
            _gh("issue", "close", str(number), "--repo", repo, "--comment", text)
    closed, titles = {n for n, _ in done}, {TITLE.format(stack=r["stack"]): r for r in results}
    left = [(i["number"], titles[i["title"]]) for i in issues if i["title"] in titles and i["number"] not in closed]
    for number, r in left:
        missing = ", ".join(u["sha"] for u in r["undeployed"])
        stale = ", ".join(p["name"] for p in r["stale_parameters"])
        print(
            f"still open #{number}: {r['stack']} {r['state']}"
            + (f", not deployed: {missing}" if missing else "")
            + (f", STALE PARAM {stale}" if stale else "")
        )
    return 1 if left else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--before")
    ap.add_argument("--after")
    ap.add_argument("--close-deployed", action="store_true", help="close the issue of every stack that is live")
    ap.add_argument("--profile", default=infra_drift.DEFAULT_PROFILE, help="AWS profile --close-deployed reads with")
    ap.add_argument("--dry-run", action="store_true", help="print what it would do; write nothing")
    args = ap.parse_args(argv)
    if args.close_deployed:
        return close_deployed(args.repo, args.profile, args.dry_run)
    if not (args.before and args.after):
        ap.error("--before and --after are needed, unless --close-deployed")

    cmp = json.loads(_gh("api", f"repos/{args.repo}/compare/{args.before}...{args.after}"))
    files = [f["filename"] for f in cmp.get("files", [])]
    commits = [(c["sha"], c["commit"]["message"].splitlines()[0]) for c in cmp.get("commits", [])]

    templates = changed_templates(files)
    if not templates:
        print("no hand-deployed infra template changed")
        return 0

    for template in templates:
        stack = infra_drift.stack_for(template)
        title = TITLE.format(stack=stack)
        number = _open_issue_number(args.repo, title)
        if number is None:
            body = issue_body(args.repo, template, stack, commits)
            print(f"open issue: {title}\n{body}\n")
            if not args.dry_run:
                print(_gh("issue", "create", "--repo", args.repo, "--title", title, "--body", body))
        else:
            body = comment_body(template, commits)
            print(f"comment on #{number}: {body}\n")
            if not args.dry_run:
                _gh("issue", "comment", str(number), "--repo", args.repo, "--body", body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
