#!/usr/bin/env python3
"""Labs background tasks that fail without paging anyone.

    python3 tools/worker_failures.py                # last 24 hours
    python3 tools/worker_failures.py --hours 168

Celery logs ``succeeded`` for any task that returns, and several of ours catch each item's
error and return it (``{'synced': [...], 'failed': {...}}``), so no alarm or error count sees
them. This reads the worker log for three things:

    returned failures   a task that "succeeded" while its result lists failures
    raised              a task that ended in an exception
    unregistered        a schedule that sends a task the worker does not have

Read-only (CloudWatch Logs Insights). AWS profile: --profile, else AWS_PROFILE, else labs-observe.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict

LOG_GROUP = "/ecs/labs-jj-worker"
REGION = "us-east-1"
LIMIT = 10000  # the most rows Logs Insights returns

# A result whose 'failed' / 'errors' holds something: a filled dict or list, or a count above 0.
FILLED = r"""'(?:failed|failures|errors)': (?:[\[{][^\]}]|[1-9])"""
QUERY = (
    "fields @timestamp, @message"
    f" | filter (@message like /succeeded in/ and @message like /{FILLED}/)"
    " or @message like /raised unexpected/"
    " or @message like /Received unregistered task of type/"
    f" | sort @timestamp desc | limit {LIMIT}"
)
_TASK = re.compile(r"Task ([\w.]+)\[")
_UNREGISTERED = re.compile(r"unregistered task of type '([\w.]+)'")
_RAISED = re.compile(r"raised unexpected: (.*)", re.S)


def classify(message: str) -> tuple[str, str, str] | None:
    """(kind, task, detail) of one log line, or None when it is not a failure."""
    found = _UNREGISTERED.search(message)
    if found:
        return "unregistered", found.group(1), ""
    task = _TASK.search(message)
    if not task:
        return None
    # The package was renamed; old schedule rows still use the first name for the same task.
    name = task.group(1).replace("commcare_connect.", "connect_labs.", 1)
    raised = _RAISED.search(message)
    if raised:
        return "raised", name, raised.group(1).strip()
    filled = re.search(FILLED, message)
    if filled and "succeeded in" in message:
        return "returned failures", name, message[filled.start() :].strip()
    return None


def summarize(rows: list[tuple[str, str]]) -> list[dict]:
    """Group ``(timestamp, message)`` rows by kind and task, most frequent first."""
    groups: dict[tuple[str, str], dict] = defaultdict(lambda: {"count": 0, "first": "", "last": "", "example": ""})
    for stamp, message in rows:
        hit = classify(message)
        if hit is None:
            continue
        kind, task, detail = hit
        group = groups[(kind, task)]
        group["count"] += 1
        group["first"] = min(group["first"] or stamp, stamp)
        if stamp >= group["last"]:
            group["last"], group["example"] = stamp, detail[:200]
    out = [{"kind": kind, "task": task, **group} for (kind, task), group in groups.items()]
    return sorted(out, key=lambda g: -g["count"])


def _aws(profile: str, *args: str) -> dict:
    cmd = ["aws", "--profile", profile, "--region", REGION, "--output", "json", "logs", *args]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if done.returncode:
        sys.exit(f"could not read the worker log: {done.stderr.strip()}")
    return json.loads(done.stdout)


def fetch(profile: str, hours: int) -> list[tuple[str, str]]:
    now = int(time.time())
    started = _aws(
        profile,
        "start-query",
        "--log-group-name",
        LOG_GROUP,
        "--start-time",
        str(now - hours * 3600),
        "--end-time",
        str(now),
        "--query-string",
        QUERY,
    )
    for _ in range(90):
        reply = _aws(profile, "get-query-results", "--query-id", started["queryId"])
        if reply["status"] == "Complete":
            rows = [{f["field"]: f["value"] for f in row} for row in reply["results"]]
            return [(r["@timestamp"], r["@message"]) for r in rows]
        if reply["status"] not in ("Scheduled", "Running"):
            sys.exit(f"the log query ended as {reply['status']}; nothing was read")
        time.sleep(2)
    sys.exit("the log query did not finish in 3 minutes; nothing was read. Try fewer --hours.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--profile", default=os.environ.get("AWS_PROFILE") or "labs-observe")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    rows = fetch(args.profile, args.hours)
    groups = summarize(rows)
    if args.json:
        print(json.dumps({"hours": args.hours, "truncated": len(rows) >= LIMIT, "groups": groups}, indent=2))
        return 0
    print(f"Worker task failures, last {args.hours}h ({len(rows)} log lines)")
    if len(rows) >= LIMIT:
        print(f"TRUNCATED at {LIMIT} lines: counts are low and the oldest failures are missing. Use fewer --hours.")
    for g in groups:
        print(f"\n{g['count']:>6}  {g['kind']}: {g['task']}\n        {g['first'][:16]} to {g['last'][:16]} UTC")
        if g["example"]:
            print(f"        {g['example']}")
    if not groups:
        print("None.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
