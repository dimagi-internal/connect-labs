#!/usr/bin/env python3
"""One-command performance triage for connect-labs. Built for agents, not humans.

    python3 tools/perf_triage.py --hours 3            # verdict + evidence
    python3 tools/perf_triage.py --hours 3 --json     # machine-readable

Why this exists rather than a list of commands in a doc: the 2026-07-29 incident
was diagnosed by hand, and three of the steps have traps that silently return a
WRONG answer rather than an error --

  1. The AWS CLI returns datapoints in LOCAL time while --start-time/--end-time
     are UTC. Mix them and you confidently read the wrong window.
  2. Averages hide outages. ALB Average latency stayed unremarkable through 54
     minutes of total saturation; only p95 showed it.
  3. filter-log-events paginates, so a truncated read looks like a quiet system.
  4. GetMetricStatistics caps a response at 1440 datapoints, so a fixed 5-minute
     period hard-fails above 120h -- including the --hours 168 that the weekly
     telemetry review asks for. The period is derived from the window instead.

Each is absorbed here so the answer is not a function of who ran it.

One property a wider window CANNOT preserve: a longer period averages a short
spike away, so a 10-minute saturation visible at --hours 3 can read as calm at
--hours 168. Widen to FIND an incident, then re-run narrow around it to size it.

The verdict names the TIER, because that is the fork that matters: web-vs-worker
CPU resolves "request path or background job" in one comparison, and starting at
the database -- which is almost always healthy -- is the single most expensive
wrong turn available.

Read-only. Runs as AWS profile `labs-observe` by default: the read-only
labs-jj-observe-readonly role (metrics, alarms, ECS/ALB/RDS metadata; log events,
secrets and DB content denied). It needs no SSO approval -- `canopy aws profile
--role labs-observe` writes the profile for an agent, and infra/README.md has the
chained profile a human uses. Every read this tool makes is allowed to that role,
so the admin `labs` SSO profile (account 858923557655) is only an override:
`--profile labs`, or env LABS_PERF_PROFILE.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

#: Read-only by default (connect-labs#2770). `--profile` / LABS_PERF_PROFILE override.
DEFAULT_PROFILE = "labs-observe"
PROFILE = os.environ.get("LABS_PERF_PROFILE") or DEFAULT_PROFILE
REGION = "us-east-1"
CLUSTER = "labs-jj-cluster"
WEB_SERVICE = "labs-jj-web"
WORKER_SERVICE = "labs-jj-worker"
DB_INSTANCE = "labs-jj-postgres"
ALB_DIMENSION = "app/labs-jj-alb/ffecbe258260c7ee"

# Baselines measured over the 5 days to 2026-07-29. Anything here is a
# "meaningfully above normal" line, not a guess.
#
# db_connection_slots is the ONE entry here that is a property of the instance
# rather than of the traffic, so it goes stale on a resize while every other
# number stays valid. It was 155 on db.t3.small; the 2026-08-18 resize to
# db.m6g.large took it to 829 (`SHOW max_connections`, confirmed on the
# instance 2026-08-19). Stale, it does not fail -- it prints a plausible
# fraction that is wrong by 5.3x, so a 6%-full pool reads as 34% full and the
# "worth a second look" note fires on a healthy window. Re-measure it after any
# instance-class change rather than scaling it by hand.
BASELINE = {
    "web_cpu_median_pct": 0.8,
    "alb_p95_median_s": 0.23,
    # The instance is SHARED (labs, canopy-web, ace-web). Labs itself holds ~10;
    # since 2026-11-23 canopy-web holds one idle connection per live WebSocket, so
    # the instance-wide floor follows the canopy fleet (canopy-web#2889).
    "db_connections_normal": "15-75 instance-wide (labs ~10; canopy-web one per live socket)",
    "db_connection_slots": 829,
    # Re-measured 2026-08-28 over 7 days on db.m6g.large: hourly Average runs
    # ~21% with a 77% peak. The old "7-12" was the db.t3.small figure and it
    # survived the 2026-08-18 resize unnoticed, because — like
    # db_connection_slots above — a stale baseline does not fail, it prints a
    # plausible number that quietly reframes a normal reading as an anomaly.
    # Unlike the slot count this one moved because the *workload* grew as well
    # as the instance: four other services (canopy-web, ace-web, umami, the
    # Celery worker) share this instance, and canopy-web's harness polling alone
    # was 88% of ALB requests in a sampled 2h window. So re-measure it on a
    # workload change too, not only on a resize.
    "db_cpu_normal_pct": "18-25",
}
WEB_CPU_SATURATED = 90.0
ALB_P95_SLOW_S = 10.0
# Same metric, period and threshold as the DEPLOYED labs-jj-alb-5xx-high alarm
# (Sum > 25 per 300s, 1 evaluation period). Kept deliberately identical: a triage
# tool that disagrees with the pager about the same metric is worse than no
# triage tool, because the tool is what a reviewer reads first. Scaled by
# period/300 so a coarser window compares like for like -- though a long window
# still averages a spike away, per the caveat at the top of this file.
ALB_5XX_PER_300S = 25
# Same shape for the app's OWN 5xx, matching the DEPLOYED labs-jj-alb-target-5xx-high
# alarm (Sum > 25 per 300s, 1 evaluation period), added 2026-09-01. The two metrics
# catch OPPOSITE failures and neither substitutes for the other: on 2026-07-29 target
# 5xx was 1 while ELB 5xx peaked at 84; on 2026-08-31 the inverse ran 410 target 5xx
# over two hours (all /umami/api/send, a Prisma P2002 race) while ELB 5xx peaked at 19.
# This tool queried only ELB 5xx until then, so it reported that window as carrying 44
# 5xx when the app had in fact failed 410 requests -- a wrong answer, not an error.
TARGET_5XX_PER_300S = 25
DB_CONNECTIONS_HIGH = 90
# Worth mentioning in an otherwise-healthy verdict. Deliberately NOT scaled to
# the bigger instance: like DB_CONNECTIONS_HIGH, what makes it meaningful is the
# distance above a 5-15 steady state, not the distance below the ceiling. It sits
# between the two so a climbing leak gets mentioned before it alarms.
DB_CONNECTIONS_NOTEWORTHY = 60
DB_CPU_HIGH = 50.0
# Sustained at/above this is the database itself as the bottleneck -- the slow
# dependency the latency branch would otherwise send you hunting for upstream.
# Deliberately well above DB_CPU_HIGH: the shared instance's normal range has
# crept up (63-90% Maximum over 2026-10-20..23, four services on it), so a line
# at 50 would fire on every slow window and stop meaning anything.
DB_CPU_SATURATED = 90.0


def _aws(args: list[str], timeout: int = 120) -> dict | list:
    cmd = ["aws", "--profile", PROFILE, "--region", REGION, *args, "--output", "json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"aws {' '.join(args[:3])}: {proc.stderr.strip()[:300]}")
    return json.loads(proc.stdout or "{}")


def _now() -> datetime:
    """The current time in UTC. One seam, so tests can pin the clock."""
    return datetime.now(timezone.utc)


def _window(hours: int, period: int = 300) -> tuple[str, str]:
    """UTC window with an explicit Z, FLOORED to the period. Never local time.

    The floor is load-bearing, not tidiness. CloudWatch buckets from the start
    time, so an unaligned window shifts every bucket by the minute you happened
    to run the tool -- and a sustained run straddling those boundaries is split
    into shorter ones. A task pinned for 15 consecutive minutes then reports as
    two 5-minute blips and `_sustained` returns 0, which is the same silent
    wrong answer the rest of this file exists to prevent.

    Measured 2026-09-01 on the labs-jj-web-cpu-high firing: on the alarm's
    aligned buckets the run is 99.9 / 100.0 / 100.0 -- three periods, which is
    what the alarm fired on. Read from a window starting at 09:54:05 the same
    CPU reads 100.0 / 88.2 / 100.0, a broken run, and the verdict came back
    healthy through a firing alarm.

    This is the window-level twin of the rule `_period_for` already states: a
    verdict that shifts with the minute you ran it is not comparable across
    runs, and here it is not comparable with the pager either.
    """
    now = _now()
    # timestamp() carries the sub-second part, so one modulo floors whole
    # seconds and microseconds together -- subtracting .microsecond as well
    # would take it off twice.
    end = now - timedelta(seconds=now.timestamp() % period)
    start = end - timedelta(hours=hours)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return start.strftime(fmt), end.strftime(fmt)


# CloudWatch returns at most 1440 datapoints per GetMetricStatistics call and
# rejects the request outright above that -- it does not downsample for you.
MAX_DATAPOINTS = 1440
PERIOD_LADDER = (300, 600, 900, 1800, 3600, 10800, 21600)


def _period_for(hours: int) -> int:
    """Smallest period on the ladder that keeps the window under the datapoint cap.

    Kept as coarse steps rather than an exact divisor so the same window always
    yields the same period -- a verdict that shifted with the minute you ran it
    would not be comparable across runs.
    """
    seconds = hours * 3600
    for period in PERIOD_LADDER:
        if seconds / period <= MAX_DATAPOINTS:
            return period
    return PERIOD_LADDER[-1]


def _breaching_5xx_periods(points, period, per_300s=ALB_5XX_PER_300S):
    """Count periods whose 5xx rate exceeds what the deployed alarm pages on.

    The alarm's unit is "Sum > 25 per 300s". A longer window uses a coarser
    period, so the raw Sum grows with the period and comparing it to a flat 25
    would flag every long window. Scaling converts the threshold to the same
    rate: 75 in a 15-minute period is exactly the alarm's rate, not three times
    it. (A coarser period still averages a short spike away -- that is the
    documented tradeoff at the top of this file, not something scaling fixes.)
    """
    limit = per_300s * (period / 300)
    return len([p for p in points if p.get("Sum", 0) > limit])


def _metric(namespace, name, dimensions, start, end, period=300, stats=None, ext=None):
    args = [
        "cloudwatch",
        "get-metric-statistics",
        "--namespace",
        namespace,
        "--metric-name",
        name,
        "--start-time",
        start,
        "--end-time",
        end,
        "--period",
        str(period),
    ]
    # ONE --dimensions flag carrying every pair. Repeating the flag makes the
    # last occurrence win, so an ECS query silently loses ClusterName, matches
    # no metric, and returns [] -- which reads as "the service was idle" rather
    # than as an error. Single-dimension metrics (RDS, ALB) work either way,
    # which is what hides the bug.
    if dimensions:
        args += ["--dimensions", *(f"Name={k},Value={v}" for k, v in dimensions.items())]
    if ext:
        args += ["--extended-statistics", *ext]
    else:
        args += ["--statistics", *(stats or ["Average"])]
    pts = _aws(args).get("Datapoints", [])
    return sorted(pts, key=lambda p: p["Timestamp"])


def _peak(points, key="Average"):
    vals = [p[key] for p in points if key in p]
    return max(vals) if vals else None


def _peak_ext(points, stat):
    vals = [p["ExtendedStatistics"][stat] for p in points if "ExtendedStatistics" in p]
    return max(vals) if vals else None


SUSTAINED_MINUTES = 15
# The scrubbed slow_request stream, readable on labs-observe with no SSO. The route
# metric names a slow route; this says where the seconds went. A worker that was
# killed writes no line, so an empty result is NOT evidence that nothing was heavy.
REQUEST_TELEMETRY_GROUP = "/labs-jj/observe/request-telemetry"
HEAVY_REQUEST_MS = 60_000
HEAVY_REQUEST_LIMIT = 5
# A boot breached within this many minutes of its scale-out in 40 of 40 cases,
# 2026-10-21 to 11-05 (#2872). The look-back covers the alarm's 5 evaluated
# minutes plus the ~3 minutes it took to fire on 11-05.
SCALE_OUT_BOOT_MINUTES = 3
PAGE_LOOKBACK_MINUTES = 8
CPU_PAGE_ALARMS = {"labs-jj-web-cpu-high-actionable"}
LATENCY_PAGE_ALARM = "labs-jj-alb-latency-high"
SCALE_OUTS_LISTED = 10


def _sustained(points, threshold, period, min_minutes=SUSTAINED_MINUTES, key="Average"):
    """Longest run of consecutive periods at/above threshold, in PERIODS.

    Sustained runs, not peaks: a single spike is a deploy or a cron tick, while
    a run of periods is the outage as a user experienced it. This is the same
    reason the audit-trail review ranks failure STREAKS over failure rates.

    The floor is expressed in MINUTES, not in periods, so "sustained" means the
    same duration at every window size. Counting periods instead would silently
    redefine the word: three periods is 15 minutes at --hours 3 and three hours
    at --hours 168.
    """
    run = best = 0
    for p in points:
        if p.get(key, 0) >= threshold:
            run += 1
            best = max(best, run)
        else:
            run = 0
    return best if best * period >= min_minutes * 60 else 0


def _epoch_ms(iso_z: str) -> int:
    parsed = datetime.strptime(iso_z, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _paged_from_history(items, paging) -> list[dict]:
    """Transitions INTO ALARM, oldest first, for alarms that actually page.

    `paging` matters because a child alarm with no actions (labs-jj-web-cpu-high)
    transitions constantly and emails nobody. Times are normalised to UTC: the CLI
    renders these in the caller's local offset, and a pasted local time aims every
    later query hours away from the incident.
    """
    paged = [
        {
            "name": item["AlarmName"],
            "at": datetime.fromisoformat(item["Timestamp"]).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        for item in items
        if item.get("AlarmName") in paging and item.get("HistorySummary", "").endswith("to ALARM")
    ]
    return sorted(paged, key=lambda row: row["at"])


def _scale_outs_from_activities(items, since) -> list[dict]:
    """Web scale-outs at or after `since`, oldest first, in UTC.

    Target tracking names the direction only in its alarm: AlarmHigh adds capacity,
    AlarmLow removes it, whichever policy fired.
    """
    rows = []
    for item in items:
        cause = item.get("Cause", "")
        if "AlarmHigh" not in cause:
            continue
        at = datetime.fromisoformat(item["StartTime"]).astimezone(timezone.utc)
        if at < since:
            continue
        desired = re.search(r"desired count to (\d+)", item.get("Description", ""))
        policy = re.search(r"triggered policy (\S+)", cause)
        rows.append(
            {
                "at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "to": int(desired.group(1)) if desired else None,
                "policy": policy.group(1) if policy else None,
            }
        )
    return sorted(rows, key=lambda row: row["at"])


def _boot_shape(page, cpu_points, scale_outs) -> dict | None:
    """The page's scale-outs, if EVERY breaching minute before it sits inside a boot.

    A new task pins Maximum while it starts, and the service metric cannot tell that
    from a task pinned serving traffic. Two boots 3 minutes apart score 4 of 5, which
    is the CPU page, with nothing wrong on the running tasks (#2872). One breaching
    minute outside a boot window returns None: that is a pin this cannot explain.
    """
    breaching = sorted(
        datetime.fromisoformat(p["Timestamp"]).astimezone(timezone.utc).replace(second=0, microsecond=0)
        for p in cpu_points
        if p.get("Maximum", 0) >= WEB_CPU_SATURATED
    )
    if not breaching:
        return None
    used = {}
    for minute in breaching:
        for scale_out in scale_outs:
            begins = datetime.strptime(scale_out["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc, second=0)
            if begins <= minute <= begins + timedelta(minutes=SCALE_OUT_BOOT_MINUTES):
                used[scale_out["at"]] = scale_out
                break
        else:
            return None
    return {
        "name": page["name"],
        "at": page["at"],
        "breaching_minutes": [m.strftime("%H:%M") for m in breaching],
        "scale_outs": list(used.values()),
    }


def _oom_evidence(kill_points, memory_points) -> dict:
    """Worker kills and peak web memory around a boot-shaped page.

    A boot-shaped page is harmless only when the boots were routine. A mem70
    scale-out is memory rising, and when workers were SIGKILLed in the same
    minutes the boots are the symptom: a request drove memory to the ceiling,
    the kernel killed a worker (whose request then writes no telemetry line),
    and target tracking added tasks. 2026-11-19 06:02Z paged exactly this way,
    with memory at 100% and two kills inside the boots.
    """
    kills = [
        (datetime.fromisoformat(p["Timestamp"]).astimezone(timezone.utc).strftime("%H:%M"), int(p["Sum"]))
        for p in kill_points
        if p.get("Sum", 0) > 0
    ]
    return {
        "worker_kills": kills,
        "memory_peak_pct": _peak(memory_points, "Maximum"),
    }


def _heaviest_from_events(events, limit=HEAVY_REQUEST_LIMIT) -> list[dict]:
    """The most expensive slow_request lines, by CPU, each with its implied START.

    Ranked by cpu_ms because the question is what burned the tier; a long wait on
    an upstream costs a thread, not a core. The start matters because the line is
    written when a request ENDS: a 12-minute request that pinned the tier logs
    after the pin, so reading the end time alone points at the recovery. Its start
    is what lines up against the audit trail to say who opened it.
    """
    rows = []
    for event in events:
        try:
            line = json.loads(event["message"])
            ended = datetime.fromtimestamp(event["timestamp"] / 1000, timezone.utc)
            duration_ms = int(line["duration_ms"])
        except (KeyError, TypeError, ValueError):
            continue  # one malformed line must not cost the rest of the evidence
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        rows.append(
            {
                "route": line.get("route"),
                "status": line.get("status"),
                "started": (ended - timedelta(milliseconds=duration_ms)).strftime(fmt),
                "ended": ended.strftime(fmt),
                "duration_s": round(duration_ms / 1000),
                "cpu_s": round((line.get("cpu_ms") or 0) / 1000),
                "db_s": round((line.get("db_ms") or 0) / 1000),
                "db_queries": line.get("db_queries"),
                "outbound_s": round((line.get("outbound_ms") or 0) / 1000),
                "outbound_calls": line.get("outbound_calls"),
            }
        )
    rows.sort(key=lambda row: (row["cpu_s"], row["duration_s"]), reverse=True)
    return rows[:limit]


def collect(hours: int) -> dict:
    period = _period_for(hours)
    start, end = _window(hours, period)
    ecs_dims = lambda svc: {"ClusterName": CLUSTER, "ServiceName": svc}  # noqa: E731

    # Maximum, not just Average. ECS reports CPUUtilization across the service's
    # tasks, so ONE task pinned at 100% while a second idles averages ~50% -- and
    # that is exactly the incident labs-jj-web-cpu-high exists to catch ("a web
    # task has been pinned near 100% CPU for 15 minutes ... every user routed to
    # it is stalled"). The alarm reads Maximum; reading Average here made the
    # verdict disagree with the pager on the same metric and the same window.
    # Measured 2026-09-01 11:25-11:35 UTC: Maximum 99.9 / 100.0 / 100.0 while
    # Average peaked at 41.3, so the tool returned "healthy" through a firing
    # alarm. This is reason #2 in the module docstring -- averages hide outages.
    web_cpu = _metric(
        "AWS/ECS", "CPUUtilization", ecs_dims(WEB_SERVICE), start, end, period, stats=["Average", "Maximum"]
    )
    worker_cpu = _metric(
        "AWS/ECS", "CPUUtilization", ecs_dims(WORKER_SERVICE), start, end, period, stats=["Average", "Maximum"]
    )
    db_cpu = _metric("AWS/RDS", "CPUUtilization", {"DBInstanceIdentifier": DB_INSTANCE}, start, end, period)
    db_conns = _metric(
        "AWS/RDS",
        "DatabaseConnections",
        {"DBInstanceIdentifier": DB_INSTANCE},
        start,
        end,
        period,
        stats=["Average", "Maximum"],
    )
    alb_p95 = _metric(
        "AWS/ApplicationELB",
        "TargetResponseTime",
        {"LoadBalancer": ALB_DIMENSION},
        start,
        end,
        period,
        ext=["p95"],
    )
    elb_5xx = _metric(
        "AWS/ApplicationELB",
        "HTTPCode_ELB_5XX_Count",
        {"LoadBalancer": ALB_DIMENSION},
        start,
        end,
        period,
        stats=["Sum"],
    )
    target_5xx = _metric(
        "AWS/ApplicationELB",
        "HTTPCode_Target_5XX_Count",
        {"LoadBalancer": ALB_DIMENSION},
        start,
        end,
        period,
        stats=["Sum"],
    )

    # The same p95, split by target group. labs-jj-alb fronts canopy-web, ace-web
    # and umami as well as the labs web tier, and the alarm reads labs' target group
    # alone -- so the LoadBalancer-wide series above can sit far below the number
    # that paged. On 2026-10-23 the latency page landed while a sibling
    # was mid-incident on canopy-web (same ALB, same DB); one split showed labs
    # at 17-30s and canopy-web at 1-3s, i.e. a separate incident.
    tg_metrics = _aws(
        [
            "cloudwatch",
            "list-metrics",
            "--namespace",
            "AWS/ApplicationELB",
            "--metric-name",
            "TargetResponseTime",
            "--dimensions",
            f"Name=LoadBalancer,Value={ALB_DIMENSION}",
        ]
    ).get("Metrics", [])
    target_groups = sorted(
        {dim["Value"] for m in tg_metrics for dim in m["Dimensions"] if dim["Name"] == "TargetGroup"}
    )
    alb_p95_by_target_group = {
        tg.split("/")[1]: _peak_ext(
            _metric(
                "AWS/ApplicationELB",
                "TargetResponseTime",
                {"LoadBalancer": ALB_DIMENSION, "TargetGroup": tg},
                start,
                end,
                period,
                ext=["p95"],
            ),
            "p95",
        )
        for tg in target_groups
    }

    # --alarm-types is load-bearing: the default returns metric alarms only, and the
    # alarms that actually PAGE on this stack are composites, so without it "all OK"
    # never covered the alarm that sent you here.
    described = _aws(["cloudwatch", "describe-alarms", "--alarm-types", "CompositeAlarm", "MetricAlarm"])
    raw_alarms = [
        a
        for a in described.get("MetricAlarms", []) + described.get("CompositeAlarms", [])
        if a["AlarmName"].startswith("labs-jj")
    ]
    alarms = [{"name": a["AlarmName"], "state": a["StateValue"]} for a in raw_alarms]
    paging = {a["AlarmName"] for a in raw_alarms if a.get("ActionsEnabled") and a.get("AlarmActions")}
    # History runs to NOW, not to the floored `end`. The floor exists so metric
    # buckets line up with the alarm's; a state transition has no bucket. With the
    # floored end, a page in the last <period> minutes falls outside the window,
    # which is exactly when an alarm turn runs this: on 2026-11-18 the CPU page
    # fired 09:51:29Z, the window ended 09:50:00Z, and the verdict said "healthy"
    # beside "alarms firing: labs-jj-web-cpu-high-actionable".
    history_end = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    paged_in_window = _paged_from_history(
        _aws(
            [
                "cloudwatch",
                "describe-alarm-history",
                "--alarm-types",
                "CompositeAlarm",
                "MetricAlarm",
                "--history-item-type",
                "StateUpdate",
                "--start-date",
                start,
                "--end-date",
                history_end,
            ]
        ).get("AlarmHistoryItems", []),
        paging,
    )
    heaviest_requests, heaviest_requests_error = [], None
    try:
        heaviest_requests = _heaviest_from_events(
            _aws(
                [
                    "logs",
                    "filter-log-events",
                    "--log-group-name",
                    REQUEST_TELEMETRY_GROUP,
                    "--start-time",
                    str(_epoch_ms(start)),
                    "--end-time",
                    str(_epoch_ms(end)),
                    "--filter-pattern",
                    f'{{ $.event = "slow_request" && $.duration_ms >= {HEAVY_REQUEST_MS} }}',
                ]
            ).get("events", [])
        )
    except Exception as exc:  # the verdict must survive this read, and must say it failed
        heaviest_requests_error = str(exc)[:200]
    scale_outs, scale_outs_error, boot_shaped_pages = [], None, []
    try:
        since = datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        scale_outs = _scale_outs_from_activities(
            _aws(
                [
                    "application-autoscaling",
                    "describe-scaling-activities",
                    "--service-namespace",
                    "ecs",
                    "--resource-id",
                    f"service/{CLUSTER}/{WEB_SERVICE}",
                ]
            ).get("ScalingActivities", []),
            since - timedelta(minutes=PAGE_LOOKBACK_MINUTES + SCALE_OUT_BOOT_MINUTES),
        )
        for page in [row for row in paged_in_window if row["name"] in CPU_PAGE_ALARMS][:5]:
            page_at = datetime.strptime(page["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            points = _metric(
                "AWS/ECS",
                "CPUUtilization",
                ecs_dims(WEB_SERVICE),
                (page_at - timedelta(minutes=PAGE_LOOKBACK_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                page["at"],
                60,
                stats=["Maximum"],
            )
            shape = _boot_shape(page, points, scale_outs)
            if shape:
                # Kills just before the first boot count too: they are what pushed
                # memory over the scale-out line.
                oom_start = (page_at - timedelta(minutes=PAGE_LOOKBACK_MINUTES + SCALE_OUT_BOOT_MINUTES)).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                shape.update(
                    _oom_evidence(
                        _metric("Labs/Web", "WorkerKilled", {}, oom_start, page["at"], 60, stats=["Sum"]),
                        _metric(
                            "AWS/ECS",
                            "MemoryUtilization",
                            ecs_dims(WEB_SERVICE),
                            oom_start,
                            page["at"],
                            60,
                            stats=["Maximum"],
                        ),
                    )
                )
                boot_shaped_pages.append(shape)
    except Exception as exc:  # same contract as the heavy-request read above
        scale_outs_error = str(exc)[:200]
    svc = _aws(["ecs", "describe-services", "--cluster", CLUSTER, "--services", WEB_SERVICE])
    service = svc.get("services", [{}])[0]

    # An empty series is never good news: it means the dimensions did not match
    # a real metric, not that the tier was quiet. Tracked explicitly so a broken
    # query can never masquerade as a clean bill of health.
    empty = [
        label
        for label, pts in (
            ("web_cpu", web_cpu),
            ("worker_cpu", worker_cpu),
            ("db_cpu", db_cpu),
            ("db_connections", db_conns),
            ("alb_p95", alb_p95),
        )
        if not pts
    ]

    return {
        "window": {"start": start, "end": end, "hours": hours, "period_s": period},
        "empty_metrics": empty,
        # peak/saturation on Maximum so the verdict matches the alarm; the
        # Average is kept alongside so ONE pinned task stays distinguishable
        # from a whole tier that is genuinely hot.
        "web_cpu_peak_pct": _peak(web_cpu, "Maximum"),
        "web_cpu_avg_peak_pct": _peak(web_cpu),
        "web_cpu_saturated_periods": _sustained(web_cpu, WEB_CPU_SATURATED, period, key="Maximum"),
        "worker_cpu_peak_pct": _peak(worker_cpu, "Maximum"),
        "worker_cpu_avg_peak_pct": _peak(worker_cpu),
        "db_cpu_peak_pct": _peak(db_cpu),
        "db_cpu_saturated_periods": _sustained(db_cpu, DB_CPU_SATURATED, period),
        "db_connections_peak": _peak(db_conns, "Maximum"),
        "alb_p95_peak_s": _peak_ext(alb_p95, "p95"),
        "alb_p95_by_target_group": alb_p95_by_target_group,
        "alb_p95_slow_periods": len(
            [p for p in alb_p95 if p.get("ExtendedStatistics", {}).get("p95", 0) > ALB_P95_SLOW_S]
        ),
        "elb_5xx_total": sum(p.get("Sum", 0) for p in elb_5xx),
        "elb_5xx_peak_period": max((p.get("Sum", 0) for p in elb_5xx), default=0),
        "elb_5xx_breaching_periods": _breaching_5xx_periods(elb_5xx, period),
        "target_5xx_total": sum(p.get("Sum", 0) for p in target_5xx),
        "target_5xx_peak_period": max((p.get("Sum", 0) for p in target_5xx), default=0),
        "target_5xx_breaching_periods": _breaching_5xx_periods(target_5xx, period, TARGET_5XX_PER_300S),
        "alarms_firing": [a["name"] for a in alarms if a["state"] == "ALARM"],
        "alarms_all": alarms,
        "paged_in_window": paged_in_window,
        "heaviest_requests": heaviest_requests,
        "heaviest_requests_error": heaviest_requests_error,
        "scale_outs": scale_outs,
        "scale_outs_error": scale_outs_error,
        "boot_shaped_pages": boot_shaped_pages,
        "web_desired_count": service.get("desiredCount"),
        "web_running_count": service.get("runningCount"),
        "recent_ecs_events": [e["message"] for e in service.get("events", [])[:5]],
    }


def judge(d: dict) -> dict:
    """Name the tier and the next action. Ordered by which fork matters most."""
    findings, verdict, next_step = [], "healthy", None
    web = d["web_cpu_peak_pct"] or 0
    worker = d["worker_cpu_peak_pct"] or 0
    period_min = d["window"].get("period_s", 300) // 60

    if d["empty_metrics"]:
        return {
            "verdict": "inconclusive",
            "findings": [
                "NO DATA for: " + ", ".join(d["empty_metrics"]) + ". "
                "A CloudWatch series is empty, which means the query did not match a real "
                "metric -- NOT that the tier was idle. Do not report healthy from this run."
            ],
            "next_step": (
                "Verify the dimensions match a live metric: "
                "aws cloudwatch list-metrics --namespace AWS/ECS "
                f"--metric-name CPUUtilization --profile {PROFILE} --region us-east-1"
            ),
        }

    if d["web_cpu_saturated_periods"]:
        mins = d["web_cpu_saturated_periods"] * period_min
        # Max is per-task; Average is across the service. Max pinned with a much
        # lower Average means ONE task is stalled and the others are serving --
        # users hash to tasks, so a slice of them see a dead site while the tier
        # looks fine. Say which it is, because the remedy differs: a single
        # pinned task points at one request path, a hot tier points at load.
        web_avg = d.get("web_cpu_avg_peak_pct") or 0
        shape = (
            f"ONE TASK PINNED (max {web:.1f}%, service average {web_avg:.1f}%) -- "
            "the other task(s) are still serving, so only the users routed to the pinned "
            "one are stalled."
            if web_avg and web - web_avg > 25
            else f"tier-wide (max {web:.1f}%, service average {web_avg:.1f}%)."
        )
        findings.append(
            f"WEB TIER SATURATED: >={WEB_CPU_SATURATED}% CPU for >={mins} consecutive minutes. "
            f"{shape} Worker peaked at {worker:.1f}% -- "
            + (
                "worker is idle, so this is a REQUEST PATH, not a Celery job."
                if worker < 50
                else "worker is ALSO busy; check both."
            )
        )
        verdict = "web_saturated"
        next_step = (
            "Logs Insights on /ecs/labs-jj-web: "
            "fields @timestamp, path, duration_ms, outbound_calls, db_queries, reason "
            "| filter ispresent(outbound_calls) | sort duration_ms desc | limit 50 "
            "-- branch on `reason`; outbound_fanout means a loop calling a remote API per item."
        )
    elif worker >= WEB_CPU_SATURATED and web < 50:
        findings.append(
            f"WORKER SATURATED (peak {worker:.1f}%) while web peaked at {web:.1f}%. "
            "A Celery task, not a request path."
        )
        verdict = "worker_saturated"
        next_step = "Inspect /ecs/labs-jj-worker for the running task; the web tier is collateral."

    p95 = d["alb_p95_peak_s"]
    alb_slow = bool(p95 and p95 > ALB_P95_SLOW_S)
    if alb_slow:
        findings.append(
            f"USER-VISIBLE LATENCY: ALB p95 peaked at {p95:.1f}s across "
            f"{d['alb_p95_slow_periods']} period(s); median p95 is normally "
            f"{BASELINE['alb_p95_median_s']}s."
        )
    # Read per target group whatever the whole ALB says. Its p95 pools every service, so
    # on 2026-11-05 labs at 63s read as a 3.93s ALB and an RDS-at-99% page came out
    # "healthy" (#2876). A slow group alone is a finding, not a verdict: on sparse traffic
    # one slow page IS a group's p95, the reason the alarm needs 40+ requests (#2768). So
    # the verdict moves only when the alarm that applies that gate has paged.
    slow_tgs = {tg: s for tg, s in (d.get("alb_p95_by_target_group") or {}).items() if s and s > ALB_P95_SLOW_S}
    if slow_tgs:
        findings.append(
            "SLOW TARGET GROUP(S): "
            + ", ".join(f"{tg} p95 {s:.1f}s" for tg, s in sorted(slow_tgs.items(), key=lambda kv: -kv[1]))
            + ". Everything else behind the ALB stayed under "
            f"{ALB_P95_SLOW_S:.0f}s, so start with "
            + ("the labs web tier." if "labs-jj-target-group" in slow_tgs else "THAT service, not labs-jj-web.")
            + ("" if alb_slow else f" The whole ALB's p95 peaked at {p95 or 0:.2f}s, which pools every service.")
        )
    latency_paged = any(row["name"] == LATENCY_PAGE_ALARM for row in d.get("paged_in_window") or [])
    if alb_slow or latency_paged:
        db_sat = d.get("db_cpu_saturated_periods") or 0
        if verdict == "healthy" and db_sat:
            # The database IS the slow dependency. Without this branch the tool
            # collected DB CPU at 100%, said "slow_no_saturation", and sent the
            # reader to outbound_by_host -- which was {} on every slow request
            # (2026-10-23, labs-jj-alb-latency-high: a day-by-day audit-trail
            # scrape, ~14s of db_ms per page, pinned the DB for 30+ minutes).
            findings.append(
                f"DATABASE SATURATED: labs-jj-postgres >={DB_CPU_SATURATED:.0f}% CPU for "
                f">={db_sat * period_min} consecutive minutes (normal {BASELINE['db_cpu_normal_pct']}%). "
                "Web CPU is fine because the requests are waiting on the DB, not computing."
            )
            verdict = "db_saturated"
            next_step = (
                "Logs Insights on /ecs/labs-jj-web: "
                'filter event = "slow_request" | stats count(*) as n, sum(db_ms) as db_ms '
                "by path, username | sort db_ms desc | limit 20 -- one path or one user "
                "holding most of the db_ms is the load. The DB is shared with canopy-web, "
                "ace-web and umami: if no labs path dominates, check theirs."
            )
        elif verdict == "healthy":
            verdict = "slow_no_saturation"
            next_step = (
                "High latency without CPU saturation implies a slow dependency. "
                "Check outbound_by_host in the telemetry stream."
            )

    conns = d["db_connections_peak"]
    if conns and conns >= DB_CONNECTIONS_HIGH:
        db_cpu = d["db_cpu_peak_pct"] or 0
        symptom = db_cpu < DB_CPU_HIGH
        findings.append(
            f"DB CONNECTIONS at {conns:.0f} of ~{BASELINE['db_connection_slots']} slots "
            f"(normal {BASELINE['db_connections_normal']}), DB CPU peak {db_cpu:.1f}%. "
            + (
                "DB CPU is low, so this is a SYMPTOM of something holding connections, not "
                "database load. The metric spans every app on the shared instance: run "
                "`manage.py db_connection_holders` (run-labs-command) to see which "
                "database and last statement hold them before blaming a labs request path."
                if symptom
                else "DB CPU is also high; the database is genuinely loaded."
            )
        )
        if verdict == "healthy":
            verdict = "db_connection_pressure"
            next_step = "Find the slow requests holding connections (§3), not the database."

    if d["elb_5xx_total"]:
        breaching = d["elb_5xx_breaching_periods"]
        findings.append(
            f"ELB-generated 5xx: {d['elb_5xx_total']:.0f} in window, peak "
            f"{d['elb_5xx_peak_period']:.0f} in one {period_min}-minute period"
            + (
                f" -- {breaching} period(s) OVER the {ALB_5XX_PER_300S}/5min line the "
                "labs-jj-alb-5xx-high alarm pages on."
                if breaching
                else " (under the alarm line)."
            )
            + " The ALB could not get a usable response (distinct from target 5xx, which "
            "means the app answered with an error)."
        )
        # Overrides slow_no_saturation as well as healthy. That verdict is an
        # INFERENCE ("latency without CPU saturation implies a slow dependency")
        # and it sends the reader to outbound_by_host; breaching 5xx is a
        # MEASUREMENT that requests actually failed. On 2026-08-20 the inference
        # was wrong -- the split was self_ms-dominated with one web task pegged
        # at 100%, nothing to do with an upstream. Lead with the measurement.
        # web_saturated / worker_saturated are left alone: they are more
        # specific than this and already name the tier.
        if breaching and verdict in ("healthy", "slow_no_saturation"):
            # A tier that cannot answer is a user-visible outage whatever the CPU
            # shape says. This branch exists because on 2026-08-20 the tool
            # reported 429 ELB 5xx and "No sustained performance problem" in the
            # same output, while the alarm on the identical metric fired five
            # times and paged. The 5xx count was collected, printed, and then
            # excluded from the verdict -- so the one number that proved users
            # were being failed could not change the answer.
            verdict = "elb_5xx_elevated"
            next_step = (
                "Requests are FAILING, not merely slow, so start with what the ALB could not "
                "serve rather than with the slowest request. Web CPU can look unsaturated on "
                "Average while a single task is pegged -- check Maximum too: "
                "aws cloudwatch get-metric-statistics --namespace AWS/ECS "
                "--metric-name CPUUtilization --statistics Average Maximum "
                "--dimensions ClusterName=labs-jj-cluster,ServiceName=labs-jj-web "
                f"--profile {PROFILE} --region us-east-1. Then §3 for the request itself."
            )

    if d["target_5xx_total"]:
        breaching = d["target_5xx_breaching_periods"]
        findings.append(
            f"TARGET (app-generated) 5xx: {d['target_5xx_total']:.0f} in window, peak "
            f"{d['target_5xx_peak_period']:.0f} in one {period_min}-minute period"
            + (
                f" -- {breaching} period(s) OVER the {TARGET_5XX_PER_300S}/5min line the "
                "labs-jj-alb-target-5xx-high alarm pages on."
                if breaching
                else " (under the alarm line)."
            )
            + " The APP answered with an error (distinct from ELB 5xx, which means the ALB "
            "could not get a response at all). Note this metric spans EVERY target group "
            "behind the ALB, so it includes the separately-deployed Umami service, not just "
            "the web tier -- check the path before assuming it is labs-jj-web."
        )
        # Same reasoning as the ELB branch above: a measurement that requests
        # actually failed outranks an inference from latency. Kept separate
        # because the two metrics fail in opposite directions and a reviewer
        # needs to know WHICH one fired -- they lead to different log groups.
        if breaching and verdict in ("healthy", "slow_no_saturation"):
            verdict = "target_5xx_elevated"
            next_step = (
                "The application is RETURNING errors, not merely running slow. Find which "
                "path and which target group before touching the web tier: the ALB access "
                "logs in s3://labs-jj-alb-access-logs carry elb_status_code AND "
                "target_status_code per request, which the app logs do not. On 2026-08-31 "
                "every one of 410 target 5xx was /umami/api/send, a service the web-tier "
                "log group knows nothing about."
            )

    if d["web_running_count"] != d["web_desired_count"]:
        findings.append(f"CAPACITY: {d['web_running_count']} of {d['web_desired_count']} web tasks running.")

    # The pager and SUSTAINED_MINUTES measure different things: the CPU page is 4 of 5
    # one-minute datapoints, so a real 4-minute pin pages and still never reaches 15
    # consecutive minutes. "healthy" over that window is a wrong answer, not a nuance.
    # So is "slow_no_saturation" when the page is a CPU page: a pinned task makes every
    # request on it slow, so latency rises WITH the pin, and "without CPU saturation ...
    # a slow dependency" sends the reader to outbound_by_host for an in-process cost.
    # 2026-12-18 13:15Z: two indicator-definitions requests spent 83s and 79s of CPU
    # (1s outbound) and pinned web 6 minutes; the tool said slow_no_saturation
    # (connect-labs#3726). A latency-only page keeps slow_no_saturation.
    paged = d.get("paged_in_window") or []
    cpu_paged = any(row["name"] in CPU_PAGE_ALARMS for row in paged)
    if paged and (verdict == "healthy" or (verdict == "slow_no_saturation" and cpu_paged)):
        verdict = "paged_below_sustained"
        names = ", ".join(f"{row['name']} at {row['at']}" for row in paged[:5])
        more = f" (+{len(paged) - 5} more)" if len(paged) > 5 else ""
        findings.append(
            f"PAGED in this window: {names}{more}, with no run of {SUSTAINED_MINUTES} consecutive "
            f"minutes (web CPU peak {web:.1f}%). This window is not healthy; it is shorter than "
            "this tool's sustained line."
        )
        next_step = (
            "Read any HEAVY REQUEST lines above first, lining each one's start and end up against "
            "per-minute CPU (Maximum, --period 60). Then runbook section 1."
        )
        shapes = d.get("boot_shaped_pages") or []
        for shape in shapes:
            boots = ", ".join(f"{s['at']} (to {s['to']} tasks, {s['policy']})" for s in shape["scale_outs"])
            findings.append(
                f"BOOT-SHAPED PAGE: {shape['name']} at {shape['at']}. Every breaching minute "
                f"({', '.join(shape['breaching_minutes'])}) sits inside a task boot after a scale-out: {boots}."
            )
        killed = [shape for shape in shapes if shape.get("worker_kills")]
        for shape in killed:
            kills = ", ".join(f"{minute} x{count}" for minute, count in shape["worker_kills"])
            peak = shape.get("memory_peak_pct")
            findings.append(
                f"WORKERS KILLED around {shape['name']} at {shape['at']}: {kills}"
                + (f", web memory peaked at {peak:.0f}%" if peak is not None else "")
                + ". The boots followed memory, not a routine scale-out."
            )
        if shapes and {row["at"] for row in paged} == {shape["at"] for shape in shapes}:
            if killed:
                verdict = "paged_by_oom_scale_out"
                next_step = (
                    "Memory drove this page: workers were OOM-killed and the mem70 scale-outs booted "
                    "new tasks. Hunt the request path that filled memory. Any HEAVY REQUEST whose span "
                    "covers the memory peak or a kill is a suspect, and a killed worker writes no "
                    "telemetry line, so the audit trail (who was on the tier in those minutes) "
                    "is the other half. Runbook section 8, then section 3."
                )
            else:
                verdict = "paged_by_task_boots"
                next_step = (
                    "This page is new tasks starting, so do not hunt a request path; HEAVY REQUEST lines "
                    "here did not cause it unless their cpu_s fills the minute. Confirm the minutes between "
                    "boots are low (per-minute CPU, Maximum), then read memory, since a mem70 scale-out says "
                    "memory rose. Runbook section 1, 'Was it a scale-out?'."
                )

    if verdict == "healthy":
        # Distinguish a transient peak from sustained saturation explicitly. A
        # single 5-minute period at 100% is a task start or a deploy; only a run
        # of periods is an outage. Reporting the bare peak next to "no
        # saturation" reads as a contradiction and invites the wrong conclusion.
        peak_note = (
            f"Web CPU peaked at {web:.1f}% (busiest task) but never for {SUSTAINED_MINUTES} "
            f"consecutive minutes (transient -- task start, deploy, or a single heavy request)"
            if web >= WEB_CPU_SATURATED
            else f"Web CPU peak {web:.1f}% (busiest task; median baseline " f"{BASELINE['web_cpu_median_pct']}%)"
        )
        conn_note = (
            f"DB connections peaked at {conns:.0f} of ~{BASELINE['db_connection_slots']} slots "
            f"-- above the {BASELINE['db_connections_normal']} baseline but under the "
            f"{DB_CONNECTIONS_HIGH} alarm line; worth a second look if it recurs"
            if conns and conns > DB_CONNECTIONS_NOTEWORTHY
            else f"DB connections peak {conns if conns is not None else 0:.0f}"
        )
        findings.append(
            f"No sustained saturation. {peak_note}, ALB p95 peak "
            f"{p95 if p95 is not None else 0:.2f}s. {conn_note}."
        )
        next_step = (
            "No sustained performance problem in this window. Widen --hours before concluding "
            "it never happened -- a window that starts after an incident ended looks clean."
        )

    scale_outs = d.get("scale_outs") or []
    for row in scale_outs[-SCALE_OUTS_LISTED:]:
        findings.append(f"SCALE-OUT: web to {row['to']} tasks at {row['at']} ({row['policy']}).")
    if d.get("scale_outs_error"):
        findings.append(
            f"SCALE-OUTS UNREAD: {d['scale_outs_error']}. This is a failed read, not evidence that no "
            "task booted, so a CPU page here may still be boots."
        )

    for row in d.get("heaviest_requests") or []:
        findings.append(
            f"HEAVY REQUEST {row['route']} status {row['status']}: {row['started']} to {row['ended']} "
            f"({row['duration_s']}s; cpu {row['cpu_s']}s, db {row['db_s']}s/{row['db_queries']} queries, "
            f"outbound {row['outbound_s']}s/{row['outbound_calls']} calls)"
        )
    if d.get("heaviest_requests_error"):
        findings.append(
            f"HEAVY REQUESTS UNREAD: {d['heaviest_requests_error']}. This is a failed read, not evidence "
            "that no request was heavy."
        )

    return {"verdict": verdict, "findings": findings, "next_step": next_step}


def main() -> int:
    global PROFILE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=int, default=3, help="lookback window (default 3)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument(
        "--profile",
        default=PROFILE,
        help=f"AWS profile (default {PROFILE}, read-only). Pass `labs` (admin SSO) only "
        "when a read here is ever denied to labs-observe.",
    )
    args = ap.parse_args()
    PROFILE = args.profile

    try:
        data = collect(args.hours)
    except Exception as exc:
        print(f"triage failed: {exc}", file=sys.stderr)
        if PROFILE == DEFAULT_PROFILE and "could not be found" in str(exc):
            print(
                f"  fix: `canopy aws profile --role {DEFAULT_PROFILE}` writes the profile "
                "(an agent), or add the chained profile in infra/README.md (a human)",
                file=sys.stderr,
            )
        return 2

    result = judge(data)

    if args.json:
        print(json.dumps({**result, "evidence": data}, indent=2, default=str))
        return 0

    period_min = data["window"]["period_s"] // 60
    print(f"\nVERDICT: {result['verdict']}   (window: last {args.hours}h, UTC, {period_min}-min periods)\n")
    for f in result["findings"]:
        print(f"  - {f}")
    print(f"\nNEXT: {result['next_step']}\n")
    if data["alarms_firing"]:
        print(f"  alarms firing: {', '.join(data['alarms_firing'])}")
    else:
        print(f"  alarms: all {len(data['alarms_all'])} OK")
    print(f"  web tasks: {data['web_running_count']}/{data['web_desired_count']} running\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
