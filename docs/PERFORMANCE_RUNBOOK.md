# Performance triage — agent runbook

**Audience: AI agents.** No human runs this. Optimised accordingly — every step is
a copy-pasteable command with an explicit branch condition and a stated
conclusion. Do not narrate; run the command, read the field named, take the
branch.

**One command does steps 1–5 and prints a verdict:**

```bash
python3 tools/perf_triage.py --hours 3          # add --json for machine output
python3 tools/perf_triage.py --hours 168        # the weekly telemetry-review pass
```

Run that first. The sections below are the manual fallback and the reasoning
behind each threshold.

**Which AWS profile.** Metric, alarm and ECS/ALB/RDS metadata reads use
`--profile labs-observe`: the read-only `labs-jj-observe-readonly` role
(connect-labs#2770), no SSO approval. `perf_triage.py` uses it by default; an
agent gets the profile from `canopy aws profile --role labs-observe`, a human
from the chained profile in `infra/README.md`. Since 2026-11-24 the role also
reads raw application logs (`/ecs/labs-jj-*`) and raw ALB access logs (§3). Only
**writes** (§6) need more. `perf_triage.py --profile labs` is the override if a
read is ever denied.

**Background tasks fail without paging.** Celery logs `succeeded` for a task that
caught every item's error and returned them, so no alarm sees it.
`python3 tools/worker_failures.py --hours 24` lists tasks that returned failures,
raised, or are scheduled but no longer exist.

**Start with the scrubbed logs.** labs-observe reads the
`/labs-jj/observe/*` groups: `request-telemetry` (every `slow_request` and
`stream_end` line, with the `cpu_ms`/`db_ms`/`outbound_ms` split),
`alb-requests` (per-request status, including `460` for a client that left) and
`ecs-events`. `perf_triage.py` prints the heaviest requests from the first of
these, each with its implied start. Raw logs are needed for exception text and
kill lines, and a killed worker writes no `slow_request` line at all.
A `family:labs-jj-web` task stop in `ecs-events` is a `run-labs-command` one-off,
not a rollout.

**Verdict `paged_below_sustained`:** a paging alarm fired in the window and the
CPU never ran `SUSTAINED_MINUTES` consecutive minutes. The CPU page is 4 of 5
one-minute datapoints, so a real 4-minute pin lands here. It is not a clean bill
of health: line the `HEAVY REQUEST` rows up against per-minute CPU.

**Verdict `paged_by_task_boots`:** every breaching minute before every page in the
window sits inside a task boot after a scale-out. See "Was it a scale-out?" in §1.

Any window works; the metric period widens automatically past 120h to stay under
CloudWatch's 1440-datapoint cap, and the verdict header prints the period it used.
A wider period averages short spikes away, so **widen to find an incident, then
re-run narrow around it to size it** — a 10-minute saturation that is obvious at
`--hours 3` can read as calm at `--hours 168`.

---

## Facts that change your conclusions — read before diagnosing

| Fact | Consequence |
| --- | --- |
| Web runs `cpu=1024` (**1 vCPU**) with `WEB_CONCURRENCY=3` | 3 threads contend for one core, per task. Measured 2026-08-27: web CPU peaked **90.3%** while average in-flight requests hit **5.6 against 6 slots** (2 tasks x 3) — so the pool is ~93% utilised at ordinary load and a handful of slow requests really does saturate the site. See #1152. |
| `desiredCount=2` (raised from 1 on 2026-07-29) | Losing one task halves capacity but is not an outage. `HealthyHostCount < 1` is. |
| RDS is `db.m6g.large`, ~829 connection slots (resized from `db.t3.small`/~155 on 2026-08-18) | Connection-slot exhaustion is no longer the near-term wall — a 2026-08-27 reading peaked at **42 slots, 5.1%**. Look at web CPU first. |
| Performance Insights is **supported** on `db.m6g.large` but currently **disabled** | It was genuinely unavailable on the old `db.t3.small`, and this runbook used to say "do not propose a PI dashboard". That is no longer true: PI is now an option that has to be turned on, not a dead end. |
| `gunicorn --timeout 600`, ALB `idle_timeout=600` | **Deliberate.** Long-running audit work needs them. Slow requests hang rather than 504 — an inconvenience, not the bug. Never "fix" this. |
| Celery beat runs in the **worker** service only | Web tasks never double-fire scheduled jobs. |
| MCP is `stateless_http=True` | No sticky sessions required; any task can serve any request. |
| `occurred_at` in the audit trail is **flush** time | Never infer latency or ordering from it. `request_id` is the only honest grouping key. |

**A cold cache fills on the worker, never the web tier** (`workflow/cache_warm.py`, since
#2810). A cold read answers 202 and `warm_pipelines` or `warm_visit_cache` does the download
in `/ecs/labs-jj-worker`, so the walk's lines are there now. A long `pipeline-data/stream`
is a viewer waiting, not work: it holds a sleeping thread. Web CPU on a warm read of a big
report is building its JSON, which is the one heavy thing left in a request.

**Worker CPU is now where a cold open shows up.** It has 1 vCPU and concurrency 6, and a big
walk slows other Celery tasks. If that hurts, give fills their own queue.

**The prior that is right most often:** it is the web tier, and the cause is one
request path doing N remote calls. The database is usually innocent — during the
2026-07-29 incident RDS ran at 7–12% CPU with sub-millisecond IO for the whole
54 minutes.

**Timestamp trap.** The AWS CLI returns datapoints in **local** time while
`--start-time`/`--end-time` are **UTC**. Mixing them silently reads the wrong
window and you will draw a confident wrong conclusion. Always pass an explicit
`Z` suffix and read the returned offset.

---

## 1. Alarm state → branch

```bash
aws cloudwatch describe-alarms --profile labs-observe --region us-east-1 \
  --query 'MetricAlarms[?starts_with(AlarmName,`labs-jj`)].{Name:AlarmName,State:StateValue}' \
  --output json
```

Every paging alarm's description names its own first `--profile labs-observe` query and
the section below to continue in. This table is the same routing, in one place:

| In ALARM | Go to | Conclusion |
| --- | --- | --- |
| `labs-jj-web-cpu-high-actionable` (`labs-jj-web-cpu-high` is its raw, silent signal) | §1, §8, §3 | web tier saturated, or memory exhaustion re-forking workers |
| `labs-jj-alb-latency-high` only | §3 | slow route or dependency, not necessarily CPU |
| `labs-jj-rds-connections-high`, `-rds-slot-exhaustion` | §4 | connection pressure; usually slow requests holding connections |
| `labs-jj-rds-free-storage-low` | §4 | disk filling; does not self-heal |
| `labs-jj-web-no-healthy-targets` | §10, §6 | hard outage — mitigate first |
| `labs-jj-alb-5xx-high` | §10 | ALB cannot get a usable response from some service |
| `labs-jj-alb-target-5xx-high`, `-canopy-web-…`, `-ace-web-target-5xx-high` | §10 | that service's app returned errors |
| `labs-jj-web-worker-crash-loop`, `-web-worker-kill-rate-actionable` | §8 | gunicorn workers being OOM-killed |
| `labs-jj-ai-review-empty-audit`, `-ai-classifier-saturation`, `-synthetic-job-*`, `-claude-key-refused` | §9 | a background job failed; the site is fine |
| nothing | §2 | confirm there is a problem at all before digging |

`<page>` in a description's command is the alarm's UTC time, from the alarm history (not your
inbox clock).

**Is the alarm itself the problem?** If it has paged repeatedly and each ALARM cleared within
a few minutes, the pattern is a fact about the *config*, not about the tier — measure it before
diagnosing anything:

```bash
python3 tools/alarm_rule_replay.py --metric web-cpu --days 9    # add --json for machine output
python3 tools/alarm_rule_replay.py --metric rds-connections --days 14 --rules 2of4@300 2of10@60
```

Each rule gets two page counts, `fires` (buckets slide with every evaluation, which is what
CloudWatch sends) and `grid` (buckets pinned to :00/:05, which undercounts). They differ only for
`Period > 60`, and when they do, the alarm pages repeatedly for one event: CloudWatch re-buckets each
evaluation, so a spike about one period long scores two breaches on one evaluation and one on the
next. One spike paged three times (21:10/21:15/21:20Z, `fires` predicted all three, `grid` one). That
happened on `labs-jj-rds-connections-high` on 2026-11-23, which is why it now runs at 60s.

It prints the consecutive-run distribution (a duration rule can only separate two populations if
their run lengths differ) and replays candidate `M-of-N@period` rules over the history the alarm
actually saw. Read the run lengths first: if the tier emits mostly one-minute spikes, `Maximum`
over a long `Period` cannot tell a spike from a sustained pin whatever M-of-N you choose, because
one breaching minute marks the whole bucket. See #1512.

### Did THIS page describe a real pin? Ask the alarm what it evaluated.

The replay above answers a question about the rule *over days*. A turn dispatched by one alarm
email has a narrower one — **was the firing in front of me a sustained pin or a couple of spike
minutes?** Read `HistoryData.newState.stateReasonData.evaluatedDatapoints` from
`describe-alarm-history`: it is the exact set of values CloudWatch scored, with their bucket
timestamps.

**Do not reconstruct those buckets from `get-metric-statistics --period 300`.** They align to the
alarm's own evaluation offset, not to wall-clock `:00`/`:05`, so a spike straddling a boundary is
scored twice by the alarm and once by your reconstruction — and the two then disagree by exactly
the datapoint that explains the firing.

Worked example, the 06:44:31Z page on 2026-09-09. **This firing is why the alarm was retuned** —
it was then `Maximum` / `Period: 300` / `DatapointsToAlarm: 3` of `EvaluationPeriods: 5`, and #1647
has since shipped and deployed `Period: 60` / **4-of-5** (`Statistic` stays `Maximum`; verified
against `describe-alarms`, not the stack status). So read the numbers below as the case that
motivated the change, not as current config:

| | |
| --- | --- |
| minutes ≥90% in 06:00–07:00Z | **three** — 06:21 (100.0), 06:22 (97.7), 06:38 (90.2) |
| their shape | 06:21–06:22 are **consecutive** (one ~2-minute pin); 06:38 is isolated, 16 min later |
| buckets the alarm scored | 06:17, 06:22, 06:37 → 3 of 5, rule satisfied |
| why three, from two events | the 06:21→06:22 pin **split across the 06:22 bucket boundary**, scoring twice |
| CPU when the page fired | **60.1%** — six minutes after the last breaching minute; cleared in 60s |

So two real spike events became three "breaching periods," and a genuine 2-minute pin was reported
as a 15-minute saturation. A wall-clock reconstruction of the same window finds only **2** buckets
and makes the firing look impossible rather than mistuned — which is the trap the paragraph above
is about.

At `Maximum` over a 300s period a "period" was not a duration at all, so the old description's
"15 of the last 25 minutes" was unproducible by that config — which is the finding behind #1512
and the reason for #1647. Under the deployed `Period: 60` / 4-of-5 a breaching "period" **is** one
breaching minute, so the count means what it says; the `evaluatedDatapoints` read above is still
the right first move on any firing you cannot account for. Record firings of this shape on #1512.

### Was it a scale-out? A new task pins the metric while it boots

`labs-jj-deploy-in-progress` suppresses boots from a deploy. Boots from autoscaling are not
suppressed, and the metric cannot tell them apart from a pin. `tools/perf_triage.py` prints every
`SCALE-OUT` and returns `paged_by_task_boots` when each breaching minute before a CPU page sits
inside a boot.

Measured 2026-10-21 to 11-05: all 40 scale-outs breached 90% within 5 minutes, usually for 1-2
minutes. A single boot cannot reach 4 of 5. Two boots about 3 minutes apart can, shaped
`100 100 2 100 100`, and target tracking spaces them about that far apart. Of 14 such pairs, one
scored 4 and paged: 2026-11-05 08:51Z (#2872). The low minute between boots is the tell, because a
request pinning a running task does not drop to 2% and come back.

**Boots are not always routine.** A `mem70` scale-out means memory rose, and if workers were
OOM-killed in the same minutes, a request filled memory and the boots are its symptom. The tool then
returns `paged_by_oom_scale_out` with a `WORKERS KILLED` line (kills and peak web memory around the
page) instead of `paged_by_task_boots`; go to §8, then §3. 2026-11-19 06:02Z paged this way: a
snapshot preview took web memory to 97–100%, two workers were killed, and both scale-outs followed.

A boot-shaped page does not mean nothing happened. `labs-jj-web-mem70` scaling out means memory
rose, so read memory and worker kills as below. It does mean there is no request path to hunt for
this page. A task ECS replaced after a crash is not a scale-out, so it stays `paged_below_sustained`.

### A CPU page can be a LAGGING proxy for a memory problem

This is why the shape matters, and it is the part the CPU signal cannot tell you. Same incident:
three gunicorn OOM `SIGKILL`s at 06:21:00 and 06:21:30 with `MemoryUtilization` at **90.4%** — and
the CPU page arrived at 06:44, **23 minutes after the kills**, clearing 60 seconds later. CPU
spiked as a *consequence* of workers dying and rebooting, so the alarm was neither crying wolf nor
naming the cause.

So on a `labs-jj-web-cpu-high` page whose per-minute shape is spiky, check the kill signal for the
same window **before** concluding anything about CPU:

```bash
aws cloudwatch get-metric-statistics --profile labs-observe --region us-east-1 \
  --namespace "Labs/Web" --metric-name WorkerKilled \
  --start-time 2026-09-08T15:10:00Z --end-time 2026-09-09T07:30:00Z \
  --period 1800 --statistics Sum --output text --query 'Datapoints[].[Timestamp,Sum]'
```

Then reconcile against the logs — `filter @message like /SIGKILL/` on `/ecs/labs-jj-web` — and
require the two to agree before reporting a count. The metric alone is weak evidence for a claim
anyone will act on; metric plus matching log lines is strong. (2026-09-09: both read exactly **7**
across three tasks, every 30-minute bucket reconciling with its log timestamps.) See #1575.

## 2. Is anything actually wrong?

```bash
END=$(date -u +%Y-%m-%dT%H:%M:%SZ); START=$(date -u -v-3H +%Y-%m-%dT%H:%M:%SZ)
for SVC in labs-jj-web labs-jj-worker; do
  echo "=== $SVC ==="
  aws cloudwatch get-metric-statistics --profile labs-observe --region us-east-1 \
    --namespace AWS/ECS --metric-name CPUUtilization \
    --dimensions Name=ClusterName,Value=labs-jj-cluster Name=ServiceName,Value=$SVC \
    --start-time "$START" --end-time "$END" --period 300 --statistics Average \
    --output text | sort -k3 | tail -12
done
```

**Read the web-vs-worker contrast, not the absolute numbers.** It is the single
most diagnostic comparison available and it resolves the biggest fork in one
step:

- web high, worker low → a **request path**. Go to §3.
- worker high, web low → a **Celery task**. Investigate `/ecs/labs-jj-worker`; the site is collateral damage.
- both low → not a compute problem. Go to §4, then §6.

Baseline: median web CPU is **0.8%**. Anything sustained above 90% is real.

## 2a. The one-query signals — memory, streams, and who

Each of these exists because an alarm investigation ended "cause unknown, the data
was not there". Read them before building a hypothesis. `$S`/`$E` are UTC
timestamps with a `Z`. Metrics work under `--profile labs-observe` today; the log
lines are on `/ecs/labs-jj-web` (`--profile labs`) and, once the
`labs-jj-observe-pipeline` stack carries the scrubber that passes them, scrubbed in
`/labs-jj/observe/request-telemetry` (`--profile labs-observe`).

| Question | Signal | Where |
| --- | --- | --- |
| Is ONE requester most of the traffic? (Sep 1, Oct 13 ×2, Oct 14, Oct 29 / #2769) | `TopRequesterShare` (%), `TopRequesterRequests`, `ActiveRequesters`, `WindowRequests` — per web worker per 60 s, **no dimensions** | `Labs/Requests` metrics |
| …and who / what kind of client? | `event = "top_requester"`: `top_requester` (Dimagi staff/system account by labs username; **anyone else is `u:<hmac>`**, never a name), `top_user_agent_class` (browser / curl / python / node / agent / other / none), `top_route` | telemetry log line, written when the top requester made ≥ 20 requests in the window |
| Which heavy request grew the worker? (#1575, 2026-09-09 "peak RSS, not elapsed time") | every `slow_request` line: `rss_kb`, `rss_delta_kb`, `maxrss_kb`, `maxrss_rise_kb`; metrics `HeavyRequestRssDeltaKb` / `HeavyRequestMaxRssRiseKb` by `route`, slow/fan-out requests only | log line + `Labs/Requests` metrics |
| How long did a STREAM really run, and did it finish? | `Labs/Streams` by `route`: `StreamStarted` (at headers), `StreamFinished`, `StreamDuration`, `StreamRssPeakRiseKb`, `StreamMaxRssRiseKb`; `event = "stream_end"` line when slow, closed, errored or ≥ 50 MB growth | metrics + log line |
| Was a pipeline fan-out OOM-killed mid-way, and how big had it got? | `event = "pipeline_stream"`: `phase` start → step (per pipeline × opp: `rows`, `from_cache`, `rss_kb`, `rss_peak_rise_kb`) → end. **A killed stream has no `end`.** | log line |
| What does a fair draw of requests look like? | `sampled = 1` now covers **every path except `/health/` and `/static/`** (was `/audit/image/` only, which held zero events in 62 alarm hours) | `slow_request` lines |

`Labs/Requests` `RequestLatency` for a streaming route is time to HEADERS (the
pipeline stream reads ~64 ms there while it pins a core); read `StreamDuration`.
All memory numbers are per worker PROCESS, so a concurrent neighbour's growth can
land on the request that finished — trust a pattern across lines, not one line.

**One requester?** (`Maximum` across workers; read the share WITH the count):

```bash
aws cloudwatch get-metric-data --profile labs-observe --region us-east-1 \
  --start-time $S --end-time $E --metric-data-queries '[
  {"Id":"share","MetricStat":{"Metric":{"Namespace":"Labs/Requests","MetricName":"TopRequesterShare"},"Period":300,"Stat":"Maximum"}},
  {"Id":"top","MetricStat":{"Metric":{"Namespace":"Labs/Requests","MetricName":"TopRequesterRequests"},"Period":300,"Stat":"Maximum"}}]'
```

Share ≥ 80% with `top` ≥ 100 per 5 min is the looping-client shape. Then name it
(Logs Insights, observe group or raw web group):

```
fields @timestamp, top_requester, top_requester_kind, top_user_agent_class, top_route, top_requests, top_share_pct, requests
| filter event = "top_requester"
| stats sum(top_requests) as n, max(top_share_pct) as peak_share by top_requester, top_user_agent_class, top_route
| sort n desc
```

**Killed streams** (started minus finished, per route):

```bash
cat > killed.json <<'EOF'
[{"Id":"s","Expression":"SEARCH('{Labs/Streams,route} MetricName=\"StreamStarted\"', 'Sum', 300)","ReturnData":false},
 {"Id":"f","Expression":"SEARCH('{Labs/Streams,route} MetricName=\"StreamFinished\"', 'Sum', 300)","ReturnData":false},
 {"Id":"killed","Expression":"SUM(s) - SUM(f)"}]
EOF
aws cloudwatch get-metric-data --profile labs-observe --region us-east-1 \
  --start-time $S --end-time $E --metric-data-queries file://killed.json
```

A positive `killed` in a window with a `SIGKILL` (§1, "lagging proxy") is the
stream that held the memory. Which one, and how big it got:

```
fields @timestamp, stream_id, phase, definition_id, pipeline_id, rows, total_rows, rss_kb, rss_peak_rise_kb
| filter event = "pipeline_stream"
| stats latest(phase) as last_phase, max(rss_peak_rise_kb) as grew_kb, max(total_rows) as rows, max(elapsed_ms) as ms by stream_id, definition_id
| filter last_phase != "end"
| sort grew_kb desc
```

**Heavy requests by memory** (`Maximum`, every route that had one):

```bash
cat > heavy.json <<'EOF'
[{"Id":"m","Expression":"SEARCH('{Labs/Requests,route} MetricName=\"HeavyRequestMaxRssRiseKb\"', 'Maximum', 300)"}]
EOF
aws cloudwatch get-metric-data --profile labs-observe --region us-east-1 \
  --start-time $S --end-time $E --metric-data-queries file://heavy.json
```

The #1575 falsifier: pipeline-stream rows with a multi-hundred-MB `grew_kb`
confirm the attribution; small ones mean the memory is coming from elsewhere.

---

## 3. Which request, and why is it expensive

**First, no SSO: which route.** Every labs request writes the `Labs/Requests` metrics
(`route`, `method`, `status_class`; README § Why there are two layers of request telemetry),
so labs-observe can rank routes by total time in the window:

```bash
aws cloudwatch get-metric-data --profile labs-observe --region us-east-1 \
  --start-time <page-30m>Z --end-time <page>Z --metric-data-queries \
  '[{"Id":"q","Period":300,"Expression":"SELECT SUM(RequestLatency) FROM \"Labs/Requests\" GROUP BY route ORDER BY SUM() DESC LIMIT 5"}]'
```

Swap `SUM(RequestLatency)` for `MAX(RequestLatency)` to find the single slowest route, or add
`WHERE status_class = '5xx'` to `SUM(RequestCount)` for errors (§10). The route names the view;
the app telemetry below says why it was expensive.

A route `mcp:<tool>` is an agent's MCP tool call (`status_class = 'tool_error'` when the tool
failed; the HTTP answer is still a 200). `/mcp/` is in the labs target group, so a few slow calls
in a quiet period page `labs-jj-alb-latency-high` on their own. Who made them, and whether they
timed out: `ops_audit_events` with `source: "mcp"` over the window (`mcp:data_query` failures carry
`metadata.error`). The ALB's `target_s` for a streamed MCP answer is time to FIRST byte, so a
group of calls all near 15.1s is the keepalive ping, not how long the calls took (2026-12-02:
`data_query` hit its 20s limit 13 times in 7 minutes and the ALB showed 15.1s for each).

**Why a `data_query` timed out:** `ops_explain_data_query` (opportunity ids + the SQL) plans the
exact statement `data_query` runs, as `labs_data_reader` under its grants, with EXPLAIN and no
ANALYZE, so nothing executes and no row comes back. Its `summary` names any sequential scan of
`labs_raw_visit_cache` and any read of it inside a nested loop (the 2026-12-02 shape), and
`cache_statistics` says whether the planner has heard of the opportunities. A plan with neither
means the time goes in reading rows (e.g. `form_json` detoast), which no plan can show. The audit
trail keeps only the SQL's sha256, so the SQL comes from whoever ran it; the explain's own audit
row carries the same hash for the same text.

Without the SQL, the `explorer_query` row still says what the query cost: `elapsed_ms`,
`form_unpacks` (how often it unpacks each visit's form), `relations` (what it read), `semantic`
(`offered` / `not_offered` / `none`: whether the governed measures were there to read) and, on
`table_not_allowed`, `refused_relations` (the family it reached for, never the name). **Count
queries by `request_id`, not rows:** a success writes one row per opportunity, a failure writes one.

**Short query, few form reads, still timed out: compare it with the disk, not the SQL.** `ReadIOPS`
/ `WriteIOPS`, `ReadThroughput` / `WriteThroughput`, `ReadLatency` and `DiskQueueDepth` at
`--period 60` for that minute. The volume is gp3 under 400 GiB, which is a fixed 3,000 IOPS and
125 MiB/s (neither can be provisioned until 400 GiB). A queue of 5+ with latency of several ms is
a disk wait: forms read from disk because they were not in cache, or another job writing in the
same minute. A queue near zero is CPU or the SQL itself, and a bigger disk would not help it.

`labs-jj-alb-latency-high` reads the **labs web target group** only and counts **requests over
10s per minute** (`TC(10:)` on `TargetResponseTime`): it pages when 2+ of them land in each of 5
of the last 20 minutes. Until 2026-12-08 it was a 5-minute p95 gated on 40+ requests (#2768),
which flapped: CloudWatch re-buckets a 300s period every minute, so one slow spell scored 3
breaching periods, then 2, then 3, and paged up to 4 times. A per-minute count has no bucket
phase. Replay any change before shipping it:
`python3 tools/latency_alarm_replay.py --days 30` (labs-observe, no SSO) reads every labs request
from `/labs-jj/observe/alb-requests` and prints each rule's pages beside the real ones; check the
live rule reproduces the real pages before believing a candidate. **Did agents page it?** Add
`--exclude-route /mcp/`: every rule is replayed again without MCP calls. `TargetResponseTime` can't
be filtered by route, and a `data_query` running past 15s reads as a ~15.1s request (its
keepalive), so a page that disappears without `/mcp/` was agents' tool calls, not web users
waiting. Over 11-28..12-10, the 12-02 and 12-10 episodes (5 pages) went away like this, and the
other three stayed. Since #3588 the alarm does this itself: it subtracts `SlowToolCalls`
(Labs/Requests, no dimensions; one per MCP tool call over 10s, stamped when the ALB saw its first
byte), so `--exclude-route /mcp/` is the replay of the live rule. A page that still names `mcp:*`
routes in the ranking means the two counts disagreed in some minute; compare `SlowToolCalls` with
the ALB's `TC(10:)` per minute. The ALB-wide p95 also counts
canopy-web, whose night-time p95 runs ~14s on 250-400 requests per 5 minutes; that, not labs, is
what flapped the alarm 10 times on 2026-10-28/29. So an ALB-wide p95 graph is not evidence about
labs.

**Who was waiting?** The ranking names the route, not the person, and a slow page is often one
login. Ask before you treat it as people waiting (labs-observe, Logs Insights on `/ecs/labs-jj-web`):

```
filter ispresent(outbound_calls) and duration_ms > 10000
| stats count(*) as cnt, max(duration_ms) as worst by path, username | sort cnt desc
```

If it is all `hal`, it is an agent timing the page on production, as at 2026-12-31 16:19Z (23 of 23
requests, before-and-after timings of a speed fix). Nobody waited, but the page is still that slow
for the next person, so check the slow path has a fix or an owner before closing it.

**Second, did a deploy finish just before the slow minutes?** Run the §5 `describe-services`
events and look for `deployment completed` up to ~10 minutes before the first breaching minute.
`labs-jj-deploy-in-progress` mutes the CPU alarms during a rollout, not this one, so a page shortly
after a deploy is expected and needs no request-path hunt. The tell is in
`/labs-jj/observe/alb-requests`: the slow requests all sit on the new task IPs (`target`), in the first
minutes after they registered, and the same route was fast before the rollout and again a few
minutes after it. Users really did wait, so it is a real page. The fix is fewer back-to-back
deploys while people are working, or warming the new tasks, not a code path. **Before you blame the
deploy, group the slow requests by `db_slowest_fp`.** 2026-12-11 10:59Z was first put down to
three deploys, because `/labs/workflow/api/{id}/pipeline-query/` took 30-93s on two new tasks.
That route's slowest calls share one statement (`89472214bcf8`: up to 57s on 12-08, 92s on
12-11, and 24s on 12-22 with no deploy near it): a page of `labs_computed_visit_cache` ordered by
`id`, for which Postgres can walk the whole table's primary key to reach one slot's rows.
`ORDER BY id LIMIT n` on a table shared by many opportunities is the shape to look for.

**Primary source — app telemetry.** CloudWatch Logs Insights on
`/ecs/labs-jj-web`:

```
fields @timestamp, path, duration_ms, outbound_calls, db_queries, reason, username
| filter ispresent(outbound_calls)
| sort duration_ms desc
| limit 50
```

Emitted by `connect_labs/utils/request_telemetry.py` for any request over ~3s,
~20 outbound HTTP calls, or ~100 DB queries. Branch on `reason`:

| `reason` | Conclusion | Fix shape |
| --- | --- | --- |
| `outbound_fanout` | one request made N remote calls — **the 2026-07-29 bug** | memoise the resolution, batch into one call, or move off the request path |
| `db_fanout` | N+1 in the ORM | `select_related` / `prefetch_related` |
| `slow` alone | heavy computation or a slow dependency | read the `*_ms` split below before profiling anything |

`outbound_by_host` names the victim. A single request showing
`{"connect.dimagi.com": 139}` **is** a fan-out — no further proof needed.

**For `slow` alone, the counts cannot answer it — the split can.** Every line
carries `outbound_ms`, `db_ms`, `retry_wait_ms` and `self_ms` (whatever is left
after all three waits):

| Dominant term | Conclusion | Fix shape |
| --- | --- | --- |
| `outbound_ms` | we are waiting on an upstream, usually Connect | cache/batch the call, or move it off the request path; if Connect itself is slow, that is a Connect bug — file it there |
| `db_ms` | a genuinely expensive query, not an N+1 (the count would be low) | `db_slowest_ms` and `db_slowest_sql` name the worst statement, with its literals removed (the scrubbed copy keeps only the ms and `db_slowest_fp`); read the plan; index or narrow it. RDS keeps no slow-query log, so this line is the record |
| `retry_wait_ms` | we are sleeping between retries, so the upstream is FAILING, not merely slow | fix the upstream, or reconsider the backoff; `retry_waits` is the attempt count minus one |
| `self_ms` | our own Python — **but see the caveat below before you believe it** | profile the view |

This split exists because 2026-08-11 hit a shape the counts alone could not
resolve: `/audit/api/<id>/bulk-data/` at 9–87s on **2** outbound calls and ~16
queries. Too few calls for `outbound_fanout`, too few queries for `db_fanout`,
and nothing recorded said where the seconds went. Read these three before
forming a hypothesis; they are cheaper than being wrong.

### `self_ms` is a REMAINDER, not a measurement — check the clients first

`self_ms` is computed as `duration_ms - outbound_ms - db_ms - retry_wait_ms`. It is
not observed; it is whatever the others failed to account for. So an outbound call
made by a client that does **not** report itself does not merely go uncounted — it
is silently reclassified as our own Python, and this table then sends you to
profile a view that is sitting on a socket.

The same trap has now caught three different kinds of wait, which is the pattern
worth carrying rather than the three instances: an unmeasured *call* (#1298), an
unmeasured *body download* (#1386), and an unmeasured *sleep* (#1435). Each was
invisible for a different reason and each surfaced identically — as our CPU. When
a residual is large, the question is never "which of our functions is hot"; it is
"what am I not measuring yet".

**Read `cpu_ms` beside it first.** `self_ms` of 25,000 with `cpu_ms` of 500 is a thread asleep, not
a hot view, and there is nothing to profile. Many such lines on one route with nearly the SAME
duration are a deliberate wait at its limit, called again and again by a page: on 2026-12-31 the
Data page's load waited 25 s per call for its worker job, back to back, and paged
`labs-jj-alb-latency-high` with web CPU idle. A page's request should answer in a few seconds
and the page should pause before asking again (`labsdata/loads.py` `PAGE_WAIT_SECONDS`).

**Data page SQL is `db_ms`, named `labsdata reader statement`** (`db_slowest_fp` `8ec7d18ba1bd`). It
runs on its own login (`labsdata/reader_login.py`), which Django's query timer cannot see, so lines
written before that was billed (2026-12-31) show a 10 s query as `db_ms` 300 and `self_ms` 10,000.
The label is fixed on purpose: a person wrote the SQL, and only its hash is kept (audit trail).
Any other connection opened outside Django must call `request_telemetry.record_database_statement`.

Counting is opt-in. A client is instrumented only if it was built with
`event_hooks=request_telemetry.httpx_event_hooks()`, or calls
`request_telemetry.record_outbound_call()` itself. **A bare `httpx.get(...)` takes
no hooks and can never be counted.** Before trusting a dominant `self_ms`:

```bash
grep -rn "httpx.Client(\|httpx.get(\|httpx.post(" --include="*.py" connect_labs/ \
  | grep -v request_telemetry
```

and confirm every client on the path in question reports itself.

The cheap cross-check that does not depend on any of this: **httpx logs every
request at INFO**, so the web log has the ground truth regardless of who opted in.
(Since 2026-10-29 those lines carry no query string and `{id}` for id-like path segments --
`connect_labs/utils/log_scrub.py` -- so count by host and path shape, not by exact URL.)
Pull the raw lines for the request's own time window and count them.

*Why this is here:* on 2026-08-26 `/labs/workflow/<id>/run/` logged
`outbound_calls: 0, outbound_ms: 0, self_ms: 15832` — a textbook "our own Python"
read. It was making **22 sequential Google Drive round-trips**. `DriveClient` used
the module-level `httpx.get` and `ExportAPIClient` had omitted the hooks; only
`api_client.py` had opted in, so two entire integrations were invisible and every
second they spent waiting was booked to us. Both report themselves as of #1300 —
but the general trap outlives that fix, because the next client added will not be
instrumented either unless someone remembers. `outbound_calls: 0` means *nothing
that opted in made a call*; it does not mean no call was made.

**If that returns nothing**, the app was too saturated to log, or the telemetry
predates the request. Fall back to ALB access logs, recorded outside the process:

```bash
aws s3 cp s3://labs-jj-alb-access-logs/alb/AWSLogs/858923557655/elasticloadbalancing/us-east-1/$(date -u +%Y/%m/%d)/ \
  ./alblogs --recursive --profile labs --exclude "*" --include "*.log.gz"
gunzip -rf ./alblogs
python3 - <<'PY'
import glob, collections
rows=[]
for f in glob.glob("./alblogs/**/*.log", recursive=True):
    for line in open(f):
        p=line.split()
        if len(p) < 14: continue
        try: rows.append((float(p[6]), p[8], p[13].strip('"').split('?')[0]))
        except (ValueError, IndexError): pass
agg=collections.defaultdict(list)
for t,s,u in rows: agg[u].append(t)
for u,ts in sorted(agg.items(), key=lambda kv:-sum(kv[1]))[:10]:
    print(f"total={sum(ts):8.2f}s n={len(ts):>5} avg={sum(ts)/len(ts):6.3f}s {u}")
PY
```

Rank by **total time consumed**, not by slowest single request: a 0.3s endpoint
called 5,000 times hurts more than one 40s request, and only the total exposes it.

## 4. Database

Check it to **rule it out**, and expect to. Move on quickly unless connections
are the thing moving.

```bash
END=$(date -u +%Y-%m-%dT%H:%M:%SZ); START=$(date -u -v-3H +%Y-%m-%dT%H:%M:%SZ)
for M in CPUUtilization DatabaseConnections ReadLatency WriteLatency; do
  echo "=== $M ==="
  aws cloudwatch get-metric-statistics --profile labs-observe --region us-east-1 \
    --namespace AWS/RDS --metric-name $M \
    --dimensions Name=DBInstanceIdentifier,Value=labs-jj-postgres \
    --start-time "$START" --end-time "$END" --period 300 --statistics Average Maximum \
    --output text | sort -k3 | tail -8
done
```

Baselines: CPU 7–12%, read/write latency sub-millisecond, ~829 connection slots.
Connections are instance-wide on a SHARED database (labs, canopy-web, ace-web,
Formplayer): labs holds ~10, each Formplayer task opens a pool of up to 20, and since
2026-11-23 canopy-web holds one idle connection per live WebSocket, so the floor follows the canopy fleet (15–75 on 2026-11-24;
canopy-web#2889).

**`labs-jj-rds-connections-high`: find out who holds them before anything else.** The
metric cannot tell the databases apart. One read-only command can, with no AWS
credentials: run `db_connection_holders` through the `run-labs-command` workflow. It
prints connections per database and state, how many client addresses hold them (one
address holding dozens means one task), and the most common last statement on the idle
ones with literals stripped. On 2026-11-24 the page read 104. Labs held ~10, and one
canopy-web task held 57–63, of which 36 had ended on its PAT `last_used_at` stamp.
Only when `commcare_connect` holds the climb does the labs request-path triage below
apply.

**A sudden step that then stays flat, at low RDS CPU, can be a new task opening its
pool.** List what started in that minute (no labs sign-in needed):

```bash
P="--profile labs-observe --region us-east-1 --cluster labs-jj-cluster"
aws ecs describe-tasks $P --tasks $(aws ecs list-tasks $P --query 'taskArns[]' --output text) \
  --query 'sort_by(tasks,&startedAt)[].[startedAt,group,taskDefinitionArn]' --output text
```

For a task that has already ended, add `--desired-status STOPPED` to `list-tasks` (ECS keeps
those for about an hour). A group of `family:<name>` rather than `service:<name>` is a one-off
task somebody started by hand. `aws ecs describe-task-definition` then shows its pool size and,
in `registeredBy`, which role made it. On 2026-12-23 the page read 130: three test copies of
Formplayer started at 19:36:18Z and the count went from 73 to 130 within two minutes, against
3 x `DB_POOL_SIZE` 20. A test copy that points at this database should set a small `DB_POOL_SIZE`.

**A spike that is already over: the holders are gone, so ask who was ASKING.**
`db_connection_holders` and `ops_db_connections` read the database now, and a short spike
has drained before a turn reads the page. First re-read the metric at `--period 60`: the
`--period 300` query above averages a 2-minute spike down to nothing. If it rose and fell
within minutes (a leak climbs and doesn't dip), look at the requests in those minutes:
- ALB log, by route: Logs Insights on `/labs-jj/observe/alb-requests` with
  `stats count(*) as n, sum(target_s) as busy_s, max(target_s) as max_s by target_group, route, target_status | sort n desc`.
  Many slow requests on one route is the pile-up. Field names are `route`, `target_s`,
  `target_status` and `elb_status`; there is no `request_url`.
- Who: `ops_audit_events` with `group_by: ["minute", "source", "username"]`, then
  `["path", "status_code"]` for the user whose events jumped. Audit rows are not requests
  (#2769), so take the request count from the ALB log.

On 2026-12-10 the page read 154 for two minutes. The ALB log showed 296 `GET
/labs/workflow/api/run/{id}/` 404s at 6.4 s each, and the audit trail put them on one
user's run pages: render code was probing consecutive run ids, and each miss ran
`get_run`'s per-opportunity fallback (#2769).

**`labs-jj-rds-free-storage-low`:** read the allocation and autoscaling ceiling, then the rate:

```bash
aws rds describe-db-instances --profile labs-observe --region us-east-1 \
  --db-instance-identifier labs-jj-postgres \
  --query 'DBInstances[0].[AllocatedStorage,MaxAllocatedStorage]'
aws cloudwatch get-metric-statistics --profile labs-observe --region us-east-1 \
  --namespace AWS/RDS --metric-name FreeStorageSpace \
  --dimensions Name=DBInstanceIdentifier,Value=labs-jj-postgres \
  --start-time <page-24h>Z --end-time <page>Z --period 3600 --statistics Minimum
```

The alarm fires under 8 GiB free, below autoscaling's 10%-free trigger, so a page means
autoscaling did not grow the volume. Allocated at the ceiling means it cannot; under the ceiling,
check for a resize in the last 6 hours (its cooldown) or growth faster than it adds space. A
resize is a write (§6). A full disk
also stops beat's hourly cache cleanup, so it does not recover on its own.

Then find **who holds the disk** — `FreeStorageSpace` is instance-wide, and the instance is shared
with canopy-web and ace-web. The labs MCP tool **`ops_db_storage`** (Labs Admin, no AWS) returns
every database's size and labs' largest tables with heap / index / toast bytes, live and dead
tuples and the last autovacuum. Dead tuples far above live ones with no recent autovacuum is bloat
(a `VACUUM`, not a resize); live tuples is growth (find the writer, then its retention). The visit
caches alone are in `ops_cache_stats`; they are not the only candidates. On 2026-11-30 the page
followed ~55 GiB of growth over 2026-11-16..22 of which the visit caches held only ~27 GiB, and
`pg_stat_statements` (`ops_query_stats` ordered by `rows`) showed the durable `workers_*` and
`pulse_*` tables taking tens of millions of inserts — which nothing could size until this tool.

**Connections are a symptom, not a cause.** Sync Django views under ASGI each
hold a connection from the asgiref thread pool, so a request pile-up shows here
first. High connections + low DB CPU = slow requests holding connections. Fix the
requests (§3), not the database. Only conclude "database" if CPU or IO latency is
also elevated.

## 5. Did something ship?

```bash
aws ecs describe-services --profile labs-observe --region us-east-1 \
  --cluster labs-jj-cluster --services labs-jj-web \
  --query 'services[0].events[0:10].[createdAt,message]' --output text
git log --oneline --since="6 hours ago"
```

Failure starting at a deploy boundary = regression until disproven. Inverse rule:
an abrupt **drop** in CPU or connections with **no** ECS event is a process
recycle or the workload ending — not evidence your fix worked.

## 6. Mitigate, then fix

```bash
# Add capacity (buys time; does not fix a fan-out)
aws ecs update-service --profile labs --region us-east-1 \
  --cluster labs-jj-cluster --service labs-jj-web --desired-count 4

# Recycle a wedged task
aws ecs update-service --profile labs --region us-east-1 \
  --cluster labs-jj-cluster --service labs-jj-web --force-new-deployment
```

Each extra task costs **$42.53/month** (1 vCPU + 4 GB Fargate, us-east-1).

**Scaling is not a fix for a fan-out.** N remote calls per request stays N; you
have only bought parallelism, and you have also raised the ceiling on concurrent
DB connections against a ~155-slot instance. Fix the request path.

## 7. Close the loop

Record the review as an audit event (`POST /labs/audit-trail/`) naming what was
checked. §164.308(a)(1)(ii)(D) requires the activity review to be *practised*,
and the review itself is an auditable event.

## 8. Worker kills (`labs-jj-web-worker-crash-loop`, `-web-worker-kill-rate-actionable`)

Kills and memory at one-minute resolution, both labs-observe:

```bash
aws cloudwatch get-metric-statistics --profile labs-observe --region us-east-1 \
  --namespace Labs/Web --metric-name WorkerKilled --statistics Sum --period 60 \
  --start-time <page-1h>Z --end-time <page>Z
aws cloudwatch get-metric-statistics --profile labs-observe --region us-east-1 \
  --namespace AWS/ECS --metric-name MemoryUtilization --statistics Maximum --period 60 \
  --dimensions Name=ClusterName,Value=labs-jj-cluster Name=ServiceName,Value=labs-jj-web \
  --start-time <page-1h>Z --end-time <page>Z
```

These are kernel OOM kills of single requests, so the memory gauge often reads normal. Three
causes seen: one request materialising a whole opportunity's visits (a large
`[SQL] Loaded N visits` near the kills), the RawVisitCache stampede (#1361), where several
workers rebuild one opportunity's cache at once, and a viewer re-previewing a run's snapshot
(`labs/workflow/api/run/<id>/snapshot/preview/`, #2810): several 5-8 minute requests at once,
`perf_triage --hours 3` lists them, and the kills line up with memory at 85-99% and no deploy
(2026-11-19: 17 kills in 70 minutes). Also, the alarm's 30-minute sum can clear a minute after
it fires (4 in the next bucket) while kills continue, so read the per-minute kills above
before treating an `OK:` as recovery. Reading the logs needs `labs` SSO
(`tools/kill_stampede_triage.py`). Since 2026-10-29 (#2776) outbound-request lines carry no
query string, so the exact tell (one `last_id` cursor repeating across web tasks) survives
only in older lines. Newer lines end in non-identifying facts --
`[query: page_size=2500 paginated=true has_cursor=false]` (never the cursor value) -- and the
tool reads those as `concurrent_repagination`: several tasks fetching 2500-row `user_visits`
pages in the same 2-minute bin. That is the #1361 shape but cannot prove the tasks walked the
same opportunity. Lines logged between #2776 and the facts suffix carry neither; the tool
reports them as `blind_window` (no evidence either way), and only `no_repagination_seen`
means "probably not #1361".

## 9. Job alarms (AI review, synthetic jobs)

These say a background job failed. The site is usually fine.

- **`labs-jj-worker-broker-unreachable`**: the exception. No job runs at all, and any web
  request that enqueues (`pipeline-query`, cache warms, analytics events) returns 500. The
  worker's own line names the cause:

  ```bash
  aws logs filter-log-events --profile labs-observe --region us-east-1 \
    --log-group-name /ecs/labs-jj-worker --filter-pattern '"Cannot connect to"' \
    --start-time <page-1h in ms> --max-items 5
  ```

  An AUTH error (`HELLO must be called…`, `NOAUTH`, `WRONGPASS`) starting with a deploy means the
  URL or token the task gets is wrong. Check whether the logged URL has a `:**@` (a password). Its
  absence on 2026-12-16 was Celery reading the `CELERY_BROKER_URL` env var before the setting
  (#3690). A timeout or refused connection means the node, its security group, or a failover.
  Once it clears, jobs enqueued during the outage were never queued: re-run them.

- **`labs-jj-claude-key-refused`**: Anthropic answered 401 or 403 to the Claude API key labs has
  saved, so every AI feature fails, on web and worker alike. The line carries the status, never
  the key:

  ```bash
  aws logs filter-log-events --profile labs-observe --region us-east-1 \
    --log-group-name /ecs/labs-jj-worker --filter-pattern '"refused the saved API key"' \
    --start-time <page-1h in ms> --max-items 5
  ```

  The fix is a person's: Dimagi staff save a working key at Labs Admin › Claude API key. It is
  checked on save and in force at once, with no deploy. Then re-run what failed meanwhile. The
  weekly changelog (GitHub Actions) uses its own copy of a key, which this does not cover.

- **`labs-jj-ai-review-empty-audit`**: `Labs/AIReview` `EmptyAudit` (Sum, `--period 300`) says
  how many runs and when. **Why, with no SSO and no job record:** `EmptyAuditSkips` by `reason`
  counts the skipped images of each empty run (`no_reviewer_reading` is a field-path misconfig,
  `image_download_failed` a blob fetch -- `synth-*` blobs go through the synthetic image server --
  `image_empty` a photo field with no file):

  ```bash
  aws cloudwatch get-metric-data --profile labs-observe --region us-east-1 \
    --start-time <page-1h>Z --end-time <page>Z --metric-data-queries \
    '[{"Id":"q","Period":300,"Expression":"SELECT SUM(EmptyAuditSkips) FROM \"Labs/AIReview\" GROUP BY reason"}]'
  ```

  Which run and opportunity: `ops_audit_events` with `resource_type=AuditCreationJob` over the
  window. The same breakdown is on the job record (`result.ai_review.skip_reasons`), which
  `ops_ai_review_tally` reads only for a labs-only opportunity; a real one's is on Connect.

  **Which field, for `no_reviewer_reading`:** the job record carries it as
  `result.ai_review.missing_reading_fields` and in the run's completion message
  (`result.ai_review_note`, which the person who ran the audit sees). From AWS, still with no
  SSO: the run's celery `request_id` in `ops_audit_events` is `celery:<task-id>`, and its first
  8 hex characters tag every worker line:

  ```bash
  aws logs filter-log-events --profile labs-observe --region us-east-1 \
    --log-group-name /ecs/labs-jj-worker --filter-pattern '"AIReview:<first 8 hex>"' \
    --start-time <run start in ms> --end-time <page in ms>
  ```

  The `needs reading field` lines name the image path, the configured comparison field, and the
  fields that did carry values. "fields with values: none" on every image means the comparison
  field is either not a path on that photo's form or was never filled in. **Who fixes it depends on
  where the field came from.** The Bulk Image Audit and Weekly Dual-Track pages hard-code the field
  and offer no setting, so there it is a code fix: `KMC_REGISTRATION_WEIGHT_FIELDS` in
  `connect_labs/audit/ai_review_config.py` maps a photo path to the reading on its own form. (Two
  pages in December 2026 were registration weight photos, `child_details/…`, compared with the
  follow-up form's `child_weight_visit`.) Where the page lets the person pick the field, it is
  theirs to change.
- **`labs-jj-ai-classifier-saturation`**: `Labs/AIReview` `ClassifierTimeout` (Sum,
  `--period 300`) says burst or sustained. Then `python3 tools/classifier_outcomes.py`
  (`labs` SSO) counts runs in flight: two or more overlapping is #1231; one run means the gateway
  itself was slow.
- **`labs-jj-synthetic-job-overran`, `-machine-died`**: capture the stopped task ids before
  they age out (~1h):

  ```bash
  aws ecs list-tasks --profile labs-observe --region us-east-1 --cluster labs-jj-cluster \
    --family labs-jj-worker --desired-status STOPPED
  ```

  Then search `/ecs/labs-jj-worker` (`labs` SSO) for the line the alarm description quotes; its
  stream `worker/worker/<task id>` shows where the job stalled.

  **Which job, with no SSO:** the `task_stopped` record in `/labs-jj/observe/ecs-events`
  (`labs-observe`) carries `task_id`, `started_by` and `job_id` for the stop (exit code 124 on the
  overran one; `started_at` to `stopped_at` is the run time). Feed `job_id` to
  `synthetic_job_status`. Records written before the observe pipeline was redeployed with
  this projector have none of the three: `labs-jj-observe-pipeline` is deployed by hand.

## 10. 5xx and outage pages: name the service first

The ALB fronts four services (labs web, canopy-web, ace-web, Umami), and canopy-web and ace-web
use the same `labs-jj-postgres`. So answer "which service?" from metrics before reading any log.

- **Target 5xx** (`labs-jj-alb-target-5xx-high`, `-canopy-web-…`, `-ace-web-…`): the page names
  the service. For labs, rank the failing routes:

  ```bash
  aws cloudwatch get-metric-data --profile labs-observe --region us-east-1 \
    --start-time <page-30m>Z --end-time <page>Z --metric-data-queries \
    '[{"Id":"q","Period":300,"Expression":"SELECT SUM(RequestCount) FROM \"Labs/Requests\" WHERE status_class = '\''5xx'\'' GROUP BY route ORDER BY SUM() DESC LIMIT 5"}]'
  ```

  Then name what raised, from metrics alone (no SSO): a view that catches its own exception
  and answers 500 counts it as `HandledException` by `route` and `exception` class.

  ```bash
  aws cloudwatch get-metric-data --profile labs-observe --region us-east-1 \
    --start-time <page-30m>Z --end-time <page>Z --metric-data-queries \
    '[{"Id":"q","Period":300,"Expression":"SELECT SUM(HandledException) FROM \"Labs/Requests\" GROUP BY route, exception ORDER BY SUM() DESC LIMIT 5"}]'
  ```

  Only views that call `emit_handled_exception_metric` report (today `pipeline_rows_api`, the audit
  image view and a supply page opened at a past date); no row
  for a failing route means that route's 500 is not a handled one, so the traceback is in
  `/ecs/labs-jj-web` and needs the `labs` SSO session.

  **A 503 from a `supply/…` route is a past view (`?as_of=`) that could not be built.** The
  exception names which side to fix. `PastViewLocked`: another transaction holds the program's
  rows, so look for the request that is holding them, not at the ones that failed (`ops_db_connections`
  shows an old `idle in transaction`); usually it is another past view of the same program, and it is
  logged as a warning, not an error. `PastViewTooLong` or `PastViewStatementTimeout`: this rewind
  is itself the slow one. The program and date are in `/ecs/labs-jj-web`, on `past view refused:`.

  **A 502 from `pipeline-rows` or `pipeline-query` is labs' own answer, not a gateway error**: the
  background fill failed, and this is the reader hearing why. It is not a `HandledException`. The
  reason, the opportunity and the workflow are in the worker log, readable on `labs-observe`
  (Logs Insights on `/ecs/labs-jj-worker`):

  ```
  filter @message like /pipeline fill of/ and @message like /failed/
  | parse @message /pipeline fill of (?<alias>\S+) for (?<opp>\S+) \(workflow (?<wf>\d+)/
  | stats count(*) as fills by alias, opp, wf | sort fills desc
  ```

  Many fills for one opportunity is one open page asking again, not many people. An id of 10,000
  or more is synthetic: one labs is not serving answers 404 without a fill (since 2026-12-04).

  **canopy-web and ace-web have no `Labs/Requests` rows** (that metric is labs web's own). Their
  routes are in the ALB projection, which the observe role can read. One query, no SSO:

  ```bash
  QID=$(aws logs start-query --profile labs-observe --region us-east-1 \
    --log-group-name /labs-jj/observe/alb-requests --start-time <page-30m epoch s> --end-time <now epoch s> \
    --query-string 'filter target_group="labs-jj-canopy-web-tg" and target_status >= 500
      | stats count() as n, min(@timestamp) as first, max(@timestamp) as last by method, route, target_status
      | sort n desc | limit 10' --query queryId --output text)
  sleep 8; aws logs get-query-results --profile labs-observe --region us-east-1 --query-id "$QID"
  ```

  Swap the target group for `labs-jj-ace-web-tg`. A route of `/ws/...` with status 500 is a
  websocket handshake that raised before `accept()` (2026-11-12 10:35Z: 101 of them in 20 minutes,
  one route, `GET /ws/canopy-sessions/{id}/`, a client reconnecting in a loop while the ALB's
  success statuses for the same route stayed 101). The exception class is the
  `Labs/CanopyWeb` `AsgiExceptions` count (uvicorn's `Exception in ASGI application`) and
  `ErrorLines` by `logger`; the traceback itself is in `/ecs/labs-jj-canopy-web` (labs SSO).

  Every route failing at once points at the shared tier: read the RDS alarm states
  (`aws cloudwatch describe-alarms --profile labs-observe --region us-east-1 --alarm-name-prefix labs-jj-rds`).
  For canopy-web, a page in one or two buckets is usually its own migrating deploy (`gh run list
  -R dimagi-internal/canopy-web -w "Deploy to Labs (AWS)"`, #2404, #2454).
- **ELB 5xx** (`labs-jj-alb-5xx-high`) has no target-group dimension, and target 5xx cannot see
  it. A task that died sent nothing. Find the service that has no tasks:

  ```bash
  aws ecs describe-services --profile labs-observe --region us-east-1 \
    --cluster labs-jj-cluster \
    --services labs-jj-web labs-jj-canopy-web labs-jj-ace-web labs-jj-umami \
    --query 'services[].[serviceName,desiredCount,runningCount]' --output text
  ```

  **Desired 0 on every service is a deliberate stop, not a crash.** It is usually database
  maintenance; a manual snapshot of `labs-jj-postgres` taken at the same minute confirms it
  (`aws rds describe-db-snapshots --profile labs-observe --region us-east-1
  --db-instance-identifier labs-jj-postgres --snapshot-type manual`). Find the change that owns
  the window before doing anything else.

  **Don't answer this question from `HealthyHostCount`.** A target group with no registered
  targets emits **no datapoint**. It doesn't report 0. So `MIN(HealthyHostCount)` shows every
  service healthy right up to the last minute before the stop, and then shows nothing.
  (2026-11-06 21:34Z, the PG 16→18 cutover: all five services at desired 0, every site 503, and
  this query returned no value below 1.) Read it only for *partial* loss, where a service
  still has some targets registered.

- **No healthy targets** (`labs-jj-web-no-healthy-targets`), or a target group that dipped above:
  date the task deaths and replacements. `<svc>` is `labs-jj-web`, `labs-jj-canopy-web`,
  `labs-jj-ace-web` or `labs-jj-umami`:

  ```bash
  aws ecs describe-services --profile labs-observe --region us-east-1 \
    --cluster labs-jj-cluster --services <svc> \
    --query 'services[0].events[0:8].[createdAt,message]' --output text
  ```

  The stop **reason** is kept in `/labs-jj/observe/ecs-events` (no SSO, and it does not age out
  after an hour as `describe-tasks` does). Logs Insights, over the page and the days before it:

  ```
  filter @message like /task_stopped/ and @message like /service:<svc>/
    and @message not like /ServiceSchedulerInitiated/
  | fields time, task_definition, stop_code, containers.0.exit_code, containers.0.reason
  | sort time desc | limit 20
  ```

  `ServiceSchedulerInitiated` is a deploy or a replacement, not a crash. Exit code 137 with
  `OutOfMemoryError` is a task that ran out of memory: read `MemoryUtilization` (Maximum, 60 s) for
  the minute it stepped up, then the requests of that minute in `/labs-jj/observe/alb-requests`, by
  `received_bytes` and `sent_bytes` as well as time. The requests answered 502 on the dead `target`
  start with the one it was serving when it died. (2027-01-01: canopy-web, twice in six minutes; large uploads, each
  one fast, so a search for slow requests shows nothing.)

- **canopy-web slow** (`labs-jj-canopy-web-p95-slow`): name the route. Logs Insights on
  `/labs-jj/observe/alb-requests` (`labs-observe`, no SSO) over the page's 15 minutes:

  ```
  filter target_group = "labs-jj-canopy-web-tg"
  | stats count(*) as n, sum(target_s > 10) as over10, pct(target_s, 50) as p50 by method, route
  | sort over10 desc | limit 15
  ```

  The alarm already leaves out the three GETs that long-poll up to 20s on purpose
  (`capabilities/leases/{id}`, `…/exec/{id}`, `w/<ws>/agent-tasks/{id}`; `wait_s` 0-20). A route
  that sits near 20s with a fast p50 elsewhere is a NEW long-poll: add it to both
  `labs-tenant-monitoring.yml` filters, don't chase it. (2026-12-05: the raw p95 sat at 20s for
  15 minutes, the median at 0.1s, and all 36 slow requests were lease polls.)

---

## Anti-patterns — each one has cost real time

- **Starting at the database.** It is usually healthy. §2 first.
- **Trusting Average latency.** Dragged to ~0 by health checks and static assets; it stayed unremarkable through a total outage. Use **p95**.
- **Watching only target 5xx.** During the incident target 5xx was `1` while ELB-generated 5xx peaked at `84`. ELB 5xx means the ALB got no usable response — that is the saturation signal.
- **Lowering the timeouts.** See the facts table. They are load-bearing.
- **Quoting raw `data_update` counts as usage.** Background `workflow_run` churn dominates. Filter to `source=web` with a username, or use Umami `pageviews`/`visitors`.
- **Concluding from one CloudWatch page.** `filter-log-events` paginates; a truncated read looks like a quiet system. Check for `nextToken` before believing a low count.
- **Reporting a fix as verified because the metric recovered.** Confirm the mechanism changed, not just that load stopped.
