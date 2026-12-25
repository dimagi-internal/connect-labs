"""The stock forecast: children in treatment and those still to enrol, against the stock where it is.

THIS REPOSITORY IS PUBLIC. Every username, id and figure here is invented.

The world, read on Monday 28 September 2026 (TODAY), the day of the last visit:

  Partner store: 500 sachets in on 10 Aug, 200 out to worker-acacia and 50 to
  worker-baobab on 18 Aug -- 250 left.

  worker-acacia (on hand 200 - 128 given out = 72):
    child-a  enrolled at Screening 8 Sep (10), followed up 15 and 22 Sep (14
             each) -- open, received 38. A follow-up on 27 Sep was REJECTED:
             its 14 never count.
    child-b  enrolled 1 Sep, recovered 22 Sep -- exited, received 52.
    child-c  enrolled 19 Aug, last seen 26 Aug -- lost (33 days, over 21).
    child-d  followed up 25 Sep with no Screening in the data -- an open
             carry-over case, received 14.
    child-e  screened 18 Sep and NOT enrolled -- not a case.
  worker-baobab (on hand 50 - 10 = 40):
    child-f  enrolled at Screening 28 Sep (10) -- open, received 10.

Too few cases for anything to be measured (K_MIN is 5), no protocol on the
commodity, and the caller's course is 150: every week of treatment is a tenth
of it, 15 sachets. Each worker enrolled one child in the last three weeks, so
a third of a child a week is projected; a cohort enrolling in week i needs 5
sachets in each week from i on.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.supply_chain.models import Movement, SupplyPoint
from connect_labs.supply_chain.stock.services import belief, forecast
from connect_labs.supply_chain.stock.services.dispensing import validate_cases
from connect_labs.supply_chain.stock.services.flow import flow
from connect_labs.supply_chain.tests.test_visit_reader import (  # noqa: F401 -- fixtures
    PROGRAM,
    RUTF_LINES,
    RUTF_PATH,
    _rule,
    da,
    read,
    rutf,
    store,
    visit,
)
from connect_labs.supply_chain.values import Quantity

pytestmark = pytest.mark.django_db

TODAY = date(2026, 9, 28)
ENROL = "form.screening_outcome.rutf_enrollment"
OUTCOME = "form.case_state.outcome_value"
CASES = {
    "enrol": {"forms": ["Screening"], "path": ENROL, "equals": "yes"},
    "outcome": {"path": OUTCOME, "open": ["enrolled"], "exit": ["recovered"], "complete": ["recovered"]},
    "lost_after_days": 21,
}
COURSE = Decimal(150)


def _screening(vid, on, child, enrolled, given=None, username="worker-acacia"):
    answers = {ENROL: "yes" if enrolled else "no"}
    if given is not None:
        answers[RUTF_PATH] = str(given)
    return visit(vid, on=on, name="Screening ", entity_id=child, username=username, user_id=f"uuid-{username}",
                 answers=answers)  # fmt: skip


def _follow_up(vid, on, child, given, outcome="enrolled", username="worker-acacia", **extra):
    return visit(vid, on=on, name="Visit Form", entity_id=child, username=username, user_id=f"uuid-{username}",
                 answers={OUTCOME: outcome, RUTF_PATH: str(given)}, **extra)  # fmt: skip


def _move(item, kind, quantity, on, frm=None, to=None):
    Movement.objects.create(
        program_id=PROGRAM,
        kind=kind,
        occurred_on=on,
        from_supply_point=frm,
        to_supply_point=to,
        item=item,
        commodity=item.commodity,
        quantity=Decimal(quantity),
        quantity_unit="sachet",
        source="we_recorded",
    )


@built_once
def world(da, rutf, store):  # noqa: F811
    rule = _rule(rutf, store, RUTF_LINES, cases=validate_cases(CASES))
    _move(rutf, "receipt", 500, date(2026, 8, 10), to=store)
    read(
        da,
        [
            _screening(1, "2026-09-08", "child-a", True, 10),
            _follow_up(2, "2026-09-15", "child-a", 14),
            _follow_up(3, "2026-09-22", "child-a", 14),
            _follow_up(4, "2026-09-27", "child-a", 14, status="rejected"),
            _screening(5, "2026-09-01", "child-b", True, 10),
            _follow_up(6, "2026-09-08", "child-b", 14),
            _follow_up(7, "2026-09-15", "child-b", 14),
            _follow_up(8, "2026-09-22", "child-b", 14, outcome="recovered"),
            _screening(9, "2026-08-19", "child-c", True, 10),
            _follow_up(10, "2026-08-26", "child-c", 14),
            _follow_up(11, "2026-09-25", "child-d", 14),
            _screening(12, "2026-09-18", "child-e", False),
            _screening(13, "2026-09-28", "child-f", True, 10, username="worker-baobab"),
        ],
    )
    acacia = SupplyPoint.objects.get(connect_username="worker-acacia")
    baobab = SupplyPoint.objects.get(connect_username="worker-baobab")
    _move(rutf, "distribution", 200, date(2026, 8, 18), frm=store, to=acacia)
    _move(rutf, "distribution", 50, date(2026, 8, 18), frm=store, to=baobab)
    return {"rule": rule, "item": rutf, "store": store, "acacia": acacia, "baobab": baobab}


def _run(world, **kwargs):
    kwargs.setdefault("on_date", TODAY)
    kwargs.setdefault("course_size_fallback", COURSE)
    return forecast.forecast(PROGRAM, world["item"], **kwargs)


def _worker(out, name):
    return next(w for w in out["workers"] if w["name"] == name)


def _store(out, world):
    return next(s for s in out["stores"] if s["supply_point_id"] == world["store"].pk)


def _needs(row):
    return [Decimal(week["need"]) for week in row["weeks"]]


def test_the_world_reads_as_described(world):
    on_hand = {b.point.name: b.on_hand.amount for b in belief.worker_beliefs(PROGRAM, world["item"], on_date=TODAY)}
    assert on_hand == {"worker-acacia": Decimal(72), "worker-baobab": Decimal(40)}


def test_open_cases_and_what_they_are_still_owed(world):
    out = _run(world)

    acacia, baobab = _worker(out, "worker-acacia"), _worker(out, "worker-baobab")
    assert (acacia["open_cases"], acacia["carry_over_cases"], acacia["owed"]) == (2, 1, "248")  # 112 + 136
    assert (baobab["open_cases"], baobab["owed"]) == (1, "140")
    assert (out["programme"]["open_cases"], out["programme"]["owed"]) == (3, "388")


def test_exited_and_lost_cases_owe_nothing_and_an_unenrolled_child_is_no_case(world):
    out = _run(world)

    cohorts = {c["week_of"]: (c["children"], c["carry_over"], c["owed"]) for c in out["cohorts"]}
    # child-a (week of 7 Sep), child-d (21 Sep, carry-over), child-f (28 Sep); never b, c or e.
    assert cohorts == {"2026-09-07": (1, 0, "112"), "2026-09-21": (1, 1, "136"), "2026-09-28": (1, 0, "140")}


def test_a_rejected_visits_sachets_are_not_received(world):
    out = _run(world)

    # child-a received 10 + 14 + 14; the rejected 27 Sep follow-up would have made it 52 (owed 98).
    assert next(c for c in out["cohorts"] if c["week_of"] == "2026-09-07")["owed"] == "112"


def test_committed_follows_the_profile_and_stops_at_the_course(world):
    out = _run(world)

    committed = [Decimal(week["committed"]) for week in _worker(out, "worker-acacia")["weeks"]]
    # child-a has 112 left, child-d 136, both at 15 a week: child-a's runs out in week 8. child-d had
    # 14 of this week's 15 on 25 Sep, so the first week owes it 1.
    assert committed == [Decimal(16)] + [Decimal(30)] * 6 + [Decimal(22)]
    course = out["basis"]["course"]
    assert (course["size"], course["basis"], course["completed_cases"], course["protocol_size"]) == (
        "150",
        "default",
        1,
        None,
    )
    assert (course["setting"], course["chosen"], course["low"], course["high"]) == ("standard", "high", None, "150")
    assert {p["basis"] for p in out["basis"]["profile"]} == {"default"}


def test_new_children_are_projected_from_each_workers_own_enrolment(world):
    out = _run(world)

    acacia = _worker(out, "worker-acacia")
    assert (acacia["enrolled_per_week"], acacia["enrolment_weeks"]) == ("0.3", 3)
    assert [Decimal(week["new"]) for week in acacia["weeks"]] == [Decimal(5 * (i + 1)) for i in range(8)]
    assert out["programme"]["enrolled_per_week"] == "0.7"


def test_too_little_history_projects_no_new_children(world):
    world["rule"].active_from = date(2026, 9, 20)  # only the last seven days lie inside the rule's life
    world["rule"].save()

    acacia = _worker(_run(world), "worker-acacia")

    assert (acacia["enrolled_per_week"], acacia["enrolment_weeks"]) == (None, 1)
    assert {week["new"] for week in acacia["weeks"]} == {"0"}


def test_a_scenario_of_nothing_leaves_only_what_is_committed(world):
    acacia = _worker(_run(world, scenario=0), "worker-acacia")
    assert acacia["need_total"] == "218"


def test_a_worker_runs_dry_the_day_their_need_passes_their_stock(world):
    out = _run(world)

    # The caseload answer: only the children already in treatment, never those yet to enrol.
    # acacia: committed 16, 30, 30 against 72 -- 10 of the third week's 30 last 3 of its days.
    assert _worker(out, "worker-acacia")["runs_dry_on"] == "2026-10-19"
    # baobab: child-f had 10 of its first 15 on the anchor day: 5, 15, 15, then 5 of the fourth week's 15 against 40.
    assert _worker(out, "worker-baobab")["runs_dry_on"] == "2026-10-22"
    # With the children expected to enrol counted too, they run dry sooner; that is kept apart.
    assert _worker(out, "worker-acacia")["runs_dry_with_enrolments_on"] == "2026-10-14"
    assert [w["name"] for w in out["workers"]] == ["worker-acacia", "worker-baobab"]  # soonest, then by name
    assert _worker(out, "worker-acacia")["shortfall_by_end"] == "326"


def test_a_store_runs_dry_when_what_its_workers_cannot_cover_passes_its_own_stock(world):
    out = _run(world)

    partner = _store(out, world)
    assert [Decimal(v) for v in partner["demand_from_below"]] == [0, 0, 59, 144, 239, 344, 459, 576]
    assert (partner["runs_dry_on"], partner["shortfall_by_end"]) == ("2026-11-03", "326")
    assert partner["workers"] == 2
    assert Decimal(partner["own_on_hand"]["amount"]) == Decimal(250)
    # With one store at the top, the programme runs dry the same day.
    assert (out["programme"]["runs_dry_on"], out["programme"]["shortfall_by_end"]) == ("2026-11-03", "326")
    # The line a page draws: what the store has left once its workers' shortfalls are met.
    assert [Decimal(v) for v in out["programme"]["left_at_top"]][:6] == [250, 250, 191, 106, 11, -94]


def test_a_store_carries_its_pace_run_out_beside_its_need_run_out(world):
    """Two different dates under two different labels (#2375).

    At NEED the partner runs dry 3 Nov (above). At PACE -- the Network page's
    cover, its workers' own 14-day paces added -- everything below it lasts:
    362 sachets (250 + 72 + 40) at acacia's 70 in the last 14 days (5 a day;
    baobab has one day of dispensing, so no pace yet) is 72 days.
    """
    partner = _store(_run(world), world)

    assert partner["runs_dry_on"] == "2026-11-03"
    assert partner["runs_out_at_pace_on"] == "2026-12-09"
    assert partner["pace_window_days"] == 14


def test_an_order_on_its_way_counts_at_the_programme_only(world, monkeypatch):
    from connect_labs.supply_chain.stock.services import network

    def inbound(program_id, points, item=None, as_of=None):
        return {
            world["store"].pk: [
                {"contract_id": 1, "reference": "PO-1", "outstanding": Quantity(Decimal(300), "sachet"),
                 "expected_on": date(2026, 10, 20), "overdue": False},
                {"contract_id": 2, "reference": "PO-2", "outstanding": Quantity(Decimal(100), "sachet"),
                 "expected_on": None, "overdue": False},
            ]
        }  # fmt: skip

    monkeypatch.setattr(network, "_expected_inbound", inbound)
    out = _run(world)

    assert _store(out, world)["runs_dry_on"] == "2026-11-03"  # a store's own stock is what it holds
    programme = out["programme"]
    assert [Decimal(v) for v in programme["inbound_by_week"]] == [0, 0, 0, 300, 0, 0, 0, 0]
    assert [(o["reference"], o["counted"]) for o in programme["inbound"]] == [("PO-1", True), ("PO-2", False)]
    # 550 available from week 4: the last week's 576 passes it.
    assert (programme["runs_dry_on"], programme["shortfall_by_end"]) == ("2026-11-22", "26")


def test_visits_that_stop_early_move_the_anchor_back_and_say_so(world):
    out = _run(world, on_date=TODAY + timedelta(days=5))

    assert (out["as_of"], out["anchor"], out["data_to"]) == ("2026-10-03", "2026-09-28", "2026-09-28")
    assert _worker(out, "worker-acacia")["runs_dry_on"] == "2026-10-19"


def test_without_a_case_rule_the_forecast_is_the_workers_pace(world):
    world["rule"].cases = {}
    world["rule"].save()

    out = _run(world)

    assert out["cases_configured"] is False
    acacia = _worker(out, "worker-acacia")
    pace = belief.point_belief(PROGRAM, world["acacia"], world["item"], on_date=TODAY).amc.amount
    assert acacia["basis"] == "pace"
    assert _needs(acacia)[0] == (pace / 30 * 7).quantize(Decimal("0.1"))
    assert (acacia["owed"], acacia["enrolled_per_week"]) == (None, None)


def test_numbers_agree_with_worker_stock_and_stock_flow(world):
    out = _run(world)
    wired = {b.point.pk: belief.wire(b) for b in belief.worker_beliefs(PROGRAM, world["item"], on_date=TODAY)}
    given = {
        link["source"]: link["series"][-1]
        for link in flow(PROGRAM, world["item"], on_date=TODAY)["links"]
        if link["target"] == "given"
    }
    for worker in out["workers"]:
        stock = wired[worker["supply_point_id"]]
        assert (worker["on_hand"], worker["dispensed"]) == (stock["on_hand"], stock["dispensed"])
        assert Decimal(worker["dispensed"]["amount"]) == Decimal(given[f"p{worker['supply_point_id']}"])
    # What the history shows given out is what the ledger posted in those weeks.
    assert sum(Decimal(week["given_out"]) for week in out["history"]) == Decimal(128 + 10)


def test_the_operation_is_a_read_on_the_mcp_catalogue_and_returns_the_forecast(world, da):  # noqa: F811
    from connect_labs.supply_chain.operations import agent_operations, call_operation

    assert "stock_forecast" in agent_operations()
    assert agent_operations()["stock_forecast"].is_write is False

    out = call_operation(
        "stock_forecast", da, {"item_id": world["item"].pk, "as_of": TODAY.isoformat(), "course_size": 150}
    )

    assert _worker(out, "worker-acacia")["runs_dry_on"] == "2026-10-19"
    assert out["basis"]["course"]["basis"] == "default"


def test_with_no_day_given_stock_is_read_today_and_a_delivery_since_the_last_visit_counts(world):
    _move(world["item"], "distribution", 100, TODAY + timedelta(days=3), frm=world["store"], to=world["acacia"])

    out = forecast.forecast(PROGRAM, world["item"], course_size_fallback=COURSE)

    acacia = _worker(out, "worker-acacia")
    today = belief.wire(belief.point_belief(PROGRAM, world["acacia"], world["item"]))
    assert acacia["on_hand"] == today["on_hand"]
    assert Decimal(acacia["on_hand"]["amount"]) == Decimal(172)
    assert out["anchor"] == "2026-09-28"  # the cases are still read at the last visit


def test_an_empty_scope_is_nobody_not_everybody(world):
    out = _run(world, opportunity_ids=[])

    assert out["workers"] == []
    assert {week["given_out"] for week in out["history"]} == {"0"}


def test_a_worker_below_zero_has_nothing_and_passes_all_their_need_up(world):
    _move(world["item"], "loss", 100, TODAY, frm=world["acacia"])  # 72 - 100: the records ran ahead

    out = _run(world)

    acacia = _worker(out, "worker-acacia")
    assert (acacia["runs_dry_on"], acacia["stock_known"]) == ("2026-09-28", True)
    # Week one: acacia's whole 21 (nothing held to set against it); baobab is still covered.
    assert Decimal(_store(out, world)["demand_from_below"][0]) == Decimal(21)


def test_workers_with_too_little_history_are_counted_not_hidden(world):
    world["rule"].active_from = date(2026, 9, 20)
    world["rule"].save()

    assert _run(world)["programme"]["workers_without_enrolment_rate"] == 2


def test_the_profile_is_measured_once_enough_children_were_in_treatment_all_week():
    anchor = date(2026, 9, 28)
    cases = []
    for n in range(5):
        start = anchor - timedelta(days=21)
        case = forecast.Case(
            key=(1, f"child-{n}"), opportunity_id=1, supply_point_id=1, enrolled_on=start, enrol_point_id=1,
            carry_over=False, last_seen=start + timedelta(days=14), outcome="enrolled",
        )  # fmt: skip
        case.visits = [
            (start, Decimal(10)),
            (start + timedelta(days=7), Decimal(14)),
            (start + timedelta(days=14), Decimal(14)),
        ]
        cases.append(case)

    profile = forecast.delivery_profile(cases, anchor, COURSE, None)

    assert {k: v for k, (v, _) in profile.measured.items()} == {0: Decimal(10), 1: Decimal(14), 2: Decimal(14)}
    assert (profile.week(5), profile.basis(5)) == (Decimal(14), "steady")


def _visited(n, every_days, sachets, visits=4, anchor=date(2026, 9, 28)):
    start = anchor - timedelta(days=every_days * (visits - 1))
    case = forecast.Case(
        key=(1, f"child-{n}"), opportunity_id=1, supply_point_id=1, enrolled_on=start, enrol_point_id=1,
        carry_over=False, last_seen=anchor, outcome="enrolled",
    )  # fmt: skip
    case.visits = [(start + timedelta(days=every_days * i), Decimal(sachets)) for i in range(visits)]
    return case


def test_the_protocol_leads_every_week_even_where_visits_measured_less():
    """#2386: the forecast is what a child is meant to get -- 14 a week -- not the measured 10."""
    anchor = date(2026, 9, 28)
    cases = [_visited(n, 7, 10, anchor=anchor) for n in range(5)]

    profile = forecast.delivery_profile(cases, anchor, Decimal(168), Decimal(2))

    assert [profile.week(k) for k in range(4)] == [Decimal(14)] * 4
    assert {profile.basis(k) for k in range(4)} == {"protocol"}


def test_what_children_are_given_is_measured_over_the_days_between_their_visits():
    """Seen every 8 days and given 13 each time: 1.6 a day, 81% of a 2-a-day protocol.

    The last visit has no next one, so its 13 are not over any days and are left out.
    """
    cases = [_visited(n, 8, 13) for n in range(5)]

    delivered = forecast.delivered_ration(cases, Decimal(2))

    assert delivered == {
        "per_day": "1.6",
        "per_week": "11.4",
        "share_of_protocol": 81,
        "protocol_per_day": "2",
        "days_between_visits": "8",
        "sachets_per_visit": "13",
        "children": 5,
        "intervals": 15,
    }
    # Too few children with two visits is no figure, never a guess.
    assert forecast.delivered_ration(cases[:4], Decimal(2)) is None


def _exited(world, received_each):
    return [
        forecast.Case(
            key=(1, f"child-{n}"), opportunity_id=world["rule"].opportunity_id, supply_point_id=1,
            enrolled_on=TODAY, enrol_point_id=1, carry_over=False, last_seen=TODAY, outcome="recovered",
            received=Decimal(received), status="exited",
        )  # fmt: skip
        for n, received in enumerate(received_each)
    ]


def test_the_expected_course_leads_once_enough_children_finished_with_the_protocol_as_its_limit(world):
    """The 2026-11 revisit of "the protocol leads" (#2386): 168 for everyone overstates need."""
    commodity = world["item"].commodity
    commodity.course_definition = {"base_units_per_course": 168, "base_units_per_day": 2}
    commodity.save()

    out = forecast.course_size(_exited(world, (100, 120, 140, 150, 160)), [world["rule"]], world["item"], COURSE)
    assert (out["basis"], out["size"], out["completed_cases"], out["protocol_size"]) == ("measured", 140, 5, "168")

    # Never above the protocol's size, however long the children took.
    out = forecast.course_size(_exited(world, (200, 210, 220, 230, 240)), [world["rule"]], world["item"], COURSE)
    assert (out["basis"], out["size"]) == ("measured", Decimal(168))

    # Fewer than K_MIN finished: the protocol's size, until there is enough to go on.
    out = forecast.course_size(_exited(world, (100, 120, 140)), [world["rule"]], world["item"], COURSE)
    assert (out["basis"], out["size"], out["completed_cases"]) == ("protocol", Decimal(168), 3)


def test_a_programme_can_hold_the_course_at_the_protocol(world):
    commodity = world["item"].commodity
    commodity.course_definition = {"base_units_per_course": 168, "base_units_per_day": 2}
    commodity.save()
    world["rule"].cases = {**world["rule"].cases, "course_basis": "protocol"}

    out = forecast.course_size(_exited(world, (100, 120, 140, 150, 160)), [world["rule"]], world["item"], COURSE)

    assert (out["basis"], out["size"], out["setting"]) == ("protocol", Decimal(168), "protocol")
    assert (out["chosen"], out["low"], out["high"]) == ("high", "140", "168")


def test_the_plan_can_use_what_children_are_actually_given_instead_of_the_protocol_ration(world):
    commodity = world["item"].commodity
    commodity.course_definition = {"base_units_per_course": 120, "base_units_per_day": 2}
    commodity.save()
    world["rule"].cases = {**world["rule"].cases, "dose_basis": "delivered"}
    world["rule"].save()

    out = _run(world)

    assert out["basis"]["dose_setting"] == "delivered"
    assert out["basis"]["children_enrolled_before_visits"] is not None


def test_a_ration_taken_from_the_visits_lays_the_plan_at_what_children_are_given():
    anchor = date(2026, 9, 28)
    cases = [_visited(n, 8, 13, anchor=anchor) for n in range(5)]
    per_day = Decimal(forecast.delivered_ration(cases, Decimal(2))["per_day"])

    profile = forecast.delivery_profile(cases, anchor, Decimal(168), per_day, forecast.DELIVERED)

    assert (profile.week(0), profile.basis(0)) == (Decimal("1.6") * 7, "delivered")


def test_what_is_owed_says_how_much_of_it_the_horizon_lays_out(world):
    """ "Still owed" is the rest of every course; the next weeks' share of it is beside it (#2386)."""
    out = _run(world)

    committed = sum(Decimal(w["committed"]) for w in out["programme"]["weeks"])
    assert Decimal(out["programme"]["owed_in_horizon"]) == committed
    assert Decimal(out["programme"]["owed"]) == Decimal(112 + 136 + 140)  # child-a, child-d, child-f


def test_the_course_is_measured_from_completed_cases_once_there_are_enough(world):
    cases = [
        forecast.Case(
            key=(1, f"child-{n}"), opportunity_id=world["rule"].opportunity_id, supply_point_id=1,
            enrolled_on=TODAY, enrol_point_id=1, carry_over=False, last_seen=TODAY, outcome="recovered",
            received=Decimal(received), status="exited",
        )  # fmt: skip
        for n, received in enumerate((100, 120, 140, 150, 160))
    ]

    out = forecast.course_size(cases, [world["rule"]], world["item"], COURSE)
    assert (out["size"], out["basis"], out["completed_cases"], out["protocol_size"]) == (
        Decimal(140),
        "measured",
        5,
        None,
    )
    # No protocol: the caller's course is the high estimate, the measured one the low.
    assert (out["low"], out["high"], out["chosen"]) == ("140", "150", "low")


def test_a_protocol_on_the_commodity_sets_the_course_and_the_weekly_profile(world):
    commodity = world["item"].commodity
    commodity.course_definition = {"base_units_per_course": 120, "base_units_per_day": 2}
    commodity.save()

    out = _run(world)

    assert (out["basis"]["course"]["size"], out["basis"]["course"]["basis"]) == ("120", "protocol")
    assert (out["basis"]["profile"][3]["sachets"], out["basis"]["profile"][3]["basis"]) == ("14", "protocol")


def test_the_programmes_course_and_dose_choices_are_kept_and_checked():
    from connect_labs.supply_chain.stock.services.dispensing import validate_cases

    base = {
        "enrol": {"forms": [], "path": "form.enrol", "equals": "yes"},
        "outcome": {"path": "form.outcome", "open": ["on"], "exit": ["done"], "complete": ["done"]},
    }

    kept = validate_cases({**base, "course_basis": "protocol", "dose_basis": "delivered"})
    assert (kept["course_basis"], kept["dose_basis"]) == ("protocol", "delivered")
    assert "course_basis" not in validate_cases(base)
    with pytest.raises(ValueError, match="course_basis"):
        validate_cases({**base, "course_basis": "whatever"})


def test_the_forecast_page_says_which_course_it_uses_and_who_it_is_for():
    from pathlib import Path

    js = (
        Path(forecast.__file__).parents[3] / "workflow" / "templates" / "supply_stock_forecast_render.js"
    ).read_text()
    for words in (
        "estimate (",
        "children who finished so far",
        "the protocol",
        "enrolment came before the visit data begins",
        "not the definition of default",
        "Who this is for",
    ):
        assert words in js


# ---- course length: a low and a high estimate, one rule for which the plan uses (programme 10172) ----


def _case(world, n, received, outcome, status, carry_over=False):
    return forecast.Case(
        key=(1, f"child-{n}"), opportunity_id=world["rule"].opportunity_id, supply_point_id=1,
        enrolled_on=TODAY, enrol_point_id=1, carry_over=carry_over, last_seen=TODAY, outcome=outcome,
        received=Decimal(received), status=status,
    )  # fmt: skip


def _protocol_168(world):
    commodity = world["item"].commodity
    commodity.course_definition = {"base_units_per_course": 168, "base_units_per_day": 2}
    commodity.save()


def test_only_children_who_completed_treatment_set_the_low_estimate(world):
    _protocol_168(world)
    rule = world["rule"]
    rule.cases = {
        **rule.cases,
        "outcome": {**rule.cases["outcome"], "exit": ["recovered", "deceased", "defaulted"]},
    }
    # Five recovered at 40 each; ten defaults and deaths who took 3: they must not drag the low estimate down.
    cases = [_case(world, n, 40, "recovered", "exited") for n in range(5)]
    cases += [_case(world, 10 + n, 3, "defaulted" if n % 2 else "deceased", "exited") for n in range(10)]

    out = forecast.course_size(cases, [rule], world["item"], None)

    assert out["low"] == "40"
    assert out["completed_cases"] == 5


def test_few_finished_children_leave_the_plan_on_the_high_estimate_and_both_are_shown(world):
    """The exited children so far are the fastest recoveries: a floor, not an expected course."""
    _protocol_168(world)
    # 25 recovered at 40 sachets, 186 still in treatment: the Sophie Feintuch / programme 10172 shape.
    cases = [_case(world, n, 40, "recovered", "exited") for n in range(25)]
    cases += [_case(world, 100 + n, 20, "enrolled", "open") for n in range(186)]

    out = forecast.course_size(cases, [world["rule"]], world["item"], None)

    assert (out["low"], out["high"]) == ("40", "168")
    assert (out["chosen"], out["size"], out["basis"]) == ("high", Decimal(168), "protocol")
    assert "25 of the 211 children enrolled since the visits began" in out["reason"]


def test_the_low_estimate_leads_once_at_least_half_the_enrolled_children_have_finished(world):
    _protocol_168(world)
    cases = [_case(world, n, 120, "recovered", "exited") for n in range(6)]
    cases += [_case(world, 100 + n, 20, "enrolled", "open") for n in range(6)]

    out = forecast.course_size(cases, [world["rule"]], world["item"], None)

    assert (out["chosen"], out["size"], out["basis"]) == ("low", Decimal(120), "measured")

    # One fewer finisher than half: back to the high estimate.
    cases.append(_case(world, 300, 20, "enrolled", "open"))
    assert forecast.course_size(cases, [world["rule"]], world["item"], None)["chosen"] == "high"


def test_the_programme_can_force_either_estimate(world):
    _protocol_168(world)
    cases = [_case(world, n, 40, "recovered", "exited") for n in range(5)]
    cases += [_case(world, 100 + n, 20, "enrolled", "open") for n in range(50)]
    rule = world["rule"]

    rule.cases = {**rule.cases, "course_basis": "expected"}
    assert forecast.course_size(cases, [rule], world["item"], None)["size"] == Decimal(40)

    rule.cases = {**rule.cases, "course_basis": "protocol"}
    assert forecast.course_size(cases, [rule], world["item"], None)["size"] == Decimal(168)


def test_every_page_uses_the_chosen_course(world):
    """Forecast, Plan and break-even read one figure, from forecast.course_size."""
    from connect_labs.supply_chain.plan import service as plan

    _protocol_168(world)
    out = _run(world)
    assert out["basis"]["course"]["chosen"] == "high"

    picture = plan.compute(PROGRAM, world["item"], on_date=TODAY, course_size=COURSE)
    assert picture["break_even"]["course"] == Decimal(out["basis"]["course"]["size"]) == Decimal(168)
    assert picture["break_even"]["course_chosen"] == "high"
    assert picture["break_even"]["course_low"] is None  # nobody has finished yet


# ---- one answer to "who is running out" ----


def test_a_worker_runs_out_on_the_children_they_are_treating_not_on_children_yet_to_enrol(world):
    out = _run(world)
    acacia = _worker(out, "worker-acacia")

    # Caseload only: committed to open children against 72 held. The enrolment projection is kept apart.
    committed = [Decimal(week["committed"]) for week in acacia["weeks"]]
    assert acacia["run_out"]["method"] == "children"
    assert acacia["run_out"]["children"] == acacia["open_cases"]
    assert (
        acacia["runs_dry_on"]
        == acacia["run_out"]["date"]
        == forecast._iso(forecast.runs_dry(Decimal(72), committed, date.fromisoformat(out["anchor"])))
    )
    assert acacia["runs_dry_with_enrolments_on"] is not None


def test_a_worker_with_no_children_on_record_runs_out_at_their_recent_pace_and_says_so(world):
    out = forecast.worker_run_out("pace", Decimal(60), [], TODAY, 0, Decimal(12), 8)
    assert out["method"] == "pace"
    assert out["date"] == (TODAY + timedelta(days=12)).isoformat()
    assert out["days"] == 12

    assert forecast.worker_run_out("pace", Decimal(0), [], TODAY, 0, None, 8)["date"] == TODAY.isoformat()
    assert forecast.worker_run_out("cases", None, [Decimal(5)], TODAY, 3, None, 8)["date"] is None
    beyond = forecast.worker_run_out("cases", Decimal(500), [Decimal(5)] * 8, TODAY, 3, None, 8)
    assert (beyond["date"], beyond["beyond_horizon"]) == (None, True)


def test_forecast_plan_and_stock_review_give_the_same_run_out_date_for_the_same_worker(world):
    """Plan and the Stock review once disagreed for one worker (31 Oct vs 12 Nov); now all three read run_out."""
    import json
    from pathlib import Path

    from connect_labs.supply_chain.plan import service as plan

    # A saved plan with its own enrolment rate used to move the Plan's date and not the review's.
    from connect_labs.supply_chain.plan.models import StockPlan

    StockPlan.objects.create(program_id=PROGRAM, item=world["item"], enrolment_per_flw_per_week=Decimal(5))

    forecast_page = _run(world)  # what the Forecast page and the Stock review's forecast source read
    picture = plan.compute(PROGRAM, world["item"], on_date=TODAY, course_size=COURSE)

    for name in ("worker-acacia", "worker-baobab"):
        forecast_date = _worker(forecast_page, name)["runs_dry_on"]
        plan_date = next(r for r in picture["issue"] if r["name"] == name)["runs_dry_on"]
        plan_forecast_date = _worker(picture["forecast"], name)["runs_dry_on"]
        assert forecast_date == plan_date == plan_forecast_date

    # Stock review: its JS reads run_out and nothing else for a worker's date.
    js = (Path(forecast.__file__).parents[3] / "workflow" / "templates" / "supply_stock_review_render.js").read_text()
    assert "f.run_out" in js
    assert "f.runs_dry_on" not in js
    assert json.loads(json.dumps(_worker(forecast_page, "worker-acacia")["run_out"]))["method"] == "children"
