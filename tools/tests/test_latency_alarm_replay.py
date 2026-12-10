"""The replay is only worth anything if it pages where CloudWatch pages.

The tool was calibrated on 30 days of real traffic: its replay of the old
`p95:3of5@300` rule reproduced all 10 real pages of labs-jj-alb-latency-high. These
tests pin the two mechanisms that calibration depended on and that the alarm change
rests on: buckets SLIDE with each one-minute evaluation (so a Period-300 rule flaps on
one spell), and a Period-60 count rule does not.
"""

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "latency_alarm_replay.py"
_spec = importlib.util.spec_from_file_location("latency_alarm_replay", _SRC)
lar = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = lar  # @dataclass looks its module up here while the class is built
_spec.loader.exec_module(lar)

T0 = datetime(2026, 12, 2, 21, 0, tzinfo=timezone.utc)


def _traffic(minutes, slow_minutes, per_minute=12, slow_per_minute=2, slow_s=20.0):
    """`per_minute` fast requests every minute; `slow_per_minute` extra slow ones in each
    minute offset listed in `slow_minutes`."""
    out = []
    for m in range(minutes):
        base = T0 + timedelta(minutes=m)
        for i in range(per_minute):
            out.append((base + timedelta(seconds=i * 4), 0.2))
        if m in slow_minutes:
            for i in range(slow_per_minute):
                out.append((base + timedelta(seconds=30 + i), slow_s))
    out.sort()
    return out


def _run(rule_text, requests, minutes):
    return lar.replay(lar.parse_rule(rule_text), requests, T0, T0 + timedelta(minutes=minutes))


def test_percentile_is_nearest_rank():
    values = sorted(float(v) for v in range(1, 21))  # 1..20
    assert lar.percentile(values, 95) == 19.0
    assert lar.percentile([5.0], 95) == 5.0
    assert lar.percentile([], 95) == 0.0


def test_parse_rule_defaults_and_refusals():
    p = lar.parse_rule("p95:3of5@300")
    assert (p.kind, p.m, p.n, p.period, p.threshold, p.param) == ("p95", 3, 5, 300, 10.0, 40.0)
    s = lar.parse_rule("slow:5of20@60:2")
    assert (s.kind, s.m, s.n, s.period, s.threshold, s.param) == ("slow", 5, 20, 60, 2.0, 10.0)
    for bad in ("p95:6of5@300", "slow:1of2@90", "max:1of1@60"):
        try:
            lar.parse_rule(bad)
        except SystemExit:
            continue
        raise AssertionError(f"{bad} should be refused")


def test_p95_gate_ignores_a_sparse_bucket():
    """#2768: under 40 requests a bucket is not judged, however slow its one request is."""
    rule = lar.parse_rule("p95:1of1@300")
    times = [T0 + timedelta(seconds=s) for s in range(0, 300, 10)]  # 30 requests
    values = [60.0] * len(times)
    assert not rule.bucket_breaches(times, values, T0, T0 + timedelta(minutes=5))


def test_slow_count_counts_only_requests_over_the_bar():
    rule = lar.parse_rule("slow:1of1@60:2:10")
    times = [T0, T0 + timedelta(seconds=1), T0 + timedelta(seconds=2)]
    assert not rule.bucket_breaches(times, [11.0, 9.0, 0.1], T0, T0 + timedelta(minutes=1))
    assert rule.bucket_breaches(times, [11.0, 12.0, 0.1], T0, T0 + timedelta(minutes=1))


def test_one_spell_pages_once_on_the_minute_count_rule():
    """A 15-minute spell of 2 slow requests a minute, after 30 quiet minutes."""
    requests = _traffic(90, slow_minutes=set(range(30, 45)))
    rule = _run("slow:5of20@60:2:10", requests, 90)
    assert len(rule.fires) == 1
    assert rule.fires[0] == T0 + timedelta(minutes=35)  # the 5th breaching minute closes


def test_a_patchy_spell_flaps_the_p95_rule_but_not_the_count_rule():
    """The mechanism behind 11-19 and 12-02: slow minutes in pairs through an 8-minute
    spell. Sliding 5-minute buckets score 3 breaching periods on one evaluation and 2 on
    the next, so 3-of-5 pages three times five minutes apart (12-02 paged 22:17, 22:22,
    22:27); the count rule pages once, earlier."""
    slow = {30, 31, 33, 34, 36, 37}
    requests = _traffic(110, slow_minutes=slow, per_minute=10, slow_per_minute=3, slow_s=30.0)
    old = _run("p95:3of5@300:10:40", requests, 110)
    new = _run("slow:5of20@60:2:10", requests, 110)
    assert len(lar.episodes(old.fires)) == 1
    gaps = [b - a for a, b in zip(old.fires, old.fires[1:])]
    assert len(old.fires) == 3 and set(gaps) == {timedelta(minutes=5)}, old.fires
    assert len(new.fires) == 1 and new.fires[0] < old.fires[0], new.fires


def test_episodes_group_pages_under_an_hour_apart():
    fires = [T0, T0 + timedelta(minutes=5), T0 + timedelta(minutes=10), T0 + timedelta(hours=3)]
    assert [len(e) for e in lar.episodes(fires)] == [3, 1]


def test_without_routes_drops_excluded_prefixes_and_keeps_the_rest():
    t = datetime(2026, 12, 10, 9, 34, tzinfo=timezone.utc)
    routed = [
        (t, 15.1, "/mcp/"),
        (t, 15.2, "/mcp/"),
        (t, 12.6, "/labs/workflow/"),
        (t, 0.3, ""),
    ]
    assert lar.without_routes(routed, ["/mcp/"]) == [(t, 12.6), (t, 0.3)]
    assert lar.without_routes(routed, []) == [(t, v) for t, v, _ in routed]


def test_mcp_keepalive_requests_alone_page_and_excluding_them_does_not():
    # 2026-12-10: 2+ agent data_query calls at the ~15.1s keepalive in 5 minutes, one
    # slow web request beside them. The live rule pages on the MCP calls alone.
    start = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
    routed = []
    for minute in (18, 19, 34, 36, 37):
        at = start + timedelta(minutes=minute, seconds=5)
        routed += [(at, 15.1, "/mcp/"), (at + timedelta(seconds=20), 15.2, "/mcp/")]
    routed.append((start + timedelta(minutes=34, seconds=50), 12.6, "/labs/workflow/"))
    end = start + timedelta(minutes=50)
    every = lar.replay(lar.parse_rule(lar.LIVE_RULE), [(t, v) for t, v, _ in routed], start, end)
    kept = lar.replay(lar.parse_rule(lar.LIVE_RULE), lar.without_routes(routed, ["/mcp/"]), start, end)
    assert len(every.fires) == 1
    assert kept.fires == []
