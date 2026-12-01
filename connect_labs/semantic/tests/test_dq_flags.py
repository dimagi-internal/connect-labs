"""Worker data-quality flags (semantic/dq_flags.py), one rule at a time on handmade visits.

Each test builds the smallest set of visit rows that sits on one side of one rule,
so a regression names the rule it broke. Rows carry the visit-level pipeline's field
names, as the snapshot builder hands them over.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from connect_labs.semantic import dq_flags

AS_OF = "2026-11-29"
DAY = "2026-11-20"
T0 = datetime(2026, 11, 20, 8, 0)


def visit(un="w1", opp=1, baby="b1", day=DAY, minute=0, mins_long=30, kind="kmc", **f):
    """One visit row. kind: kmc | additional | reg | exit."""
    start = T0 + timedelta(minutes=minute)
    row = {
        "username": un,
        "opportunity_id": opp,
        "visit_date": day,
        "baby_id": baby,
        "form_name": "Child Registration Form" if kind == "reg" else "Record Visit Details",
        "visit_type": {"kmc": "KMC Visit", "additional": "Additional Visit", "exit": "KMC Visit"}.get(kind),
        "visit_number": f.pop("visit_number", "2"),
        "child_alive": "yes",
        "kmc_status": "flw_program_concluded" if kind == "exit" else ("continue" if kind != "reg" else None),
        "time_start": start.isoformat() + "Z",
        "time_end": (start + timedelta(minutes=mins_long)).isoformat() + "Z",
    }
    row.update(f)
    return row


def flags_of(rows, **spec):
    out = dq_flags.compute(rows, as_of=AS_OF, llo_map={1: "A", 2: "A", 3: "B"}, spec=spec or None)
    return {p["username"]: p for p in out["byWorker"]}, out


def far(i):
    """A GPS point i km north: never within 50 m of another."""
    return f"{1 + i * 0.01} 32.0 1000 5"


# ── F1 weight rounding ───────────────────────────────────────────────────────


def test_f1_trips_at_30_percent_of_round_weights_and_needs_20():
    rows = [visit(baby=f"b{i}", minute=i * 60, weight_visit=2000 if i < 6 else 2013) for i in range(20)]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f1"]["state"] == "tripped"  # 6 of 20 = 30%
    p, _ = flags_of(rows[:19])
    assert p["w1"]["flags"]["f1"]["state"] == "not_assessed"


def test_f1_counts_registration_weight_and_never_additional_visit_weight():
    rows = [visit(baby=f"b{i}", minute=i * 60, weight_visit=2013) for i in range(14)]
    rows += [visit(kind="reg", baby=f"r{i}", minute=900 + i, weight_reg=1500.0) for i in range(6)]
    rows += [visit(kind="additional", baby="x", minute=2000 + i, weight_visit=2000) for i in range(10)]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f1"]["n"] == 20
    assert p["w1"]["flags"]["f1"]["state"] == "tripped"


# ── F2 same weight, same day ─────────────────────────────────────────────────


def test_f2_pairs_only_different_children_on_the_same_day():
    # 7 babies the same day, all 2000 g: 21 pairs, all identical.
    rows = [visit(baby=f"b{i}", minute=i * 60, weight_visit=2000) for i in range(7)]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f2"]["n"] == 21
    assert p["w1"]["flags"]["f2"]["state"] == "tripped"
    # The same baby seven times makes no pair.
    p, _ = flags_of([visit(baby="b1", minute=i * 60, weight_visit=2000) for i in range(7)])
    assert p["w1"]["flags"]["f2"]["n"] == 0


# ── F3 vital-sign rounding ───────────────────────────────────────────────────


def test_f3_counts_ending_in_0_or_5_and_whole_temperatures():
    rows = [
        visit(baby=f"b{i}", minute=i * 60, breath_count="40", heart_rate="141", temperature="36.6") for i in range(10)
    ]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f3"]["state"] == "tripped"  # 10 of 20 counts end in 0
    rows = [
        visit(baby=f"b{i}", minute=i * 60, breath_count="41", heart_rate="141", temperature="37.0") for i in range(10)
    ]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f3"]["state"] == "tripped"  # 10 of 10 temperatures whole
    rows = [
        visit(baby=f"b{i}", minute=i * 60, breath_count="41", heart_rate="141", temperature="36.6") for i in range(10)
    ]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f3"]["state"] == "passed"


# ── F4 vital signs don't vary ────────────────────────────────────────────────


def test_f4_needs_two_of_three_vitals_stuck_and_15_kmc_visits():
    def rows(n, br, hr):
        return [
            visit(baby=f"b{i}", minute=i * 60, breath_count=br(i), heart_rate=hr(i), temperature=str(36 + i / 10))
            for i in range(n)
        ]

    p, _ = flags_of(rows(15, lambda i: "45", lambda i: "130"))
    assert p["w1"]["flags"]["f4"]["state"] == "tripped"
    p, _ = flags_of(rows(15, lambda i: "45", lambda i: str(110 + i)))
    assert p["w1"]["flags"]["f4"]["state"] == "passed"  # only one of three stuck
    p, _ = flags_of(rows(14, lambda i: "45", lambda i: "130"))
    assert p["w1"]["flags"]["f4"]["state"] == "not_assessed"


# ── F5 recall answers don't vary ─────────────────────────────────────────────


def test_f5_trips_on_feeds_or_on_kmc_hours_summed_with_secondary():
    rows = [visit(baby=f"b{i}", minute=i * 60, feeds_24h="12" if i < 11 else str(i)) for i in range(15)]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f5"]["state"] == "tripped"  # 11 of 15 = 73%
    rows = [
        visit(baby=f"b{i}", minute=i * 60, feeds_24h=str(i), kmc_hours="10", kmc_hours_secondary="14")
        for i in range(15)
    ]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f5"]["state"] == "tripped"  # 24 hours every time


# ── F6 form too fast ─────────────────────────────────────────────────────────


def test_f6_counts_only_continuing_visits_under_three_minutes():
    rows = [visit(baby=f"b{i}", minute=i * 60, mins_long=2 if i < 2 else 20) for i in range(10)]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f6"]["state"] == "tripped"  # 2 of 10 = 20%
    rows += [visit(kind="exit", baby="e", minute=2000 + i, mins_long=1) for i in range(30)]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f6"]["n"] == 10  # exit visits never counted


# ── F7 visits too close together ─────────────────────────────────────────────


def test_f7_time_rule_needs_a_different_child():
    close = [visit(baby=f"b{i}", minute=i * 10, location=far(i)) for i in range(10)]
    p, _ = flags_of(close)
    assert p["w1"]["flags"]["f7"]["state"] == "tripped"
    same_baby = [visit(baby="b1", minute=i * 10, location=far(i)) for i in range(10)]
    p, _ = flags_of(same_baby)
    assert p["w1"]["flags"]["f7"]["state"] == "passed"


def test_f7_place_rule_any_other_child_within_50_m_that_day():
    rows = [visit(baby=f"b{i}", minute=i * 120, location="1.0 32.0 1000 5") for i in range(10)]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f7"]["state"] == "tripped"
    rows = [visit(baby=f"b{i}", minute=i * 120, location=far(i)) for i in range(10)]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f7"]["state"] == "passed"


def test_f7_leaves_out_registrations_unless_told_and_can_start_at_visit_two():
    rows = [visit(baby=f"b{i}", minute=i * 120, location=far(i)) for i in range(10)]
    rows += [visit(kind="reg", baby=f"r{i}", minute=i * 120 + 5, location=far(i)) for i in range(10)]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f7"]["n"] == 10
    assert p["w1"]["flags"]["f7"]["state"] == "passed"
    p, _ = flags_of(rows, flags={"f7": {"include_registrations": True}})
    assert p["w1"]["flags"]["f7"]["n"] == 20
    assert p["w1"]["flags"]["f7"]["state"] == "tripped"
    first = [visit(baby=f"b{i}", minute=i * 120, location=far(i), visit_number="1") for i in range(10)]
    p, _ = flags_of(rows[:10] + first, flags={"f7": {"from_visit_number": 2}})
    assert p["w1"]["flags"]["f7"]["n"] == 10


# ── F8 danger signs never recorded ───────────────────────────────────────────


def test_f8_trips_with_no_danger_sign_over_50_kmc_visits():
    rows = [visit(baby=f"b{i}", minute=i * 30, danger_sign_positive="no") for i in range(50)]
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f8"]["state"] == "tripped"
    rows[0]["danger_sign_positive"] = "yes"
    p, _ = flags_of(rows)
    assert p["w1"]["flags"]["f8"]["state"] == "passed"
    p, _ = flags_of(rows[:49])
    assert p["w1"]["flags"]["f8"]["state"] == "not_assessed"


# ── People, bands and roll-ups ───────────────────────────────────────────────


def _red_person(un, opp, base=0):
    """Trips F1, F3 and F4 with five flags assessed (F1, F2, F3, F4, F5)."""
    return [
        visit(
            un=un,
            opp=opp,
            baby=f"{un}{i}",
            minute=base + i * 60,
            weight_visit=2000 + i * 100,
            breath_count="40",
            heart_rate="130",
            temperature="36.6",
            feeds_24h=str(10 + i),
            location=far(i),
        )
        for i in range(20)
    ]


def test_a_person_is_pooled_across_opportunities_counted_at_each_and_once_per_llo():
    rows = [dict(r, opportunity_id=1 if i % 2 else 2) for i, r in enumerate(_red_person("w1", 1))]
    p, out = flags_of(rows)
    assert p["w1"]["opps"] == [1, 2]
    assert p["w1"]["band"] == "red" and p["w1"]["tripped"] >= 3 and p["w1"]["assessed"] >= 5
    by_opp = {o["opp"]: o for o in out["byOpp"]}
    assert by_opp[1]["red"] == by_opp[2]["red"] == 1
    assert {x["llo"]: x["workers"] for x in out["byLLO"]} == {"A": 1}
    assert out["programme"]["workers"] == 1 and out["programme"]["pctRed"] == 1.0


def test_too_few_flags_assessed_is_not_scored_and_left_out_of_the_share():
    rows = _red_person("w1", 1) + [visit(un="w2", opp=3, baby="z", weight_visit=2000)]
    p, out = flags_of(rows)
    assert p["w2"]["band"] == "insufficient"
    prog = out["programme"]
    assert (prog["workers"], prog["scored"], prog["notScored"], prog["red"]) == (2, 1, 1, 1)
    assert prog["pctRed"] == 1.0


def test_only_the_window_counts():
    rows = _red_person("w1", 1)
    old = [dict(r, visit_date="2026-10-01") for r in rows]
    p, out = flags_of(old)
    assert out["byWorker"] == [] and out["programme"]["pctRed"] is None
    assert out["window"] == {"start": "2026-11-02", "end": "2026-11-29", "days": 28}


def test_thresholds_are_config():
    rows = [visit(baby=f"b{i}", minute=i * 60, weight_visit=2000 if i < 6 else 2013) for i in range(20)]
    p, _ = flags_of(rows, flags={"f1": {"share": 0.5}})
    assert p["w1"]["flags"]["f1"]["state"] == "passed"
    assert dq_flags.resolve_config({"flags": {"f1": {"share": 0.5}}})["flags"]["f1"]["min"] == 20


def test_the_builder_spec_keys_can_be_written_to_a_definition():
    """workflow_update_definition refuses snapshot_inputs keys the builder does not
    declare; without these two the flags could be built but never switched on."""
    from connect_labs.workflow.snapshot_builders import BUILDER_SPEC_KEYS

    assert {"dq_flags", "worker_indicators"} <= BUILDER_SPEC_KEYS["semantic_snapshot"]
