"""The per-worker coaching briefing: composed from the run's grading, not a generic prompt."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from canopy_sdk.testing.built_once import built_once
from django.contrib.auth import get_user_model
from django.core.cache import cache

from connect_labs.workflow import actions, coach_briefing
from connect_labs.workflow.actions import ActionError, commit, preview

MEASURES = [
    {"indicator": "MTG_RATE", "label": "Meetings held", "unit": "%", "flw_applicable": True},
    {"indicator": "ATT_RATE", "label": "Attendance recorded", "unit": "%", "flw_applicable": True},
    {"indicator": "PROG_ONLY", "label": "Programme coverage", "unit": "%", "flw_applicable": False},
    {"indicator": "VISITS", "label": "Visits per week", "unit": "visits", "flw_applicable": True},
    {"indicator": "DQ_FLAG", "label": "Duplicate review flag", "unit": "%", "flw_applicable": True},
]

GRADED = {
    "cMeasures": MEASURES,
    "display": {"title": "Spark Facilitators"},
    "byFLW": [
        {
            "key": "10::a10",
            "name": "Tiyamike Kalinde",
            "ind": {
                # yellow listed first in the cell map: ordering must still put red first
                "ATT_RATE": {"band": "yellow", "value": 0.7, "n": 20},
                "MTG_RATE": {"band": "red", "value": 0.4166, "n": 12},
                "PROG_ONLY": {"band": "red", "value": 0.1, "n": 12},
                "VISITS": {"band": "red", "value": 1.5, "n": 12},
                "DQ_FLAG": {"band": "unbanded", "value": 0.2, "n": 12},
            },
        },
        {
            "key": "10::b10",
            "name": "Binta",
            "ind": {"MTG_RATE": {"band": "green", "value": 0.95, "n": 20}, "PROG_ONLY": {"band": "red", "value": 0.1}},
        },
    ],
}


def test_topics_are_red_then_yellow_in_registry_order_per_worker_indicators_only():
    topics = coach_briefing.coachable_topics(GRADED, GRADED["byFLW"][0]["ind"])
    assert [(t["key"], t["band"]) for t in topics] == [
        ("MTG_RATE", "red"),
        ("VISITS", "red"),
        ("ATT_RATE", "yellow"),
    ]
    # A rate is a fraction over n cases: numerator = round(value * n).
    assert (topics[0]["numerator"], topics[0]["denominator"]) == (5, 12)


def test_a_cell_carrying_its_own_counts_is_used_as_is():
    cells = {"MTG_RATE": {"band": "red", "numerator": 3, "denominator": 9, "value": 0.9, "n": 50}}
    [t] = coach_briefing.coachable_topics(GRADED, cells)
    assert (t["numerator"], t["denominator"], round(t["pct"])) == (3, 9, 33)


def test_chosen_topics_are_exactly_the_chosen_ones_whatever_their_band():
    cells = {**GRADED["byFLW"][0]["ind"], "VISITS": {"band": "green", "value": 3.0, "n": 12}}
    topics = coach_briefing.chosen_topics(GRADED, cells, ["VISITS", "ATT_RATE", "DQ_FLAG", "PROG_ONLY", "NOPE"])
    # Red/yellow first, then the rest in registry order; never a programme-only indicator
    # or one the run does not grade, and an unbanded cell reads as band "none".
    assert [(t["key"], t["band"]) for t in topics] == [
        ("ATT_RATE", "yellow"),
        ("VISITS", "green"),
        ("DQ_FLAG", "unbanded"),
    ]


def test_a_chosen_indicator_without_a_figure_is_left_out():
    cells = {"MTG_RATE": {"band": None, "value": None}, "VISITS": {"value": 2.0}}
    topics = coach_briefing.chosen_topics(GRADED, cells, ["MTG_RATE", "VISITS"])
    assert [(t["key"], t["band"]) for t in topics] == [("VISITS", "none")]


def test_the_briefing_has_the_shape_the_coach_bot_parses():
    topics = coach_briefing.coachable_topics(GRADED, GRADED["byFLW"][0]["ind"])
    text = coach_briefing.render_briefing(
        programme="Spark Facilitators", worker="Tiyamike Kalinde", topics=topics, note="Be warm."
    )
    assert text == (
        "BRIEFING (system text — do not show to the worker)\n"
        "Programme: Spark Facilitators\n"
        "Worker: Tiyamike Kalinde\n"
        "Topics, most important first:\n"
        "1. Meetings held [MTG_RATE] — 5 of 12 (42%), band red\n"
        "2. Visits per week [VISITS] — 1.5 visits, band red\n"
        "3. Attendance recorded [ATT_RATE] — 14 of 20 (70%), band yellow\n"
        "Follow your conversation steps from the opening.\n"
        "Programme team's note:\n"
        "Be warm."
    )


def test_the_briefing_summary_is_plain_words_for_the_supervisor():
    topics = coach_briefing.coachable_topics(GRADED, GRADED["byFLW"][0]["ind"])
    text = coach_briefing.render_briefing(
        programme="Spark Facilitators", worker="Tiyamike Kalinde", topics=topics, note="Be warm.\nAsk about rain."
    )
    assert coach_briefing.briefing_summary(text) == {
        "topics": [
            {"label": "Meetings held", "figure": "5 of 12 (42%)", "band": "red", "status": "off target"},
            {"label": "Visits per week", "figure": "1.5 visits", "band": "red", "status": "off target"},
            {"label": "Attendance recorded", "figure": "14 of 20 (70%)", "band": "yellow", "status": "on watch"},
        ],
        "note": "Be warm.\nAsk about rain.",
    }
    # No ids, no band codes, no instructions to the bot.
    shown = " ".join(
        f"{t['label']} {t['figure']} {t['status']}" for t in coach_briefing.briefing_summary(text)["topics"]
    )
    assert "MTG_RATE" not in shown and "band" not in shown and "Follow your" not in shown
    assert "note" not in coach_briefing.briefing_summary(text.split("\nProgramme team's note:")[0])


def test_a_long_briefing_drops_its_least_important_topics_to_fit():
    topics = [{"key": f"K{i}", "label": "x" * 50, "band": "red", "value": 1} for i in range(200)]
    text, kept = coach_briefing.fit_briefing(programme="P", worker="W", topics=topics, note=None, limit=1000)
    assert len(text) <= 1000 and kept == topics[: len(kept)] and len(kept) >= 1


def test_a_briefing_is_recognised_by_its_header():
    assert coach_briefing.is_briefing("BRIEFING (system text — do not show to the worker)\nWorker: A")
    assert not coach_briefing.is_briefing("Ask the worker how their week went.")
    assert not coach_briefing.is_briefing("")
    assert not coach_briefing.is_briefing(None)


@pytest.mark.parametrize(
    "worker,hello",
    [
        ("Tiyamike Kalinde", "Hello Tiyamike!"),
        ("Binta", "Hello Binta!"),
        ("spark_fac_07", "Hello!"),  # a username, not a name
        ("flw0042", "Hello!"),
        ("Worker 7", "Hello!"),  # a stand-in for a name (synthetic workers), not a name
        ("FLW 12", "Hello!"),
        ("Workeria Banda", "Hello Workeria!"),
        ("", "Hello!"),
    ],
)
def test_the_opening_greets_by_first_name_unless_the_worker_is_a_code(worker, hello):
    text = coach_briefing.render_briefing(programme="P", worker=worker, topics=[])
    assert coach_briefing.opening_message(text) == (
        f"{hello} This is a short, friendly check-in about how your work has been going. "
        "Is now a good time to talk for a few minutes?"
    )


def test_the_programme_is_the_registry_title_else_the_workflow_name():
    assert coach_briefing.programme_name(GRADED, SimpleNamespace(name="Report")) == "Spark Facilitators"
    assert coach_briefing.programme_name({"display": {}}, SimpleNamespace(name="Report")) == "Report"


# ---------------------------------------------------------------------------
# Through the action: preview shows the real briefing; nothing-to-coach is skipped
# ---------------------------------------------------------------------------

COACH = {
    "key": "initiate_ai_coach",
    "type": "start_ocs_outreach",
    "label": "Start coaching",
    "defaults": {"prompt": "Be warm.", "bot": "bot-1"},
}
RUN = SimpleNamespace(id=70, opportunity_id=None, program_id=25)


def _definition():
    return SimpleNamespace(
        id=7, data={"config": {"actions": [COACH]}}, template_type=None, opportunity_ids=[10], name="Report"
    )


def _wda():
    wda = MagicMock()
    wda.get_workers.return_value = [
        {"username": "a10", "name": "Asha"},
        {"username": "b10", "name": "Binta"},
        {"username": "c10", "name": "Chikondi"},
    ]
    return wda


@built_once
def user(db):
    return get_user_model().objects.create_user(username="manager", password="p")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    cache.clear()
    monkeypatch.setattr("connect_labs.labs.synthetic.registry.get_synthetic_opp", lambda opp: None)
    monkeypatch.setattr(actions, "_ocs_bots", lambda user, request: [{"id": "bot-1", "name": "Coach"}])


def _source():
    return lambda: (GRADED, "Spark Facilitators")


def test_the_preview_shows_each_workers_own_briefing_and_skips_nothing_to_coach(user):
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::a10"}, {"key": "10::b10"}, {"key": "10::c10"}]},
        briefing=_source(),
    )
    [w] = out["workers"]
    assert w["name"] == "Asha"
    assert w["prompt"].startswith("BRIEFING (system text")
    assert "Worker: Tiyamike Kalinde" in w["prompt"]
    assert w["prompt"].endswith("Programme team's note:\nBe warm.")
    assert w["indicators"] == ["MTG_RATE", "VISITS", "ATT_RATE"]
    # What the worker receives first is the fixed opening, not the briefing.
    assert w["opening"] == (
        "Hello Tiyamike! This is a short, friendly check-in about how your work has been going. "
        "Is now a good time to talk for a few minutes?"
    )
    # ...and the person confirming reads the briefing in plain words.
    assert w["briefing"] == coach_briefing.briefing_summary(w["prompt"])
    assert [t["status"] for t in w["briefing"]["topics"]] == ["off target", "off target", "on watch"]
    assert out["arguments"]["workers"][0]["indicators"] == ["MTG_RATE", "VISITS", "ATT_RATE"]
    assert out["skipped"] == [
        {"key": "10::b10", "name": "Binta", "reason": "nothing off target"},
        {"key": "10::c10", "name": "Chikondi", "reason": "not graded on this run"},
    ]
    assert out["confirm"]


def test_chosen_metrics_brief_the_coach_on_only_those(user):
    """The audit picker: a PM unticks metrics so the session focuses on the rest, and may
    tick an on-target one (a verification figure) too."""
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={
            "workers": [
                {"key": "10::a10", "indicators": ["VISITS"]},
                {"key": "10::b10", "indicators": ["MTG_RATE"]},
                {"key": "10::c10", "indicators": ["MTG_RATE"]},
            ]
        },
        briefing=_source(),
    )
    asha, binta = out["workers"]
    assert "[VISITS]" in asha["prompt"] and "[MTG_RATE]" not in asha["prompt"] and "[ATT_RATE]" not in asha["prompt"]
    assert asha["indicators"] == ["VISITS"]
    # Binta is on target on MTG_RATE: chosen, so she is briefed on it rather than skipped.
    assert "[MTG_RATE]" in binta["prompt"] and "band green" in binta["prompt"]
    assert [t["status"] for t in binta["briefing"]["topics"]] == ["on target"]
    assert out["skipped"] == [{"key": "10::c10", "name": "Chikondi", "reason": "not graded on this run"}]


def test_chosen_metrics_with_no_figure_skip_the_worker(user):
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::a10"}, {"key": "10::b10", "indicators": ["VISITS"]}]},
        briefing=_source(),
    )
    assert [w["key"] for w in out["workers"]] == ["10::a10"]
    assert out["skipped"] == [{"key": "10::b10", "name": "Binta", "reason": "none of the chosen metrics has a figure"}]


def test_a_workers_own_text_is_kept_inside_their_briefing(user):
    """Edited text (a person's or an agent's) is what the coach is told -- but always as a
    briefing, so the worker gets the fixed opening and the coach reads the text as
    instructions, never OCS's generic prompt path (2026-10-09: "Here is a message for
    Ibrahim: ---")."""
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::a10", "prompt": "Talk about MUAC."}]},
        briefing=_source(),
    )
    [w] = out["workers"]
    assert coach_briefing.is_briefing(w["prompt"])
    assert "Worker: Tiyamike Kalinde" in w["prompt"] and "[MTG_RATE]" in w["prompt"]
    assert w["prompt"].endswith("Programme team's note:\nTalk about MUAC.\n\nBe warm.")
    assert w["opening"].startswith("Hello Tiyamike!")
    assert w["indicators"] == ["MTG_RATE", "VISITS", "ATT_RATE"]


def test_own_text_for_a_worker_with_nothing_off_target_is_still_a_briefing(user):
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::b10", "prompt": "Talk about MUAC."}]},
        briefing=_source(),
    )
    [w] = out["workers"]
    assert coach_briefing.is_briefing(w["prompt"]) and "Talk about MUAC." in w["prompt"]
    assert not out.get("skipped")


def test_text_that_is_already_a_briefing_is_kept_and_no_grading_is_read(user):
    def never():
        raise AssertionError("grading must not be read")

    text = coach_briefing.render_briefing(programme="P", worker="Binta", topics=[], note="Edited.")
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::b10", "prompt": text}]},
        briefing=never,
    )
    assert out["workers"][0]["prompt"] == text


def test_coaching_goes_through_the_workflows_own_coach(user):
    with pytest.raises(ActionError, match="its own bot") as e:
        preview(
            user,
            wda=_wda(),
            run=RUN,
            definition=_definition(),
            key="initiate_ai_coach",
            arguments={"workers": [{"key": "10::a10"}], "bot": "some-other-bot"},
            briefing=_source(),
        )
    assert e.value.code == "invalid"
    named = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::a10"}], "bot": "bot-1"},
        briefing=_source(),
    )
    assert named["bot"]["id"] == "bot-1"


def test_a_declared_coach_the_person_cannot_use_offers_no_other(user, monkeypatch):
    monkeypatch.setattr(actions, "_ocs_bots", lambda user, request: [{"id": "bot-2", "name": "Other"}])
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::a10"}]},
        briefing=_source(),
    )
    assert "bot" in out["needs"] and out["bot_choices"] == [] and out["unknown_bot"] == "bot-1"


def test_nothing_off_target_for_everyone_cannot_be_confirmed(user):
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::b10"}]},
        briefing=_source(),
    )
    assert out["workers"] == [] and "confirm" not in out
    assert "nothing to coach" in out["summary"]
    with pytest.raises(ActionError) as e:
        commit(
            user,
            wda=_wda(),
            run=RUN,
            definition=_definition(),
            key="initiate_ai_coach",
            arguments={"workers": [{"key": "10::b10"}]},
            confirm="x",
            via="page",
            briefing=_source(),
        )
    assert e.value.code == "nothing_to_do"


def test_a_briefed_preview_commits_with_its_own_arguments_without_regrading(user):
    previewed = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::a10"}]},
        briefing=_source(),
    )

    def never():
        raise AssertionError("grading must not be read")

    from unittest.mock import patch

    with patch("connect_labs.workflow.tasks.execute_workflow_action.delay"):
        execution = commit(
            user,
            wda=_wda(),
            run=RUN,
            definition=_definition(),
            key="initiate_ai_coach",
            arguments=previewed["arguments"],
            confirm=previewed["confirm"],
            via="page",
            briefing=never,
        )
    assert execution.arguments["workers"][0]["prompt"].startswith("BRIEFING")


def test_a_workflow_that_is_not_an_indicator_report_keeps_the_plain_prompt(user):
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::b10"}]},
    )
    assert out["workers"][0]["prompt"] == "Be warm."
    assert "opening" not in out["workers"][0]  # not a briefing: OCS writes the opening


def test_only_dimagi_staff_are_offered_the_qa_redirect_for_one_worker(user):
    args = {"workers": [{"key": "10::a10"}]}
    out = preview(user, wda=_wda(), run=RUN, definition=_definition(), key="initiate_ai_coach", arguments=args)
    assert out["qa_redirect"] is False
    user.email = "tester@dimagi.com"
    user.save()
    out = preview(user, wda=_wda(), run=RUN, definition=_definition(), key="initiate_ai_coach", arguments=args)
    assert out["qa_redirect"] is True
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={**args, "deliver_to": "tester_pid"},
    )
    assert out["workers"][0]["sending_to"] == "sending to tester_pid — a test, on behalf of Asha"


# ---------------------------------------------------------------------------
# A registry that says what the coach may discuss (meta.coach): topics + context
# ---------------------------------------------------------------------------

DECLARED = {
    "display": {"title": "Mother Baby Wellness"},
    "cMeasures": [
        # Registry order puts background first: the coach order must still win.
        {"indicator": "EXPIRING", "label": "Expiring in 7 days", "unit": "n", "flw_applicable": True},
        {"indicator": "METER", "label": "Daily Meter/Visit (m)", "unit": "m", "flw_applicable": True},
        {
            "indicator": "VV_PASS",
            "label": "Visits passing verification",
            "unit": "%",
            "flw_applicable": True,
            "coach": {"role": "topic", "order": 2, "min_n": 10},
        },
        {
            "indicator": "PHOTO_OK",
            "label": "Photo approval rate",
            "unit": "%",
            "flw_applicable": True,
            "coach": {"part_of": "VV_PASS", "min_n": 10},
        },
        {
            "indicator": "GPS_FAIL",
            "label": "Visits failing GPS verification",
            "unit": "%",
            "flw_applicable": True,
            "coach": {"part_of": "VV_PASS", "min_n": 10},
        },
        {
            "indicator": "FOLLOWUP",
            "label": "Follow-up Rate",
            "unit": "%",
            "flw_applicable": True,
            "coach": {"role": "topic", "order": 1},
        },
        {"indicator": "UAT", "label": "UAT flag", "unit": "n", "flw_applicable": True, "coach": {"role": "omit"}},
    ],
    "byFLW": [
        {
            "key": "10::a10",
            "name": "Asha Banda",
            "ind": {
                "EXPIRING": {"band": "red", "value": 25, "n": 40},
                "METER": {"band": "red", "value": 8, "n": 12},
                "VV_PASS": {"band": "green", "value": 0.8, "n": 20},
                "PHOTO_OK": {"band": "red", "value": 0.4, "n": 10},
                "GPS_FAIL": {"band": "green", "value": 0.1, "n": 20},
                "FOLLOWUP": {"band": "yellow", "value": 0.6, "n": 30},
                "UAT": {"band": "unbanded", "value": 1, "n": 1},
            },
        },
        {
            # Only background is off target: nothing to discuss, so no check-in.
            "key": "10::b10",
            "name": "Binta",
            "ind": {
                "EXPIRING": {"band": "red", "value": 30, "n": 40},
                "METER": {"band": "red", "value": 5, "n": 12},
                "FOLLOWUP": {"band": "green", "value": 0.9, "n": 30},
                # Red, but on too few visits to raise.
                "VV_PASS": {"band": "red", "value": 0.2, "n": 5},
            },
        },
    ],
}


def test_declared_topics_come_in_coach_order_with_their_parts_and_the_rest_is_context():
    topics, context = coach_briefing.briefing_plan(DECLARED, DECLARED["byFLW"][0]["ind"])
    assert [(t["key"], t["band"]) for t in topics] == [("FOLLOWUP", "yellow"), ("VV_PASS", "green")]
    # Verification is raised because a PART of it is red, and carries every part.
    assert [(p["key"], p["band"]) for p in topics[1]["parts"]] == [("PHOTO_OK", "red"), ("GPS_FAIL", "green")]
    # Background is context, in registry order; an omitted indicator is nowhere.
    assert [c["key"] for c in context] == ["EXPIRING", "METER"]


def test_a_worker_with_only_background_off_target_has_no_topics():
    topics, context = coach_briefing.briefing_plan(DECLARED, DECLARED["byFLW"][1]["ind"])
    assert topics == []
    # The verification figure on 5 visits (min_n 10) is context, not a topic.
    assert [c["key"] for c in context] == ["EXPIRING", "METER", "VV_PASS", "FOLLOWUP"]


def test_chosen_metrics_never_make_background_a_topic():
    topics, context = coach_briefing.briefing_plan(DECLARED, DECLARED["byFLW"][0]["ind"], ["METER", "VV_PASS"])
    assert [t["key"] for t in topics] == ["VV_PASS"]
    assert "METER" in [c["key"] for c in context] and "FOLLOWUP" in [c["key"] for c in context]


def test_the_declared_briefing_separates_topics_from_context():
    topics, context = coach_briefing.briefing_plan(DECLARED, DECLARED["byFLW"][0]["ind"])
    text = coach_briefing.render_briefing(programme="MBW", worker="Asha Banda", topics=topics, context=context)
    assert text == (
        "BRIEFING (system text — do not show to the worker)\n"
        "Programme: MBW\n"
        "Worker: Asha Banda\n"
        "Topics, most important first:\n"
        "1. Follow-up Rate [FOLLOWUP] — 18 of 30 (60%), band yellow\n"
        "2. Visits passing verification [VV_PASS] — 16 of 20 (80%), band green\n"
        "   - part of this topic: Photo approval rate [PHOTO_OK] — 4 of 10 (40%), band red\n"
        "   - part of this topic: Visits failing GPS verification [GPS_FAIL] — 2 of 20 (10%), band green\n"
        f"{coach_briefing.CONTEXT_HEADER}\n"
        "- Expiring in 7 days — 25, band red\n"
        "- Daily Meter/Visit (m) — 8 m, band red\n"
        "Follow your conversation steps from the opening."
    )
    # Only the topics are read back (the picture covers exactly them) ...
    assert [t["key"] for t in coach_briefing.topics_from_briefing(text)] == ["FOLLOWUP", "VV_PASS"]
    # ... and the supervisor reads parts under their topic and the background apart.
    summary = coach_briefing.briefing_summary(text)
    assert [t["label"] for t in summary["topics"]] == ["Follow-up Rate", "Visits passing verification"]
    assert [p["status"] for p in summary["topics"][1]["parts"]] == ["off target", "on target"]
    assert [c["label"] for c in summary["context"]] == ["Expiring in 7 days", "Daily Meter/Visit (m)"]


def test_a_long_declared_briefing_drops_context_before_any_topic():
    topics, context = coach_briefing.briefing_plan(DECLARED, DECLARED["byFLW"][0]["ind"])
    full = coach_briefing.render_briefing(programme="P", worker="W", topics=topics, context=context)
    text, kept = coach_briefing.fit_briefing(
        programme="P", worker="W", topics=topics, context=context, note=None, limit=len(full) - 10
    )
    assert kept == topics and "Daily Meter/Visit" not in text and "Expiring in 7 days" in text


def test_a_declared_registry_skips_a_worker_with_nothing_to_discuss(user):
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        # Binta's own text cannot turn background into a topic.
        arguments={"workers": [{"key": "10::a10"}, {"key": "10::b10", "prompt": "Ask about expiring visits."}]},
        briefing=lambda: (DECLARED, "MBW"),
    )
    [w] = out["workers"]
    assert w["key"] == "10::a10" and w["indicators"] == ["FOLLOWUP", "VV_PASS"]
    assert coach_briefing.CONTEXT_HEADER in w["prompt"]
    assert out["skipped"] == [{"key": "10::b10", "name": "Binta", "reason": "nothing to discuss"}]


def test_a_saved_run_is_coached_by_todays_registry(monkeypatch):
    """Coaching rules and new bands reach a run saved before them; its figures do not change."""
    saved = {
        "source": "stored",
        "cMeasures": [{k: v for k, v in m.items() if k != "coach"} for m in DECLARED["cMeasures"]],
        "byFLW": [{"key": "10::a10", "ind": {"PHOTO_OK": {"band": "unbanded", "value": 0.4, "n": 10}}}],
    }
    live = [
        {**m, **({"bands": [74.5, 49.5], "direction": "higher"} if m["indicator"] == "PHOTO_OK" else {})}
        for m in DECLARED["cMeasures"]
    ]
    monkeypatch.setattr(
        "connect_labs.semantic.workflow_binding.resolve_registry_for", lambda *a, **k: ({}, {}, 0, 0, 0, 0)
    )
    monkeypatch.setattr("connect_labs.semantic.runtime.measure_catalog", lambda full: live)
    out = actions._with_live_coaching(saved, SimpleNamespace(), MagicMock(), 10, None)
    assert next(m for m in out["cMeasures"] if m["indicator"] == "FOLLOWUP")["coach"] == {"role": "topic", "order": 1}
    cell = out["byFLW"][0]["ind"]["PHOTO_OK"]
    assert cell == {"band": "red", "value": 0.4, "n": 10}  # 40% < 49.5, same figure
    # The saved run itself is untouched.
    assert saved["byFLW"][0]["ind"]["PHOTO_OK"]["band"] == "unbanded"


# ---------------------------------------------------------------------------
# Open Connect tasks (relearn) as a topic: read from Connect, always raised
# ---------------------------------------------------------------------------


def _task(username, name, status, created, due=None, completed=None):
    return {
        "username": username,
        "task_type_name": name,
        "status": status,
        "date_created": created,
        "due_date": due,
        "completed_at": completed,
    }


TASKS = [
    _task("A10", "GPS Relearn", "assigned", "2026-12-02T08:00:00Z", due="2026-12-09"),
    _task("a10", "Document Photo Relearn", "completed", "2026-11-20", completed="2026-11-25"),
    _task("a10", "MBW Audit Bot Conversation", "assigned", "2026-12-01"),
    _task("b10", "Document Photo Relearn", "assigned", "2026-12-03", due="2026-12-10"),
]


def test_open_tasks_are_the_workers_uncompleted_ones_of_that_kind():
    from connect_labs.workflow import connect_tasks

    found = connect_tasks.open_tasks(TASKS, "a10", "relearn")
    assert [t["task_type_name"] for t in found] == ["GPS Relearn"]
    assert connect_tasks.open_tasks(TASKS, "c10", "relearn") == []


def test_open_tasks_are_one_topic_placed_by_coach_order_and_never_dropped():
    from connect_labs.workflow import connect_tasks

    topic = coach_briefing.tasks_topic(connect_tasks.open_tasks(TASKS, "a10", "relearn"), order=1.5)
    topics, context = coach_briefing.briefing_plan(DECLARED, DECLARED["byFLW"][0]["ind"])
    topics = coach_briefing.with_tasks_topic(topics, topic)
    assert [t["key"] for t in topics] == ["FOLLOWUP", "OPEN_CONNECT_TASKS", "VV_PASS"]
    text = coach_briefing.render_briefing(programme="P", worker="W", topics=topics, context=context)
    assert (
        "2. Open relearn tasks [OPEN_CONNECT_TASKS] — GPS Relearn (assigned 2026-12-02, due 2026-12-09), "
        "not completed, band red" in text
    )
    assert [t["key"] for t in coach_briefing.topics_from_briefing(text)][1] == "OPEN_CONNECT_TASKS"
    assert coach_briefing.tasks_topic([]) is None
    # Too long: context goes, then other topics, but never the open tasks.
    _text, kept = coach_briefing.fit_briefing(
        programme="P", worker="W", topics=topics, context=context, note=None, limit=300
    )
    assert [t["key"] for t in kept] == ["FOLLOWUP", "OPEN_CONNECT_TASKS"]


def _source_with_tasks(graded, tasks, calls=None):
    def load():
        return graded, "MBW"

    def open_tasks(opp):
        if calls is not None:
            calls.append(opp)
        return tasks

    load.open_tasks = open_tasks
    return load


def _definition_with_tasks_topic():
    action = {**COACH, "defaults": {**COACH["defaults"], "open_tasks_topic": {"name_contains": "relearn", "order": 3}}}
    return SimpleNamespace(
        id=7, data={"config": {"actions": [action]}}, template_type=None, opportunity_ids=[10], name="Report"
    )


def test_a_worker_with_only_an_open_relearn_task_is_still_coached(user):
    calls = []
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition_with_tasks_topic(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::a10"}, {"key": "10::b10"}]},
        briefing=_source_with_tasks(DECLARED, TASKS, calls),
    )
    asha, binta = out["workers"]
    # Binta had nothing to discuss; her open relearn task is now the topic.
    assert "[OPEN_CONNECT_TASKS] — Document Photo Relearn (assigned 2026-12-03, due 2026-12-10)" in binta["prompt"]
    assert not binta.get("indicators")  # open tasks are not an indicator
    # Asha: after the indicator topics with a lower coach order.
    assert [t["key"] for t in coach_briefing.topics_from_briefing(asha["prompt"])] == [
        "FOLLOWUP",
        "VV_PASS",
        "OPEN_CONNECT_TASKS",
    ]
    assert asha["indicators"] == ["FOLLOWUP", "VV_PASS"]
    assert not out.get("skipped")
    assert set(calls) == {10}  # read for the worker's own opportunity (briefing_source caches it per opp)


def test_without_the_declaration_no_tasks_are_read(user):
    def never(opp):
        raise AssertionError("Connect must not be read")

    source = _source_with_tasks(DECLARED, TASKS)
    source.open_tasks = never
    out = preview(
        user,
        wda=_wda(),
        run=RUN,
        definition=_definition(),
        key="initiate_ai_coach",
        arguments={"workers": [{"key": "10::b10"}]},
        briefing=source,
    )
    assert out["skipped"] == [{"key": "10::b10", "name": "Binta", "reason": "nothing to discuss"}]


def test_connect_unreadable_refuses_rather_than_dropping_the_task(user):
    from connect_labs.workflow import connect_tasks

    source = _source_with_tasks(DECLARED, TASKS)

    def down(opp):
        raise connect_tasks.ConnectTaskError("Connect could not be reached to read the assigned tasks.")

    source.open_tasks = down
    with pytest.raises(ActionError, match="Could not read open tasks from Connect"):
        preview(
            user,
            wda=_wda(),
            run=RUN,
            definition=_definition_with_tasks_topic(),
            key="initiate_ai_coach",
            arguments={"workers": [{"key": "10::b10"}]},
            briefing=source,
        )


def test_a_lead_below_its_minimum_heads_its_topic_without_a_figure_and_is_not_context():
    cells = {
        "VV_PASS": {"band": "red", "value": 0.2, "n": 5},
        "PHOTO_OK": {"band": "red", "value": 0.4, "n": 10},
    }
    topics, context = coach_briefing.briefing_plan(DECLARED, cells)
    assert [(t["key"], t["band"], "numerator" in t) for t in topics] == [("VV_PASS", "none", False)]
    assert [p["key"] for p in topics[0]["parts"]] == ["PHOTO_OK"]
    assert context == []


def test_a_topic_with_many_parts_is_cut_to_fit():
    parts = [{"key": f"P{i}", "label": "p" * 64, "band": "red", "value": 1} for i in range(40)]
    topics = [{"key": "T", "label": "Topic", "band": "red", "value": 1, "parts": parts}]
    text, kept = coach_briefing.fit_briefing(programme="P", worker="W", topics=topics, note=None, limit=4000)
    assert len(text) <= 4000 and [t["key"] for t in kept] == ["T"] and 0 < len(kept[0]["parts"]) < 40
    assert len(topics[0]["parts"]) == 40  # the caller's topics are not changed


def test_a_saved_run_keeps_todays_topics_it_has_no_figure_for(monkeypatch):
    saved = {
        "source": "stored",
        "cMeasures": [{"indicator": "EXPIRING", "label": "Expiring in 7 days", "unit": "n", "flw_applicable": True}],
        "byFLW": [{"key": "10::a10", "ind": {"EXPIRING": {"band": "red", "value": 25, "n": 40}}}],
    }
    live = [
        {"indicator": "EXPIRING", "label": "Expiring in 7 days", "unit": "n", "flw_applicable": True},
        {"indicator": "NEW_TOPIC", "label": "New", "unit": "%", "flw_applicable": True, "coach": {"role": "topic"}},
    ]
    monkeypatch.setattr(
        "connect_labs.semantic.workflow_binding.resolve_registry_for", lambda *a, **k: ({}, {}, 0, 0, 0, 0)
    )
    monkeypatch.setattr("connect_labs.semantic.runtime.measure_catalog", lambda full: live)
    out = actions._with_live_coaching(saved, SimpleNamespace(), MagicMock(), 10, None)
    topics, context = coach_briefing.briefing_plan(out, out["byFLW"][0]["ind"])
    # Expiring is background under today's plan, so it is never raised as a topic.
    assert topics == [] and [c["key"] for c in context] == ["EXPIRING"]
