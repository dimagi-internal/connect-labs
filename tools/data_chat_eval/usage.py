"""The usage tier: how the Data page and its tools did for real people, from labs' audit log.

Every query writes an ``explorer_query`` event with what it read, how long it took and how it
ended -- never its SQL or a row. This reads those events from CloudWatch with the AWS access of
whoever runs it (``labs-read`` is enough) and reports totals only: no person is named, and
no opportunity.

``covered_without_indicators`` is the number the indicator offer should bring down: queries over
opportunities whose indicators are defined, run without them. An opportunity counts as covered
when someone queried it with indicators available in the same window, or a registry on disk
names it, so the true number can only be higher.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import yaml

LOG_GROUPS = ("/ecs/labs-jj-web", "/ecs/labs-jj-worker")
REGISTRIES = Path(__file__).resolve().parents[2] / "connect_labs" / "semantic" / "registry"
#: CloudWatch returns at most this many rows; at the limit, days are missing and the run says so.
ROW_LIMIT = 10_000

#: One row per query: a query over twelve opportunities writes twelve events.
QUERY = r"""
filter @message like /"resource_type": ?"explorer_query"/
| parse @message /"semantic": ?"(?<semantic>[a-z_]+)"/
| parse @message /"sql_sha256": ?"(?<sql>[0-9a-f]+)"/
| parse @message /"username": ?"(?<who>[^"]*)"/
| parse @message /"source": ?"(?<source>[a-z_]+)"/
| parse @message /"opportunity_ids": ?\[(?<opps>[^\]]*)\]/
| parse @message /"workflow_id": ?(?<workflow>[0-9]+)/
| parse @message /"relations": ?\[(?<relations>[^\]]*)\]/
| parse @message /"error": ?"(?<error>[a-z_]+)"/
| parse @message /"elapsed_ms": ?(?<took>[0-9]+)/
| stats max(took) as ms
  by semantic, sql, who, source, opps, workflow, relations, error
| limit 10000
"""


class AWSError(RuntimeError):
    pass


def _aws(*args: str, profile: str | None, region: str) -> dict:
    command = ["aws", *args, "--region", region, "--output", "json", *(["--profile", profile] if profile else [])]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise AWSError(done.stderr.strip()[:400])
    return json.loads(done.stdout)


def fetch(
    days: int, *, profile: str | None = None, region: str = "us-east-1", until: float | None = None
) -> list[dict]:
    end = int(until or time.time())
    window = ("--start-time", str(end - days * 86400), "--end-time", str(end))
    started = _aws(
        *("logs", "start-query", "--log-group-names", *LOG_GROUPS, *window, "--query-string", QUERY),
        profile=profile,
        region=region,
    )
    while True:
        got = _aws("logs", "get-query-results", "--query-id", started["queryId"], profile=profile, region=region)
        if got["status"] not in ("Running", "Scheduled"):
            break
        time.sleep(1.5)
    if got["status"] != "Complete":
        raise AWSError(f"the log query ended {got['status']}")
    return [{f["field"]: f["value"] for f in row if f["field"] != "@ptr"} for row in got["results"]]


def _ids(row: dict) -> frozenset[int]:
    return frozenset(int(x) for x in re.findall(r"\d+", row.get("opps") or ""))


def registry_opportunities(root: Path = REGISTRIES) -> set[int]:
    found: set[int] = set()
    for path in root.glob("*/deployment.y*ml"):
        found |= {int(k) for k in (yaml.safe_load(path.read_text()) or {}).get("llo_map") or {}}
    return found


def _reads(row: dict) -> str:
    """The heaviest kind of table a query read."""
    names = re.findall(r'"([^"]+)"', row.get("relations") or "")
    for prefix, kind in (("sem_", "indicators"), ("t_", "saved tables"), ("p_", "pipelines")):
        if any(n.startswith(prefix) for n in names):
            return kind
    return "visits"


def percentile(values: list[float], share: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(share * len(ordered)))])


def summarise(rows: list[dict], *, ours: set[str] = frozenset(), covered: set[int] | None = None) -> dict:
    """Totals of ``rows``, leaving out the test accounts in ``ours``. Counts distinct queries: the
    same SQL run again by the same person over the same data is one."""
    people = [r for r in rows if r.get("who") not in ours]
    known = set(covered or ())
    for r in people:
        if r.get("semantic") == "offered":
            known |= _ids(r)
    queries: dict[tuple, dict] = {}
    for r in people:
        key = (r.get("who"), r.get("sql"), r.get("opps"), r.get("workflow"))
        kept = queries.setdefault(key, r)
        if r.get("error") and not kept.get("error"):
            queries[key] = r
    every = list(queries.values())
    without = [q for q in every if q.get("semantic") != "offered" and not q.get("workflow")]
    missed = [q for q in without if _ids(q) & known]
    failed = [q for q in every if q.get("error")]
    times: dict[str, list[float]] = {}
    for q in every:
        if q.get("ms") and not q.get("error"):
            times.setdefault(_reads(q), []).append(float(q["ms"]))
    return {
        "queries": len(every),
        "people": len({q.get("who") for q in every}),
        # One person's afternoon can be most of a window: a share that leans on them says little.
        "most_by_one_person": max(Counter(q.get("who") for q in every).values(), default=0),
        "by_source": dict(Counter(q.get("source") or "unknown" for q in every)),
        "with_indicators_available": sum(q.get("semantic") == "offered" for q in every),
        "read_indicators": sum(_reads(q) == "indicators" for q in every),
        "without_a_workflow": len(without),
        "covered_without_indicators": len(missed),
        "failed": len(failed),
        "failed_by_cause": dict(Counter(q["error"] for q in failed).most_common()),
        "ms": {
            kind: {"queries": len(v), "median": percentile(v, 0.5), "p95": percentile(v, 0.95)}
            for kind, v in sorted(times.items())
        },
    }


def run(days: int, *, profile: str | None = None, ours: set[str] = frozenset()) -> dict:
    rows = fetch(days, profile=profile)
    return {
        "tier": "usage",
        "when": datetime.now(UTC).isoformat(timespec="seconds"),
        "days": days,
        "complete": len(rows) < ROW_LIMIT,
        **summarise(rows, ours=ours, covered=registry_opportunities()),
    }


def compare(now: dict, before: dict) -> list[str]:
    """Shares, not counts: two windows rarely hold the same number of queries."""

    def share(r, key, of):
        return round(100 * r[key] / r[of]) if r.get(of) else 0

    out = []
    for key, of in (
        ("covered_without_indicators", "queries"),
        ("read_indicators", "queries"),
        ("failed", "queries"),
    ):
        a, b = share(before, key, of), share(now, key, of)
        out.append(f"{key.replace('_', ' ')}: {a}% -> {b}% of {of} ({before[key]} -> {now[key]})")
    return out


def text(result: dict) -> str:
    q = result["queries"]
    lines = [
        f"{q} queries by {result['people']} people in {result['days']} days"
        + ("" if result["complete"] else " (INCOMPLETE: the log query hit its row limit; use fewer days)"),
        f"  most by one person: {result['most_by_one_person']}; by source: {result['by_source']}",
        f"  indicators available: {result['with_indicators_available']}; read: {result['read_indicators']}",
        f"  no workflow chosen: {result['without_a_workflow']}, of which at least "
        f"{result['covered_without_indicators']} over opportunities whose indicators are defined",
        f"  failed: {result['failed']} {result['failed_by_cause']}",
    ]
    lines += [f"  {k}: median {v['median']} ms, p95 {v['p95']} ms ({v['queries']})" for k, v in result["ms"].items()]
    return "\n".join(lines)
