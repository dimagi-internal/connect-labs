"""Acting on somebody's work: check more of it, take them off the study, redo their interviews.

The rules these tests hold:

* previewing changes nothing; every step is kept with its date, its reason and who it was about;
* somebody watched gets more back checks, and only a random draw feeds the monitor's share;
* taking somebody off moves every household of theirs that nobody visited, once each, to other people,
  within the daily cap; nobody else's plan loses a household;
* an interview a back check confirmed is never redone; a redone one replaces the first in the results,
  the first is kept, and one that could not be redone is left out;
* the simulator never changes a visit already made, whatever is decided later;
* a rewind undoes all of it.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timezone

import pytest

from connect_labs.microplans.followup import actions, recurring, service, simulate, survey, team, workplan
from connect_labs.microplans.tests.test_followup_connect_work_areas import (  # noqa: F401
    OPP,
    TOKEN,
    connect,
)
from connect_labs.microplans.tests.test_followup_recurring import (  # noqa: F401
    _call,
    _next_quarter,
    _recurring_plan,
    recurring_tools,
)

CUTTER = recurring.SIM_CARELESS
TEAM = ["ada", "bo", "cy", CUTTER]
MONDAY = "2026-11-09"
HELD = {"drawn_at": "2026-11-06T09:00:00+00:00", "hold_first_batch": True}
GROUPS = ("treated", "screened_not_treated", "intervention_area", "comparison_area")


def _at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def _big_study(monkeypatch, per_batch=80, batches=3):
    """A confirmed study of ``per_batch`` households a week, week 1 unlocked."""
    da, plan = _recurring_plan(monkeypatch, simulated_dates=HELD)
    block = plan.data["followup"]
    block["recurring"]["config"]["cadence"] = "week"
    like = block["key"][0]
    key = []
    for i in range(per_batch * batches):
        lat, lon = 12.0 + (i % per_batch) // 10 * 0.001, 7.0 + (i % 10) * 0.001 + (i // per_batch) * 0.02
        cell = [int(round(lat / 0.0009)) + i // per_batch * 1000, int(round(lon / 0.0009))]
        row = {**like, "id": f"HH-{i:04d}", "lat": lat, "lon": lon, "cell": cell, "batch": 1 + i // per_batch}
        key.append({**row, "group": GROUPS[i % 4], "quarter": 1, "weight": 1.0})
    block["key"] = key
    for b in block["recurring"]["batches"]:
        b["households"] = per_batch
    actions.run(da, plan, "confirm_plan", {"enumerators": TEAM, "start": MONDAY}, at=_at("2026-11-07"))
    actions.run(da, da.plans[plan.id], "unlock_batch", at=_at(MONDAY))
    return da, plan.id


class Field:
    """The study stepped through time, its visits simulated from the plan as it stands."""

    def __init__(self, monkeypatch, da, pid, seed=1, events=None):
        self.da, self.pid, self.seed, self.events = da, pid, seed, events
        self.by = None
        monkeypatch.setattr(service, "study_visits", lambda plan, loader=None: self.visits())

    @property
    def plan(self):
        return self.da.plans[self.pid]

    @property
    def block(self):
        return self.plan.data["followup"]

    def visits(self):
        b = self.block
        made = simulate.survey_visits(
            service.issued_key_rows(b),
            service.batches(b),
            service.assignments(b),
            seed=self.seed,
            events=self.events,
            redo_rows=team.redo_rows(b),
            redo_plan=team.redo_entry(b),
            stopped=team.off(b),
        )
        checks = simulate.backcheck_visits(
            service.backcheck_rows(b),
            recurring.latest_visits(made),
            service.issued_key_rows(b),
            service.backcheck_assignments(b),
            seed=self.seed,
            events=self.events,
        )
        return {
            "survey": simulate.arrived(made, self.by),
            "backcheck": simulate.arrived(checks, self.by),
            "backcheck_same_person": [],
            "source": "synthetic",
            "errors": [],
        }

    def act(self, action, at, **args):
        self.by = _at(at)
        return actions.run(self.da, self.plan, action, args, at=self.by)

    def checks(self, at):
        self.act("draw_backchecks", at)
        self.act("assign_backchecks", at, backcheckers=["dee", "eve"])


@pytest.fixture
def field(monkeypatch):
    da, pid = _big_study(monkeypatch)
    return Field(monkeypatch, da, pid)


def _planned(block) -> Counter:
    return Counter(a["household_id"] for _, e, _ in team._entries(block) for a in e["plan"]["assignments"])


def _to_the_take_off(field):
    """Week 1 fieldwork, a first draw, the cutter watched, week 2 open and more back checks in."""
    field.checks("2026-11-12T18:00")
    field.act("watch_enumerator", "2026-11-12T19:00", enumerator=CUTTER, note="Quick interviews")
    field.act("unlock_batch", "2026-11-16T07:00")
    field.checks("2026-11-16T08:00")


# --- watching --------------------------------------------------------------------------------------------


def test_a_watched_enumerator_gets_more_back_checks_and_the_share_stays_random(field):
    field.checks("2026-11-12T18:00")
    before = repr(field.block)
    shown = actions.preview(field.plan, "watch_enumerator", {"enumerator": CUTTER}, at=field.by)
    assert "go on working" in shown["summary"] and repr(field.block) == before
    field.act("watch_enumerator", "2026-11-12T19:00", enumerator=CUTTER.upper(), note="Quick interviews")
    [entry] = team.team_log(field.block)
    assert (entry["enumerator"], entry["note"], entry["status"]) == (CUTTER, "Quick interviews", "watched")
    assert entry["at"].startswith("2026-11-12T19:00")
    field.act("draw_backchecks", "2026-11-14T18:00")
    done = Counter(v["enumerator"] for v in field.visits()["survey"] if v["answers"]["reached"] == survey.YES)
    rows = service.backcheck_rows(field.block)
    drawn = Counter(r["enumerator"] for r in rows)
    assert drawn[CUTTER] >= round(recurring.WATCHED_SHARE * done[CUTTER])
    assert all(drawn[n] < 0.5 * done[n] for n in ("ada", "bo", "cy"))
    assert {r["enumerator"] for r in rows if r["why"] == recurring.WATCHED} == {CUTTER}
    monitored = service.recurring_monitor(field.plan)["fieldwork"]["backchecks"]
    assert monitored["share_drawn"] < len(rows) / sum(done.values())


def test_visits_that_found_nobody_are_drawn_only_when_asked(field):
    field.act("draw_backchecks", "2026-11-14T18:00")
    assert {r["why"] for r in service.backcheck_rows(field.block)} == {recurring.RANDOM}
    field.act("draw_backchecks", "2026-11-14T18:30", missed_share=1)
    missed = {r["household_id"] for r in service.backcheck_rows(field.block) if r["why"] == recurring.MISSED}
    nobody = {v["household_id"] for v in field.visits()["survey"] if v["answers"]["reached"] != survey.YES}
    assert missed and missed <= nobody


# --- taking somebody off ------------------------------------------------------------------------------------


def test_taking_somebody_off_moves_every_unvisited_household_once(field):
    _to_the_take_off(field)
    field.by = _at("2026-11-18T19:00")
    before, saved = _planned(field.block), repr(field.block)
    shown = actions.preview(field.plan, "take_off_enumerator", {"enumerator": CUTTER}, at=field.by)
    assert repr(field.block) == saved
    visited = {v["household_id"] for v in field.visits()["survey"]}
    theirs = {
        a["household_id"]
        for _, e, _ in team._entries(field.block)
        for a in e["plan"]["assignments"]
        if a["enumerator"] == CUTTER
    }
    field.act("take_off_enumerator", "2026-11-18T19:00", enumerator=CUTTER, enumerators="ada, fay", note="Told us so")
    assert _planned(field.block) == before and set(before.values()) == {1}
    who = {
        a["household_id"]: a["enumerator"] for _, e, _ in team._entries(field.block) for a in e["plan"]["assignments"]
    }
    assert shown["moved"] == len(theirs - visited) > 0
    assert {who[h] for h in theirs - visited} == {"ada", "fay"}
    assert all(who[h] == CUTTER for h in theirs & visited)
    loads = team._busy(field.block)
    assert max(loads.values()) <= workplan.THRESHOLDS["interviews_per_day"]
    assert all(d > date(2026, 11, 18) for (n, d) in loads if n == "fay")
    assert CUTTER not in service.full_plan(field.block)["enumerators"]
    # Week 3 opens with the new people on it, and nobody goes back to the one taken off.
    field.act("unlock_batch", "2026-11-23T07:00")
    assert CUTTER not in {a["enumerator"] for a in service.assignments(field.block)["3"]["plan"]["assignments"]}
    field.by = _at("2026-12-06T18:00")
    after = [v for v in field.visits()["survey"] if v["visited_at"] > "2026-11-19"]
    assert after and CUTTER not in {v["enumerator"] for v in after}


def test_the_wrong_person_is_refused(field):
    field.by = _at("2026-11-12T19:00")
    for args, why in (
        ({}, "Say which"),
        ({"enumerator": "nobody"}, "no interviews planned"),
        ({"enumerator": "ada", "enumerators": ["ada"]}, "cannot take"),
    ):
        with pytest.raises(actions.ActionError, match=why):
            actions.preview(field.plan, "take_off_enumerator", args, at=field.by)
    field.act("take_off_enumerator", "2026-11-12T19:00", enumerator=CUTTER)
    for action in ("take_off_enumerator", "watch_enumerator"):
        with pytest.raises(actions.ActionError, match="off the study"):
            actions.preview(field.plan, action, {"enumerator": CUTTER}, at=field.by)
    with pytest.raises(actions.ActionError, match="cannot take"):
        actions.preview(field.plan, "take_off_enumerator", {"enumerator": "ada", "enumerators": [CUTTER]}, at=field.by)


# --- redoing ------------------------------------------------------------------------------------------------


def test_redone_interviews_replace_the_first_and_the_rest_are_left_out(field):
    _to_the_take_off(field)
    field.act("take_off_enumerator", "2026-11-18T19:00", enumerator=CUTTER)
    visits = field.visits()
    confirmed = team.confirmed_interviews(field.block, visits["survey"], visits["backcheck"])
    done = field.act("redo_interviews", "2026-11-19T08:00", enumerator=CUTTER)
    rows = team.redo_rows(field.block)
    assert done["to_redo"] == len(rows) > 0
    assert not {r["household_id"] for r in rows} & confirmed
    assert all(r["id"] == r["household_id"] + "R" for r in rows)
    cells = [tuple(r["cell"]) for r in [*field.block["key"], *rows]]
    assert len(set(cells)) == len(cells)
    assert max(team._busy(field.block).values()) <= workplan.THRESHOLDS["interviews_per_day"]
    with pytest.raises(actions.ActionError, match="no interview left"):
        actions.preview(field.plan, "redo_interviews", {"enumerator": CUTTER}, at=field.by)

    field.act("unlock_batch", "2026-11-23T07:00")
    field.by = _at("2026-12-06T18:00")
    visits = field.visits()
    stands = team.effective(field.block, visits["survey"])
    assert stands["redone"] and stands["redone"] | stands["doubtful"] == {r["household_id"] for r in rows}
    data = {r["household_id"]: r for r in service.final_dataset(field.block, visits)["rows"]}
    for h in stands["redone"]:
        assert data[h]["redone"] == "yes" and data[h]["first_enumerator"] == CUTTER != data[h]["enumerator"]
    for h in stands["doubtful"]:
        assert data[h]["outcome"] == "doubtful" and data[h]["final_weight"] == 0
    first = {r["household_id"]: r for r in service.final_dataset(field.block, visits, as_first_recorded=True)["rows"]}
    assert all(first[h]["enumerator"] == CUTTER for h in stands["redone"] | stands["doubtful"])
    out = service.recurring_monitor(field.plan)
    assert out["analysis"]["cleaning"]["redone"] == len(stands["redone"])
    assert out["analysis"]["as_first_recorded"]["estimates"]
    assert out["team"]["redo"]["to_go"] == 0
    assert {"redone"} <= {p["status"] for p in out["fieldwork"]["map"]["points"]}
    assert "left out" in actions.preview(field.plan, "close_fieldwork", {}, at=field.by)["summary"]


# --- the back checks' score -----------------------------------------------------------------------------------


def _scored(answers, bc, enumerator="ada"):
    drawn = [{"id": "BC-1", "household_id": "HH-1", "enumerator": enumerator, "draw": 1, "drawn_at": MONDAY}]
    visit = {"enumerator": enumerator, "visited_at": f"{MONDAY}T10:00:00+00:00"}
    return recurring.backcheck_agreement(
        drawn,
        {"HH-1": {**visit, "household_id": "HH-1", "answers": {"reached": "yes", **answers}}},
        [{**visit, "household_id": "BC-1", "enumerator": "dee", "answers": {"reached": "yes", **bc}}],
    )


def test_a_family_that_says_nobody_came_counts_on_its_own():
    told = {"child_under5": "yes", "children_under5": "2", "received_rutf": "yes"}
    assert home_refuted(_scored(told, {**told, "interviewed": "yes"})) == 0
    assert home_refuted(_scored(told, {**told, "interviewed": "no"})) == 1
    assert home_refuted(_scored(told, {**told, "interviewed": "dont_know"})) == 0


def home_refuted(score):
    [e] = score["enumerators"]
    return e["refuted"]


def test_denials_mean_stop_only_when_the_phone_agrees_or_honest_families_would_not_say_so():
    stop = recurring.refuted_means_stop
    assert stop(2, 7, phone_signs=True) and not stop(2, 7)
    assert not stop(1, 2, phone_signs=True)  # one can be another adult who did not know
    assert stop(3, 7) and stop(4, 10)
    assert not stop(3, 30) and not stop(0, 0, phone_signs=True)
    step = recurring.backcheck_next_step
    assert step(0.0, 20, 2, True).startswith("Stop")
    assert step(0.0, 20, 2).startswith("Ask those families again")
    assert step(0.0, 20, 1).startswith("Go back")


def test_an_honest_enumerator_two_families_deny_is_not_told_to_stop(field, monkeypatch):
    """Normal interviews at the right house, and two of six families who say nobody came."""
    _to_the_take_off(field)
    field.by = _at("2026-11-18T18:00")
    field.act("draw_backchecks", "2026-11-18T18:00", share=0.6)
    really = field.visits
    drawn = {who: [r["id"] for r in field.block["backcheck_key"] if r["enumerator"] == who][:6] for who in TEAM}
    honest = next(n for n in TEAM if n != CUTTER and len(drawn[n]) == 6)

    def denied():
        out = really()
        out["backcheck"] = [
            {
                "household_id": hid,
                "enumerator": "dee",
                "visited_at": "2026-11-17T10:00:00+00:00",
                "answers": {"reached": "yes", "interviewed": "no" if i < 2 else "yes"},
            }
            for who in (honest, CUTTER)
            for i, hid in enumerate(drawn[who])
        ]
        return out

    monkeypatch.setattr(field, "visits", denied)
    out = service.recurring_monitor(field.plan)
    steps = {e["enumerator"]: e for e in out["backchecks"]["enumerators"]}
    assert steps[honest]["refuted"] == steps[CUTTER]["refuted"] == 2
    assert steps[honest]["refuted_of"] == 6
    assert steps[honest]["next_step"].startswith("Ask those families again")
    assert steps[CUTTER]["next_step"].startswith("Stop")
    field.act("take_off_enumerator", "2026-11-18T19:00", enumerator=CUTTER)
    out = service.recurring_monitor(field.plan)
    assert {e["enumerator"]: e["next_step"] for e in out["backchecks"]["enumerators"]}[CUTTER] == "Taken off the study"


# --- the simulator --------------------------------------------------------------------------------------------


def test_what_is_decided_later_never_changes_a_visit_already_made(field):
    _to_the_take_off(field)
    field.by = _at("2026-11-18T19:00")
    then = field.visits()["survey"]
    field.act("take_off_enumerator", "2026-11-18T19:00", enumerator=CUTTER)
    field.act("redo_interviews", "2026-11-18T19:30", enumerator=CUTTER)
    field.by = _at("2026-12-06T18:00")
    by_id = {v["household_id"]: v for v in field.visits()["survey"]}
    met = [v for v in then if v["answers"]["reached"] == survey.YES]
    assert met and all(by_id[v["household_id"]] == v for v in met)


def test_rain_illness_and_a_late_phone(monkeypatch):
    da, pid = _big_study(monkeypatch)
    events = [
        {"type": "rain", "date": "2026-11-11"},
        {"type": "sick", "enumerator": "ada", "from": "2026-11-12", "to": "2026-11-13"},
        {"type": "late_sync", "enumerator": "bo", "from": "2026-11-12", "to": "2026-11-13", "synced": "2026-11-14"},
    ]
    f = Field(monkeypatch, da, pid, events=events)
    f.by = _at("2026-11-13T23:00")
    early = f.visits()["survey"]
    f.by = _at("2026-11-30T23:00")
    late = f.visits()["survey"]
    days = {(v["enumerator"], v["visited_at"][:10]) for v in late}
    assert not any(d == "2026-11-11" for _, d in days)
    assert not {("ada", "2026-11-12"), ("ada", "2026-11-13")} & days
    assert ("bo", "2026-11-12") in days and ("bo", "2026-11-12") not in {
        (v["enumerator"], v["visited_at"][:10]) for v in early
    }
    # Nothing is lost: everybody is still visited, just later, never more than the day's most.
    assert len(late) == 80
    assert max(Counter((v["enumerator"], v["visited_at"][:10]) for v in late).values()) <= simulate.DAY_MAX
    with pytest.raises(ValueError, match="Unknown event"):
        simulate.Calendar([{"type": "earthquake"}])


def test_honest_people_mostly_agree_and_the_cutter_does_not(monkeypatch):
    da, pid = _big_study(monkeypatch)
    f = Field(monkeypatch, da, pid)
    f.by = _at("2026-11-14T18:00")
    apart, met = Counter(), Counter()
    for seed in range(12):
        f.seed = seed
        rows = [r for r in service.issued_key_rows(f.block)]
        made = recurring.latest_visits(f.visits()["survey"])
        drawn = [
            {
                "id": "BC" + h[2:],
                "household_id": h,
                "lat": v["lat"],
                "lon": v["lon"],
                "drawn_at": "2026-11-14T00:00:00+00:00",
            }
            for h, v in made.items()
            if v["answers"]["reached"] == survey.YES
        ]
        for bc in simulate.backcheck_visits(drawn, made, rows, {}, seed=seed):
            v = made["HH" + bc["household_id"][2:]]
            if bc["answers"]["reached"] == survey.YES:
                kind = "cutter" if v["enumerator"] == CUTTER else "honest"
                met[kind] += 1
                apart[kind] += bc["answers"]["interviewed"] == survey.NO
    assert apart["honest"] / met["honest"] < 0.05 and apart["cutter"] / met["cutter"] > 0.15


# --- in Connect, and undoing it ---------------------------------------------------------------------------------


def test_a_dated_step_sends_nothing_to_connect(field, connect):  # noqa: F811
    field.block["connect"] = {"survey_opportunity_id": OPP}
    out = field.act("take_off_enumerator", "2026-11-12T19:00", enumerator=CUTTER)
    assert out["connect_assignment"]["assigned_in_connect"] is False
    assert not connect.calls


def _held_in_connect(field, connect):  # noqa: F811
    """Week 1 as Connect holds it: assigned as planned, what was visited by 12 November marked so."""
    connect.workers.update({103: "cy", 104: CUTTER, 105: "fay"})
    field.block["connect"] = {"survey_opportunity_id": OPP}
    as_me = actions.ConnectAccess(token=lambda: TOKEN)
    ids = {name: access for access, name in connect.workers.items()}
    field.by = _at("2026-11-12T19:00")
    block = field.block
    rows = service.batch_key_rows(block, service.find_batch(block, 1))
    actions._upload(field.plan, block, "survey", rows, at=None, connect=as_me)
    for a in service.assignments(block)["1"]["plan"]["assignments"]:
        connect.areas[a["household_id"]].update(username=a["enumerator"], status="NOT_VISITED")

    def act(action, **args):
        return actions.run(field.da, field.plan, action, {"access_ids": ids, **args}, connect=as_me)

    return act


def test_in_connect_the_households_move_and_the_redone_ones_are_new_work_areas(field, connect):  # noqa: F811
    act = _held_in_connect(field, connect)
    visited = {v["household_id"] for v in field.visits()["survey"]}
    for h in visited:
        connect.areas[h]["status"] = "VISITED"
    theirs = {h for h, a in connect.areas.items() if a["username"] == CUTTER}

    out = act("take_off_enumerator", enumerator=CUTTER, enumerators=["ada", "fay"])
    assert out["connect_assignment"]["assigned_in_connect"], out["connect_assignment"]
    assert {connect.areas[h]["username"] for h in theirs - visited} == {"ada", "fay"}
    assert all(connect.areas[h]["username"] == CUTTER for h in theirs & visited)

    out = act("redo_interviews", enumerator=CUTTER, enumerators=["fay"])
    redone = {r["id"] for r in team.redo_rows(field.block)}
    assert out["connect_assignment"]["assigned_in_connect"], out["connect_assignment"]
    assert redone and {connect.areas[h]["username"] for h in redone} == {"fay"}
    # Closing takes back the redone ones nobody got to, too.
    act("close_fieldwork")
    assert not any(connect.areas[h]["username"] for h in redone)


def test_a_household_connect_already_has_visited_stays_with_whoever_visited_it(field, connect):  # noqa: F811
    act = _held_in_connect(field, connect)
    seen = {v["household_id"] for v in field.visits()["survey"]}
    just_done = next(h for h, a in sorted(connect.areas.items()) if a["username"] == CUTTER and h not in seen)
    connect.areas[just_done]["status"] = "VISITED"  # finished since Labs last read the visits
    act("take_off_enumerator", enumerator=CUTTER)
    assert connect.areas[just_done]["username"] == CUTTER
    who = {
        a["household_id"]: a["enumerator"] for _, e, _ in team._entries(field.block) for a in e["plan"]["assignments"]
    }
    assert who[just_done] == CUTTER


def test_a_step_connect_did_not_take_is_sent_by_running_it_again(field, connect):  # noqa: F811
    act = _held_in_connect(field, connect)
    connect.fail[("PATCH", "work_areas/bulk_update/")] = (500, {"detail": "no"})
    out = act("take_off_enumerator", enumerator=CUTTER, enumerators=["ada"])
    assert "Run the same step again" in out["summary"]
    connect.fail.clear()
    kept = len(team.team_log(field.block))
    out = act("take_off_enumerator", enumerator=CUTTER)
    assert out["connect_assignment"]["assigned_in_connect"] and "done before" in out["summary"]

    connect.fail[("POST", "work_areas/bulk_create/")] = (500, {"detail": "no"})
    out = act("redo_interviews", enumerator=CUTTER, enumerators=["fay"])
    assert "Upload to Connect failed" in out["summary"] and "Run the same step again" in out["summary"]
    redo = {r["id"] for r in team.redo_rows(field.block)}
    assert redo and not redo & set(connect.areas)
    connect.fail.clear()
    act("redo_interviews", enumerator=CUTTER)
    assert {connect.areas[h]["username"] for h in redo} == {"fay"}
    assert len(team.team_log(field.block)) == kept + 1  # sending again is not another step


def test_whoever_was_to_redo_interviews_can_be_taken_off_too(field):
    field.by = _at("2026-11-12T19:00")
    field.act("take_off_enumerator", "2026-11-12T19:00", enumerator=CUTTER)
    field.act("redo_interviews", "2026-11-12T19:30", enumerator=CUTTER, enumerators=["ada"])
    field.act("take_off_enumerator", "2026-11-12T20:00", enumerator="ada")
    who = {a["enumerator"] for a in team.redo_entry(field.block)["plan"]["assignments"]}
    assert who and not who & {"ada", CUTTER}
    assert len(team.redo_entry(field.block)["plan"]["assignments"]) == len(team.redo_rows(field.block))


def test_the_next_quarter_keeps_the_redone_interviews(field):
    field.act("take_off_enumerator", "2026-11-12T19:00", enumerator=CUTTER)
    field.act("redo_interviews", "2026-11-12T19:30", enumerator=CUTTER)
    before = team.redo_rows(field.block)
    # The big study's households are made up here, so the next quarter draws beside them.
    _next_quarter(field.da, field.plan)
    assert before and team.redo_rows(field.block) == before


def test_somebody_taken_off_does_no_back_checks(field):
    field.act("draw_backchecks", "2026-11-12T18:00")
    field.act("take_off_enumerator", "2026-11-12T19:00", enumerator=CUTTER)
    made = service.plan_backcheck_assignment(field.plan)
    assert CUTTER not in made["backcheckers"]
    with pytest.raises(service.FollowupFieldworkError, match="taken off"):
        service.plan_backcheck_assignment(field.plan, backcheckers=["dee", CUTTER])


def test_a_team_assigned_by_hand_in_connect_can_be_acted_on(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    rows = service.issued_key_rows(plan.data["followup"])
    visits = [
        {"household_id": r["id"], "enumerator": "real1", "visited_at": f"{MONDAY}T10:00:00+00:00"} for r in rows[:3]
    ]
    visits = [{**v, "answers": {"reached": "yes", "child_under5": "no"}} for v in visits]
    out = {"survey": visits, "backcheck": [], "backcheck_same_person": [], "source": "connect", "errors": []}
    monkeypatch.setattr(service, "study_visits", lambda plan, loader=None: out)
    actions.run(da, plan, "watch_enumerator", {"enumerator": "real1"})
    assert team.watched(da.plans[plan.id].data["followup"]) == {"real1"}
    done = actions.run(da, da.plans[plan.id], "take_off_enumerator", {"enumerator": "real1"})
    assert "move those there" in done["summary"]
    done = actions.run(da, da.plans[plan.id], "redo_interviews", {"enumerator": "real1", "enumerators": "real2"})
    assert done["to_redo"] == 3


def test_a_back_check_of_a_redone_interview_is_held_against_that_one():
    first = {
        "household_id": "HH-1",
        "enumerator": CUTTER,
        "answers": {"reached": "yes", "child_under5": "yes", "received_rutf": "yes"},
    }
    again = {"household_id": "HH-1", "enumerator": "ada", "redone": True}
    again["answers"] = {"reached": "yes", "child_under5": "yes", "received_rutf": "no"}
    drawn = {"id": "BC-1", "household_id": "HH-1", "enumerator": "ada"}
    bc = [
        {
            "household_id": "BC-1",
            "visited_at": MONDAY,
            "answers": {"reached": "yes", "child_under5": "yes", "received_rutf": "no"},
        }
    ]
    for row, share in ((drawn, 1.0), ({**drawn, "enumerator": CUTTER}, 0.5)):
        [e] = recurring.backcheck_agreement([row], {"HH-1": first}, bc, {"HH-1": again})["enumerators"]
        assert e["overall"]["share"] == share


def test_on_the_older_form_an_interview_stands_when_every_answer_matches():
    told = {"reached": "yes", "child_under5": "yes", "received_rutf": "yes"}
    block = {"backcheck_key": [{"id": "BC-1", "household_id": "HH-1", "enumerator": "ada"}]}
    visit = {"enumerator": "ada", "visited_at": MONDAY}
    survey_visits = [{**visit, "household_id": "HH-1", "answers": told}]
    for answers, stands in ((told, {"HH-1"}), ({**told, "received_rutf": "no"}, set())):
        assert (
            team.confirmed_interviews(block, survey_visits, [{**visit, "household_id": "BC-1", "answers": answers}])
            == stands
        )


def test_a_visit_that_slips_is_made_the_next_day(field):
    field.by = _at("2026-11-30T18:00")
    day = {
        a["household_id"]: recurring._field_date(MONDAY + "T00:00:00+00:00", a["day"]).date()
        for a in service.assignments(field.block)["1"]["plan"]["assignments"]
    }
    first_try = {}
    for seed in range(8):
        b = field.block
        made = simulate.survey_visits(
            service.issued_key_rows(b), service.batches(b), service.assignments(b), seed=seed
        )
        for v in made:
            first_try.setdefault((seed, v["household_id"]), date.fromisoformat(v["visited_at"][:10]))
    late = Counter((when - day[h]).days for (_, h), when in first_try.items())
    assert late[1] > 0 and late[1] > sum(n for d, n in late.items() if d > 2)


@pytest.mark.django_db
def test_a_rewind_undoes_the_steps(field):
    field.checks("2026-11-12T18:00")
    before = _planned(field.block), service.assignments(field.block), service.full_plan(field.block)
    field.act("watch_enumerator", "2026-11-12T19:00", enumerator=CUTTER)
    field.act("take_off_enumerator", "2026-11-13T19:00", enumerator=CUTTER)
    field.act("redo_interviews", "2026-11-13T20:00", enumerator=CUTTER)
    as_of = service.block_as_of(field.block, _at("2026-11-12T20:00"))
    assert team.watched(as_of) == {CUTTER} and not team.redo_rows(as_of)

    service.rewind(field.da, field.plan, _at("2026-11-12T18:30"))
    assert (_planned(field.block), service.assignments(field.block), service.full_plan(field.block)) == before
    assert not team.team_log(field.block) and not team.redo_rows(field.block)


@pytest.mark.django_db
def test_the_tools_take_somebody_off_and_the_redone_visits_are_recorded(recurring_tools, monkeypatch):  # noqa: F811
    from connect_labs.microplans.models import FollowupVisit

    da, pid = _big_study(monkeypatch, per_batch=40)
    monkeypatch.setattr("connect_labs.mcp.tools.microplans_followup._data_access", lambda user, program_id: da)
    user, args = recurring_tools["user"], {"program_id": 10242, "plan_id": pid}
    sim = {**args, "seed": 1, "start_date": "2026-11-10", "events": [{"type": "corner_cutter", "enumerator": CUTTER}]}
    assert _call(user, "microplans_followup_simulate_visits", {**sim, "until": "2026-11-12"})["structuredContent"][
        "recorded"
    ]
    act = {**args, "run": True, "enumerator": CUTTER, "note": "Families say nobody came"}
    for action, at in (("take_off_enumerator", "2026-11-12T19:00"), ("redo_interviews", "2026-11-12T20:00")):
        out = _call(user, "microplans_followup_action", {**act, "action": action, "at": at})["structuredContent"]
        assert out["done"] is True
    _call(user, "microplans_followup_simulate_visits", {**sim, "until": "2026-11-28"})
    assert FollowupVisit.objects.filter(plan_id=pid, household_id__endswith="R").exists()
    bad = _call(user, "microplans_followup_simulate_visits", {**sim, "events": [{"type": "sick"}]})
    assert bad["isError"] is True
