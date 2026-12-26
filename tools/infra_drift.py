#!/usr/bin/env python3
"""Which hand-deployed labs stacks are running a template older than main?

Every `infra/labs-*.yml` is deployed by hand (`aws cloudformation deploy`, see
infra/README.md); nothing deploys it when its PR merges. So a merged template
fix can sit undeployed indefinitely while everyone reads the PR as "done".
It happened: `labs-jj-monitoring` was last deployed 2026-11-17, and three
merged changes to it (#3144 on 11-19, #3243 on 11-23, #3255 on 11-24) never
reached AWS. The RDS-connections alarm kept paging on its old 300s rule for
days after its fix merged, and nothing said so.

How it decides (exact, not a timestamp guess): it fetches each stack's
deployed template body (`GetTemplate --template-stage Original`, which is the
text `deploy` uploaded) and walks the template's git history on the ref until
it finds the commit whose file is byte-identical (line endings and trailing
whitespace normalised). Then:

  in sync         the deployed body is the ref's file
  BEHIND n        it matches an older commit; the n commits after it are
                  merged but not deployed (listed)
  UNKNOWN         it matches no commit on the ref: deployed from a branch or
                  a hand-edited copy. Read it before deploying over it.
  NOT DEPLOYED    no such stack

The body is not the whole answer. A change to a parameter's `Default` never reaches a
stack that already exists: every update keeps the stored value (`UsePreviousValue`,
and `aws cloudformation deploy` does the same on its own). So the free-storage retune
(#3321, 20 GiB -> 8 GiB, a Default) would still have paged at 20 GiB after a clean
deploy, with the body matching. Each stack's live values are therefore compared too:

  STALE PARAM     the live value is an EARLIER Default of that parameter, not the
                  ref's: pass the printed override in the deploy

A live value that was never a Default is an operator's choice and is not reported.

Exit 0 when every stack is in sync, 1 when any is BEHIND, UNKNOWN or STALE, 2 when
it could not read AWS or git. Read-only: it runs as `labs-observe`, which is
allowed `cloudformation:GetTemplate`/`DescribeStacks` and nothing that
writes; `--profile` or env LABS_PERF_PROFILE overrides.

  python3 tools/infra_drift.py               # every infra/labs-*.yml vs origin/main
  python3 tools/infra_drift.py --ref HEAD    # vs your checkout
  python3 tools/infra_drift.py --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DEFAULT_PROFILE = os.environ.get("LABS_PERF_PROFILE", "labs-observe")
REGION = "us-east-1"
REPO = Path(__file__).resolve().parents[1]

#: Templates whose stack is not `labs-jj-<name minus the labs- prefix>`.
STACK_OVERRIDES = {
    "labs-observe-readonly.yml": "labs-jj-observe",
}


def stack_for(template: str) -> str:
    """`infra/labs-monitoring.yml` -> `labs-jj-monitoring` (infra/README.md's naming)."""
    name = Path(template).name
    if name in STACK_OVERRIDES:
        return STACK_OVERRIDES[name]
    return "labs-jj-" + name[len("labs-") : -len(".yml")]


_NON_ASCII = re.compile(r"[^\x00-\x7f]")


def normalise(text: str) -> str:
    """Compare what matters: CRLF vs LF and trailing whitespace are not a change.

    Every non-ASCII character also folds to `?`, on BOTH sides. A deploy run from a
    non-UTF-8 shell uploads each one as a literal `?` (CloudFormation stores
    `guardrails ? first slice` for the repo's `guardrails — first slice`), so
    without this a stack deployed from that machine matches no commit at all and
    reads UNKNOWN. That was 10 of 14 labs stacks on 2026-11-28.
    """
    text = _NON_ASCII.sub("?", text.replace("\r\n", "\n"))
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def match_history(deployed: str, history: list[tuple[str, str, str]]) -> dict:
    """Place `deployed` in `history`: (sha, date, subject, file_text) tuples, newest first.

    Returns {"state": in_sync|behind|unknown, "deployed_sha", "undeployed": [...]}.
    """
    want = normalise(deployed)
    for i, (sha, date, subject, text) in enumerate(history):
        if normalise(text) == want:
            if i == 0:
                return {"state": "in_sync", "deployed_sha": sha, "undeployed": []}
            return {
                "state": "behind",
                "deployed_sha": sha,
                "undeployed": [{"sha": s, "date": d, "subject": subj} for s, d, subj, _ in history[:i]],
            }
    return {"state": "unknown", "deployed_sha": None, "undeployed": []}


_PARAM = re.compile(r"^  (\w+):\s*(?:#.*)?$")
_DEFAULT = re.compile(r"^    Default:\s*(.*)$")


def parameter_defaults(text: str) -> dict[str, str]:
    """`Parameters:` name -> Default, as the string CloudFormation stores.

    Read by indentation, not YAML: the templates carry `!Ref`-style tags a plain loader
    rejects, and this tool is stdlib-only. Parameters without a Default are absent.
    """
    out: dict[str, str] = {}
    inside, name = False, None
    for line in text.replace("\r\n", "\n").split("\n"):
        if line and not line[0].isspace() and not line.startswith("#"):
            inside, name = line.startswith("Parameters:"), None
        elif not inside:
            continue
        elif m := _PARAM.match(line):
            name = m.group(1)
        elif name and (m := _DEFAULT.match(line)):
            raw = m.group(1).strip()
            if raw[:1] in ("'", '"'):
                out[name] = raw[1 : raw.index(raw[0], 1)]
            else:
                out[name] = re.split(r"\s+#", raw)[0]
    return out


def stale_parameters(live: dict[str, str], history: list[tuple[str, str, str, str]]) -> list[dict]:
    """Live values that are a superseded Default. `history` is newest first, as in match_history."""
    if not history:
        return []
    current = parameter_defaults(history[0][3])
    older = [parameter_defaults(text) for _, _, _, text in history[1:]]
    return [
        {"name": name, "live": live[name], "default": default}
        for name, default in sorted(current.items())
        if name in live and live[name] != default and any(d.get(name) == live[name] for d in older)
    ]


def _run(cmd: list[str]) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def git_history(ref: str, path: str, limit: int) -> list[tuple[str, str, str, str]]:
    log = _run(["git", "-C", str(REPO), "log", ref, f"-{limit}", "--format=%h%x09%cI%x09%s", "--", path])
    out = []
    for line in filter(None, log.splitlines()):
        sha, date, subject = line.split("\t", 2)
        try:
            text = _run(["git", "-C", str(REPO), "show", f"{sha}:{path}"])
        except subprocess.CalledProcessError:
            continue  # the commit deleted or renamed it
        out.append((sha, date[:10], subject, text))
    return out


def deployed_template(stack: str, profile: str) -> str | None:
    """The body `deploy` uploaded, or None when the stack does not exist."""
    proc = subprocess.run(
        [
            "aws",
            "cloudformation",
            "get-template",
            "--profile",
            profile,
            "--region",
            REGION,
            "--stack-name",
            stack,
            "--template-stage",
            "Original",
            "--output",
            "json",
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        if "does not exist" in proc.stderr:
            return None
        raise RuntimeError(f"get-template {stack}: {proc.stderr.strip()}")
    body = json.loads(proc.stdout)["TemplateBody"]
    # JSON output keeps UTF-8 intact (text output turns an em dash into '?', which
    # would never match). A JSON-format template comes back already parsed.
    return body if isinstance(body, str) else json.dumps(body, indent=2)


def deployed_parameters(stack: str, profile: str) -> dict[str, str]:
    cmd = ["aws", "cloudformation", "describe-stacks", "--profile", profile, "--region", REGION]
    out = json.loads(_run([*cmd, "--stack-name", stack, "--output", "json"]))
    return {p["ParameterKey"]: p.get("ParameterValue", "") for p in out["Stacks"][0].get("Parameters", [])}


def templates(ref: str) -> list[str]:
    names = _run(["git", "-C", str(REPO), "ls-tree", "--name-only", ref, "infra/"]).split()
    return sorted(n for n in names if Path(n).name.startswith("labs-") and n.endswith(".yml"))


#: Stacks read at once. Each is two AWS CLI starts, which one after another took over two minutes on a busy machine.
READERS = 6


def _stack_state(path: str, ref: str, profile: str, history_limit: int) -> dict:
    stack = stack_for(path)
    body = deployed_template(stack, profile)
    if body is None:
        res = {"state": "not_deployed", "deployed_sha": None, "undeployed": []}
        return {"template": path, "stack": stack, **res, "stale_parameters": []}
    history = git_history(ref, path, history_limit)
    res = match_history(body, history)
    stale = stale_parameters(deployed_parameters(stack, profile), history)
    return {"template": path, "stack": stack, **res, "stale_parameters": stale}


def survey(ref: str, profile: str, history_limit: int = 60) -> list[dict]:
    """Every template on `ref` with the state of its stack, in template order: what `main` prints."""
    with ThreadPoolExecutor(READERS) as pool:
        return list(pool.map(lambda path: _stack_state(path, ref, profile, history_limit), templates(ref)))


def live(result: dict) -> bool:
    """Is everything merged for this stack on AWS: the ref's body, and no superseded parameter value?"""
    return result["state"] == "in_sync" and not result["stale_parameters"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ref", default="origin/main", help="git ref to compare against")
    ap.add_argument("--profile", default=DEFAULT_PROFILE)
    ap.add_argument("--history", type=int, default=60, help="how many commits of each template to search (default 60)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        results = survey(args.ref, args.profile, args.history)
    except (subprocess.CalledProcessError, RuntimeError, FileNotFoundError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        print(f"infra_drift: could not read: {detail.strip()}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        label = {"in_sync": "in sync", "behind": "BEHIND", "unknown": "UNKNOWN", "not_deployed": "NOT DEPLOYED"}
        for r in results:
            line = f"{label[r['state']]:<12} {r['stack']:<28} {r['template']}"
            if r["state"] == "behind":
                line += f"  (deployed {r['deployed_sha']}, {len(r['undeployed'])} merged since)"
            print(line)
            for u in r["undeployed"]:
                print(f"               {u['date']} {u['sha']} {u['subject']}")
            if r["state"] == "unknown":
                print(
                    "               deployed body matches no commit on "
                    f"{args.ref}: diff it before deploying over it"
                )
            for p in r["stale_parameters"]:
                print(
                    f"               STALE PARAM {p['name']}: live {p['live']}, template default now {p['default']}. "
                    "A deploy keeps the live value unless you override it:"
                )
                print(f"                 ParameterKey={p['name']},ParameterValue={p['default']}")
    return 1 if any(r["state"] in ("behind", "unknown") or r["stale_parameters"] for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
