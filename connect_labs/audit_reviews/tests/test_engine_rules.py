"""Rules the parity cases do not reach: thresholds in shapes the registry has grown since the port."""

from connect_labs.audit_reviews import engine


def _data(metric, programme_value):
    return {
        "metrics": {"m": metric},
        "runs": [{"run_id": 1, "period_end": "2026-11-22", "programme": {"m": {"value": programme_value, "n": 50}}}],
    }


MID2 = {"unit": "%", "direction": "mid2", "bands": [[4, 12], [2, 16]], "min_den": 10}


def test_a_range_measure_reads_its_scale_from_the_numbers_inside_its_ranges():
    # Values arrive as fractions (0.08 = 8%) while the ranges are in points.
    assert engine.detect_scales(_data(MID2, 0.08)) == {"m": 100}


def test_a_range_measure_is_graded_by_its_ranges():
    D = _data(MID2, 0.08)
    pf = engine.detect_scales(D)
    assert engine.grade(D, pf, "m", 0.08, 50) == "green"  # 8% in [4, 12]
    assert engine.grade(D, pf, "m", 0.03, 50) == "yellow"  # 3% in [2, 16], not [4, 12]
    assert engine.grade(D, pf, "m", 0.20, 50) == "red"
    assert engine.grade(D, pf, "m", 0.08, 5) == "insufficient"


ENROL = {"unit": "%", "direction": "mid2", "bands": [[100, 120], [80, 150]], "min_den": 10}


def test_a_fraction_above_one_is_still_a_fraction_when_the_thresholds_pass_100():
    # % enrollment on target: 115% arrives as 1.15, and its bands run to 150.
    D = _data(ENROL, 1.15)
    pf = engine.detect_scales(D)
    assert pf == {"m": 100}
    assert engine.grade(D, pf, "m", 1.15, 50) == "green"
    assert engine.grade(D, pf, "m", 0.95, 50) == "yellow"
    assert engine.grade(D, pf, "m", 1.30, 50) == "yellow"
    assert engine.grade(D, pf, "m", 0.79, 50) == "red"
    assert engine.grade(D, pf, "m", 1.51, 50) == "red"


def test_low_thresholds_keep_the_old_rule():
    # Thresholds up to 50 points: a value above 1 is read in points, as before.
    D = _data({"unit": "%", "direction": "lower", "bands": [10, 20], "min_den": 10}, 15.0)
    assert engine.detect_scales(D) == {"m": 1}


def test_thresholds_it_cannot_read_give_no_colour_not_an_error():
    odd = {"unit": "%", "direction": "higher", "bands": [{"x": 1}, "y"], "min_den": 10}
    D = _data(odd, 0.5)
    pf = engine.detect_scales(D)
    assert engine.grade(D, pf, "m", 0.5, 50) == "unbanded"


def test_a_range_measure_and_count_measures_can_be_replayed():
    D = {
        "metrics": {
            "main": {"unit": "%", "direction": "higher", "bands": [50, 30], "min_den": 10},
            "deaths": MID2,
            "count": {"unit": "n", "direction": "none", "bands": None, "min_den": 1},
        },
        "knownMetrics": ["main"],
        "runs": [
            {
                "run_id": i,
                "period_end": f"2026-11-{8 + 7 * i:02d}",
                "programme": {
                    "main": {"band": "red", "value": 0.2, "n": 40},
                    "deaths": {"band": "yellow", "value": 0.03, "n": 40},
                    "count": {"band": "unbanded", "value": 40, "n": 40},
                },
                "llo": {},
                "opportunity": {},
                "worker": [],
            }
            for i in range(3)
        ],
    }
    cfg = engine.default_config(D)
    assert cfg["metrics"]["deaths"]["role"] == "detail"
    assert cfg["metrics"]["count"]["figureOnly"] and cfg["metrics"]["count"]["role"] == "off"
    world = engine.replay(D, cfg, {}, {"goLiveRunId": 2})
    assert world["pf"]["deaths"] == 100
    assert [p["cls"] for p in world["proposalsByRun"][2]] == ["open"]
    assert world["history"]["program"]["deaths"][-1]["state"] == "yellow"


def test_a_range_measure_with_malformed_ranges_has_no_colour():
    for bands in ([2, 12], [[12, 4], [2, 16]], [[4, 12], [2]], [[4, "12"], [2, 16]]):
        m = {**MID2, "bands": bands}
        D = _data(m, 0.08)
        assert engine.grade(D, {"m": 100}, "m", 0.08, 50) == "unbanded", bands


# Figures with no colour thresholds, shown as supporting detail


def _figures_data(workers):
    return {
        "metrics": {
            "main": {"unit": "%", "direction": "higher", "bands": [50, 30], "min_den": 10},
            "deaths_n": {"unit": "n", "direction": "none", "min_den": 1, "kind": "count"},
            "too_fast": {"unit": "%", "direction": "none", "min_den": 10},
        },
        "parents": {"deaths_n": "main"},
        "knownMetrics": ["main"],
        "runs": [
            {
                "run_id": 1,
                "period_end": "2026-11-22",
                "programme": {
                    "main": {"band": "red", "value": 0.2, "n": 40},
                    "deaths_n": {"band": "unbanded", "value": 3, "n": 40},
                    "too_fast": {"band": "unbanded", "value": 0.12, "n": 40},
                },
                "llo": {},
                "opportunity": {},
                "worker": workers,
            }
        ],
    }


def _w(opp, deaths, too_fast):
    return {
        "key": "u1|" + opp,
        "username": "u1",
        "opp": opp,
        "llo": "L",
        "cells": {
            "main": {"band": "red", "value": 0.2, "n": 20},
            "deaths_n": {"band": "unbanded", "value": deaths, "n": 20},
            "too_fast": {"band": "unbanded", "value": too_fast, "n": 20},
        },
    }


def test_a_figure_without_thresholds_can_be_supporting_detail_but_never_under_review():
    D = _figures_data([])
    cfg = engine.default_config(D)
    assert cfg["metrics"]["deaths_n"]["role"] == "detail"  # named under a metric in the set-up
    assert cfg["metrics"]["deaths_n"]["parent"] == "main"
    assert cfg["metrics"]["too_fast"]["role"] == "off"  # off until someone shows it
    assert not cfg["metrics"]["too_fast"]["autoAdded"]  # never arrives as New
    saved = {"metrics": {"too_fast": {"role": "main", "parent": "main"}}}
    assert engine.default_config(D, saved)["metrics"]["too_fast"]["role"] == "detail"


def test_a_figure_shows_its_value_and_opens_nothing():
    D = _figures_data([])
    cfg = engine.default_config(D, {"metrics": {"too_fast": {"role": "detail", "parent": "main"}}})
    world = engine.replay(D, cfg, {}, {"goLiveRunId": 1})
    assert world["pf"]["too_fast"] == 100  # a fraction, shown as a %
    h = world["history"]["program"]
    assert h["deaths_n"][-1]["value"] == 3 and h["deaths_n"][-1]["state"] == "na"
    assert [p["metrics"] for p in world["proposalsByRun"][0]] == [["main"]]


def test_a_worker_on_several_opportunities_gets_counts_added_up_and_other_figures_blank():
    D = _figures_data([_w("1", 2, 0.1), _w("2", 1, 0.3)])
    pf = engine.detect_scales(D)
    ents = engine.build_run_entities(D, pf, D["runs"][0], engine.default_flw_key)
    cells = ents["flw:u1"]["cells"]
    assert cells["deaths_n"] == {"band": "unbanded", "value": 3, "n": 40, "pooled": 2}
    assert cells["too_fast"]["value"] is None  # a rate cannot be added up without its numerator


def test_a_figure_whose_kind_is_not_given_is_not_assumed_to_be_a_count():
    # KC Pulse's measures say kind: count; a measure that does not say is not added up on a guess.
    D = _figures_data([_w("1", 2, 0.1), _w("2", 1, 0.3)])
    del D["metrics"]["deaths_n"]["kind"]
    pf = engine.detect_scales(D)
    cells = engine.build_run_entities(D, pf, D["runs"][0], engine.default_flw_key)["flw:u1"]["cells"]
    assert cells["deaths_n"]["value"] is None
