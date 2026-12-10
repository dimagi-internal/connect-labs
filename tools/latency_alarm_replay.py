#!/usr/bin/env python3
"""Replay latency alarm rules against every labs web request of the last N days.

    python3 tools/latency_alarm_replay.py --days 14
    python3 tools/latency_alarm_replay.py --days 30 --rules p95:3of5@300 slow:3of10@60:2 --json

Sibling of `alarm_rule_replay.py`, which replays rules over a per-minute MAXIMUM
series. That cannot work for `labs-jj-alb-latency-high`: its statistic is a p95 over
a 5-minute bucket, and a bucket's p95 cannot be rebuilt from five per-minute p95s
(or maxima). So this tool reads the requests themselves -- one line per ALB request
in `/labs-jj/observe/alb-requests`, labs' target group only, 30-day retention -- and
recomputes each bucket exactly, wherever CloudWatch's sliding evaluation puts it.

Rule grammar (both evaluated every minute with sliding buckets, as CloudWatch does;
see `alarm_rule_replay.replay` for the measurement that showed buckets slide):

    p95:MofN@P[:THRESH[:MINREQ]]   p95 of target_s in each P-second bucket > THRESH
                                   (default 10s), and 0 when the bucket has fewer
                                   than MINREQ requests (default 40) -- the live
                                   alarm's `IF(n >= 40, p95, 0)` gate.
    slow:MofN@P[:K[:SLOW]]         at least K requests (default 1) in the bucket
                                   took longer than SLOW seconds (default 10).

`slow:5of20@60:2` IS the live alarm (CloudWatch `TC(10:)` on TargetResponseTime,
threshold 1.5 because TC interpolates at the range edge: a true 2 reads ~1.85).
`p95:3of5@300` is the alarm it replaced. Replays are printed beside the real alarm
history (`describe-alarm-history`), so the instrument is checked before any
candidate is believed: if the replay of whichever rule was live in the window does
not reproduce the real pages, the replay is wrong, not the alarm.

Traps it absorbs:
  1. Logs Insights returns at most 10,000 rows per query. A chunk that comes back
     with exactly 10,000 rows is truncated, so it is split in half and re-read --
     a truncated read looks like a quiet system.
  2. `target_s` is -1 when the ALB never got a response from a target (no
     target, connection refused). TargetResponseTime does not count those, so
     neither does this.
  3. AWS renders alarm-history timestamps in the caller's local zone; they are
     parsed with their offset, never sliced.
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

LOG_GROUP = "/labs-jj/observe/alb-requests"
TARGET_GROUP = "labs-jj-target-group"
ALARM = "labs-jj-alb-latency-high"
# The alarm as it stood until 2026-12-08, and as it stands now (infra/labs-monitoring.yml
# TargetLatencyHighAlarm). Replaying the OLD rule is what calibrates this tool: over the
# 30 days to 2026-12-08 it reproduced all 10 real pages, each ~2 minutes early.
OLD_RULE = "p95:3of5@300:10:40"
LIVE_RULE = "slow:5of20@60:2:10"
DEFAULT_RULES = [
    OLD_RULE,
    LIVE_RULE,
    "slow:6of20@60:2:10",
    "slow:5of15@60:2:10",
    "slow:4of15@60:2:10",
    "slow:5of15@60:1:10",
]
INSIGHTS_CAP = 10_000


@dataclass
class Rule:
    kind: str  # "p95" | "slow"
    m: int
    n: int
    period: int
    threshold: float  # p95: seconds. slow: minimum count of slow requests.
    param: float  # p95: minimum requests (gate). slow: seconds that count as slow.
    text: str = ""
    fires: list[datetime] = field(default_factory=list)

    def bucket_breaches(self, times: list[datetime], values: list[float], start: datetime, end: datetime) -> bool:
        lo = bisect.bisect_left(times, start)
        hi = bisect.bisect_left(times, end)
        bucket = values[lo:hi]
        if self.kind == "p95":
            if len(bucket) < self.param:
                return False
            return percentile(sorted(bucket), 95) > self.threshold
        return sum(1 for v in bucket if v > self.param) >= self.threshold


def parse_rule(text: str) -> Rule:
    match = re.fullmatch(r"(p95|slow):(\d+)of(\d+)@(\d+)(?::([\d.]+))?(?::([\d.]+))?", text.strip())
    if not match:
        sys.exit(f"bad rule {text!r}; expected e.g. p95:3of5@300 or slow:3of10@60:2")
    kind, m, n, period, a, b = match.groups()
    m, n, period = int(m), int(n), int(period)
    if m > n:
        sys.exit(f"bad rule {text!r}: M ({m}) cannot exceed N ({n})")
    if period % 60:
        sys.exit(f"bad rule {text!r}: period must be a multiple of 60")
    if kind == "p95":
        threshold, param = float(a or 10), float(b or 40)
    else:
        threshold, param = float(a or 1), float(b or 10)
    return Rule(kind, m, n, period, threshold, param, text=text)


def percentile(sorted_values: list[float], pct: float) -> float:
    """Nearest-rank percentile, the definition CloudWatch documents for pNN."""
    if not sorted_values:
        return 0.0
    rank = max(1, math.ceil(pct / 100 * len(sorted_values)))
    return sorted_values[rank - 1]


def replay(rule: Rule, requests: list[tuple[datetime, float]], start: datetime, end: datetime) -> Rule:
    """Every minute in [start, end), score the N buckets ending at that minute and record
    each OK->ALARM transition. Buckets slide with the evaluation, as CloudWatch's do."""
    times = [t for t, _ in requests]
    values = [v for _, v in requests]
    span = timedelta(seconds=rule.period)
    alarming = False
    rule.fires = []
    t = start + span * rule.n
    while t <= end:
        breaching = sum(
            1 for k in range(rule.n) if rule.bucket_breaches(times, values, t - span * (k + 1), t - span * k)
        )
        if breaching >= rule.m:
            if not alarming:
                rule.fires.append(t)
                alarming = True
        else:
            alarming = False
        t += timedelta(minutes=1)
    return rule


def episodes(fires: list[datetime], gap: timedelta = timedelta(minutes=60)) -> list[list[datetime]]:
    """Group pages less than `gap` apart: one slow spell, however many pages it sent."""
    groups: list[list[datetime]] = []
    for f in sorted(fires):
        if groups and f - groups[-1][-1] < gap:
            groups[-1].append(f)
        else:
            groups.append([f])
    return groups


def _aws(args: list[str], profile: str) -> dict:
    proc = subprocess.run(
        ["aws", *args, "--profile", profile, "--region", "us-east-1", "--output", "json"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        sys.exit(f"aws {args[0]} {args[1]} failed:\n{proc.stderr.strip()}")
    return json.loads(proc.stdout or "{}")


def _utc(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _insights(start: datetime, end: datetime, profile: str) -> list[tuple[datetime, float, str]]:
    query = (
        f'filter target_group = "{TARGET_GROUP}" and target_s >= 0 '
        f"| fields time, target_s, route | sort time asc | limit {INSIGHTS_CAP}"
    )
    qid = _aws(
        [
            "logs",
            "start-query",
            "--log-group-name",
            LOG_GROUP,
            "--start-time",
            str(int(start.timestamp())),
            "--end-time",
            str(int(end.timestamp())),
            "--query-string",
            query,
        ],
        profile,
    )["queryId"]
    for _ in range(120):
        result = _aws(["logs", "get-query-results", "--query-id", qid], profile)
        if result.get("status") in ("Complete", "Failed", "Cancelled", "Timeout"):
            break
        time.sleep(2)
    if result.get("status") != "Complete":
        sys.exit(f"Logs Insights query {qid} ended {result.get('status')} for {_iso(start)}..{_iso(end)}")
    rows = []
    for row in result.get("results", []):
        fields = {f["field"]: f["value"] for f in row}
        if "time" in fields and "target_s" in fields:
            rows.append((_utc(fields["time"]), float(fields["target_s"]), fields.get("route", "")))
    return rows


def fetch_requests(
    start: datetime, end: datetime, profile: str, chunk: timedelta
) -> list[tuple[datetime, float, str]]:
    """Every labs web request in [start, end). A capped chunk is split, never trusted (trap 1)."""
    out: list[tuple[datetime, float, str]] = []
    pending = []
    cursor = start
    while cursor < end:
        pending.append((cursor, min(cursor + chunk, end)))
        cursor += chunk
    while pending:
        a, b = pending.pop(0)
        rows = _insights(a, b, profile)
        if len(rows) >= INSIGHTS_CAP:
            if b - a <= timedelta(minutes=2):
                sys.exit(f"over {INSIGHTS_CAP} requests in {_iso(a)}..{_iso(b)}; cannot split further")
            mid = a + (b - a) / 2
            pending[:0] = [(a, mid), (mid, b)]
            continue
        out.extend(rows)
    out.sort()
    return out


def without_routes(requests: list[tuple[datetime, float, str]], excluded: list[str]) -> list[tuple[datetime, float]]:
    """(time, target_s) for every request whose route matches none of `excluded` (prefixes).

    `TargetResponseTime` cannot be filtered by route, so this answers a question the
    live alarm cannot: would it have paged WITHOUT these routes? The case it exists
    for is `/mcp/` -- an MCP tool call streams, the ALB records time to FIRST byte,
    and a long `data_query` sends its 15s keepalive ping first, so every agent query
    that runs past 15s reads as a ~15.1s "slow request" (2026-12-10 09:40Z paged on
    agent `data_query` calls alone; no minute had 2+ slow non-MCP requests).
    """
    return [(t, v) for t, v, route in requests if not any(route.startswith(x) for x in excluded)]


def fetch_real_pages(start: datetime, end: datetime, profile: str) -> list[datetime]:
    data = _aws(
        [
            "cloudwatch",
            "describe-alarm-history",
            "--alarm-name",
            ALARM,
            "--history-item-type",
            "StateUpdate",
            "--start-date",
            _iso(start),
            "--end-date",
            _iso(end),
            "--max-items",
            "1000",
        ],
        profile,
    )
    pages = []
    for item in data.get("AlarmHistoryItems", []):
        if re.search(r"to ALARM", item["HistorySummary"]):
            pages.append(_utc(item["Timestamp"]))
    return sorted(pages)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=float, default=14.0, help="lookback; alb-requests keeps 30 days")
    parser.add_argument("--rules", nargs="+", default=DEFAULT_RULES)
    parser.add_argument("--profile", default="labs-observe")
    parser.add_argument("--chunk-hours", type=float, default=4.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--exclude-route",
        action="append",
        default=[],
        metavar="PREFIX",
        help="also replay every rule WITHOUT requests whose route starts with PREFIX "
        "(repeatable), e.g. /mcp/ -- shows which pages those routes alone caused",
    )
    args = parser.parse_args()

    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = end - timedelta(days=args.days)
    routed = fetch_requests(start, end, args.profile, timedelta(hours=args.chunk_hours))
    requests = [(t, v) for t, v, _ in routed]
    if not requests:
        sys.exit(f"no labs requests in {LOG_GROUP} over {args.days}d -- wrong group, or past retention")
    real = fetch_real_pages(start, end, args.profile)
    rules = [replay(parse_rule(text), requests, start, end) for text in args.rules]
    if args.exclude_route:
        kept = without_routes(routed, args.exclude_route)
        tag = " -" + ",".join(args.exclude_route)
        for text in args.rules:
            r = replay(parse_rule(text), kept, start, end)
            r.text = text + tag
            rules.append(r)

    payload = {
        "window": {"start": _iso(start), "end": _iso(end), "requests": len(requests)},
        "excluded_routes": args.exclude_route,
        "real_pages": [_iso(p) for p in real],
        "real_episodes": len(episodes(real)),
        "rules": [
            {
                "rule": r.text,
                "pages": len(r.fires),
                "episodes": len(episodes(r.fires)),
                "pages_per_episode_max": max((len(e) for e in episodes(r.fires)), default=0),
                "firings": [_iso(f) for f in r.fires],
            }
            for r in rules
        ],
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return

    print(f"{ALARM}: {len(requests)} labs requests {_iso(start)} -> {_iso(end)}")
    print(f"\nreal pages: {len(real)} in {len(episodes(real))} episodes")
    for ep in episodes(real):
        print("   " + ", ".join(f"{p:%m-%d %H:%M}Z" for p in ep))
    width = max([24] + [len(r.text) + 2 for r in rules])
    print(f"\n{'rule':<{width}}{'pages':>7}{'episodes':>10}{'max/ep':>8}")
    for r in rules:
        eps = episodes(r.fires)
        print(f"{r.text:<{width}}{len(r.fires):>7}{len(eps):>10}{max((len(e) for e in eps), default=0):>8}")
        for ep in eps:
            print("      " + ", ".join(f"{p:%m-%d %H:%M}Z" for p in ep))
    print(
        f"\nCheck the rule that was live in the window ({OLD_RULE} until 2026-12-08, then\n"
        f"{LIVE_RULE}) against the real pages FIRST: if it does not reproduce them, the replay is\n"
        "wrong and no candidate below can be trusted. Episodes group pages under 60 min\n"
        "apart. A rule that pages only on spells you already knew about is fitted to them."
    )


if __name__ == "__main__":
    main()
