"""What we believe each worker holds, and every store above them (design 2026-09-28 §5).

THIS REPOSITORY IS PUBLIC. Every name and figure here is invented.

The world: a central store feeds a partner store, which feeds two workers.
Worker A dispensed 100 sachets net (one visit rejected and reversed), 20 of
them on a visit still pending and 20 estimated from a protocol, and last
counted 190 against a ledger of 200. Worker B has dispensed for 16 days only.

The world's dispensing is spread over 50 days, so the tests about its figures
name a 90-day window; the default -- a worker's last 14 days -- has its
own tests at the end.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from canopy_sdk.testing.built_once import built_once
from django.db import connection
from django.test.utils import CaptureQueriesContext

from connect_labs.labs.access.scopes import SYSTEM
from connect_labs.supply_chain.data_access import SupplyDataAccess
from connect_labs.supply_chain.models import Commodity, Item, Movement, StockCount, SupplyPoint, WorkerVisit
from connect_labs.supply_chain.operations import call_operation
from connect_labs.supply_chain.stock.services import belief, posting, resupply
from connect_labs.supply_chain.stock.services.visit_reader import outcome_key
from connect_labs.supply_chain.values import Quantity

pytestmark = pytest.mark.django_db

PROGRAM = 10517
OPP = 10517
TODAY = date(2026, 9, 28)


def ago(days):
    return TODAY - timedelta(days=days)


@built_once
def item():
    commodity = Commodity.objects.create(
        scope_key=f"prog:{PROGRAM}",
        slug="rutf",
        name="RUTF",
        base_unit="sachet",
        pack_unit="carton",
        base_per_pack=150,
    )
    Item.objects.create(
        scope_key=f"prog:{PROGRAM}",
        sku="rutf",
        name="RUTF",
        commodity=commodity,
        base_unit="sachet",
        pack_unit="carton",
        base_per_pack=150,
    )
    return Item.objects.select_related("commodity").get(sku="rutf")


def point(slug, kind, parent=None, **extra):
    return SupplyPoint.objects.create(
        program_id=PROGRAM, slug=slug, name=slug, kind=kind, parent=parent, source="we_recorded", **extra
    )


def move(item, kind, sachets, on, frm=None, to=None):
    return Movement.objects.create(
        program_id=PROGRAM,
        opportunity_id=OPP,
        kind=kind,
        occurred_on=on,
        from_supply_point=frm,
        to_supply_point=to,
        item=item,
        commodity=item.commodity,
        quantity=Decimal(sachets),
        quantity_unit="sachet",
        source="we_recorded",
    )


def dispense(item, worker, sachets, on, visit_id, status="approved", estimated=False):
    movement = posting.post_visit_consumption(
        program_id=PROGRAM,
        opportunity_id=OPP,
        point=worker,
        item=item,
        quantity=Decimal(sachets),
        unit="sachet",
        occurred_on=on,
        visit_id=visit_id,
        estimated=estimated,
    )
    WorkerVisit.objects.create(
        program_id=PROGRAM,
        opportunity_id=OPP,
        visit_id=visit_id,
        supply_point=worker,
        visit_date=on,
        status=status,
        outcomes={outcome_key(item.pk): "dispensed"},
    )
    return movement


def count(item, pt, kind, on, sachets):
    return StockCount.objects.create(
        program_id=PROGRAM,
        supply_point=pt,
        item=item,
        commodity=item.commodity,
        kind=kind,
        counted_on=on,
        quantity=Decimal(sachets),
        quantity_unit="sachet",
        source="commcare_form",
    )


@built_once
def world(item):
    central = point("central", "central_store", min_months_of_stock=Decimal("2"), max_months_of_stock=Decimal("6"))
    partner = point(
        "partner", "regional_store", parent=central, min_months_of_stock=Decimal("1"), max_months_of_stock=Decimal("3")
    )
    a = point(
        "worker-a",
        "user_held",
        parent=partner,
        opportunity_id=OPP,
        connect_username="worker-a",
        min_months_of_stock=Decimal("4"),
        max_months_of_stock=Decimal("8"),
    )
    b = point("worker-b", "user_held", parent=partner, opportunity_id=OPP, connect_username="worker-b")
    move(item, "receipt", 1000, ago(80), to=central)
    move(item, "transfer", 600, ago(70), frm=central, to=partner)
    move(item, "distribution", 300, ago(60), frm=partner, to=a)
    move(item, "distribution", 100, ago(60), frm=partner, to=b)
    dispense(item, a, 30, ago(50), "v1")
    dispense(item, a, 30, ago(40), "v2")
    dispense(item, a, 20, ago(30), "v3", status="pending")
    dispense(item, a, 20, ago(20), "v4", estimated=True)
    rejected = dispense(item, a, 20, ago(10), "v5", status="rejected")
    posting.post_visit_reversal(rejected, reason="visit rejected")
    dispense(item, b, 10, ago(15), "v6")
    WorkerVisit.objects.create(
        program_id=PROGRAM,
        opportunity_id=OPP,
        visit_id="v7",
        supply_point=a,
        visit_date=ago(3),
        status="pending",
        outcomes={outcome_key(item.pk): "no_answer"},
    )
    count(item, a, "self_reported", ago(5), 190)
    return {"central": central, "partner": partner, "a": a, "b": b}


def test_a_worker_who_handed_their_stock_back_is_not_running_out(item, world):
    def a(on_date=TODAY):
        return belief.worker_beliefs(PROGRAM, item, on_date=on_date, window_days=90)[0]

    assert a().status == "below_min"
    move(item, "return", 195, ago(4), frm=world["a"], to=world["partner"])
    done = a()
    assert (done.returned, done.on_hand, done.status) == (sachets(195), sachets(5), "unknown")
    assert "handed stock back" in done.amc.reasons[0]
    assert (done.handed_back_on, belief.wire(done)["handed_back_on"]) == (ago(4), ago(4).isoformat())
    assert a(on_date=ago(5)).status == "below_min"  # the day before, they were still working

    # Everything back leaves nothing on hand, which is still not a stock-out.
    move(item, "return", 5, ago(3), frm=world["a"], to=world["partner"])
    assert (a().on_hand, a().status) == (sachets(0), "unknown")

    # Stocked again: their pace counts once more.
    move(item, "distribution", 10, ago(1), frm=world["partner"], to=world["a"])
    assert (a().status, a().handed_back_on) == ("below_min", None)


def sachets(n):
    return Quantity(Decimal(n), "sachet")


def test_a_workers_figures(item, world):
    a, b = belief.worker_beliefs(PROGRAM, item, on_date=TODAY, window_days=90)

    assert a.point.pk == world["a"].pk
    assert (a.issued, a.dispensed, a.unapproved, a.estimated) == (sachets(300), sachets(100), sachets(20), sachets(20))
    assert (a.on_hand, a.reported, a.reported_on, a.days_since_checked) == (sachets(200), sachets(190), ago(5), 5)
    assert (a.ledger_on_count_day, a.variance) == (sachets(200), sachets(-10))
    assert a.no_answer_visits == 1
    assert a.amc == Quantity(Decimal("58.8235"), "sachet")
    assert a.status == "below_min"
    assert a.unmatched_receipts == []
    assert b.on_hand == sachets(90)
    # 16 days of dispensing is enough for a rate (MINIMUM_WINDOW_DAYS is 7): 10 sachets over 16 days.
    assert b.amc == Quantity(Decimal("18.7500"), "sachet") and b.rate_days == 16
    assert b.status != "unknown"
    assert (b.reported, b.variance, b.days_since_checked) == (None, None, None)


def test_variance_is_against_the_ledger_on_the_count_day_not_today(item, world):
    """Stock that arrived after the count is not a discrepancy in the count."""
    move(item, "distribution", 50, ago(2), frm=world["partner"], to=world["a"])

    a = belief.point_belief(PROGRAM, world["a"], item, on_date=TODAY)

    assert a.on_hand == sachets(250)
    assert a.ledger_on_count_day == sachets(200)
    assert a.variance == sachets(-10)  # reported - ledger on the count day


def test_a_movement_on_the_count_day_is_in_the_ledger_it_is_compared_with(item, world):
    move(item, "distribution", 50, ago(5), frm=world["partner"], to=world["a"])

    a = belief.point_belief(PROGRAM, world["a"], item, on_date=TODAY)

    assert (a.ledger_on_count_day, a.variance) == (sachets(250), sachets(-60))


def test_a_reported_receipt_is_never_the_last_count(item, world):
    count(item, world["a"], "reported_receipt", ago(1), 999)

    a = belief.point_belief(PROGRAM, world["a"], item, on_date=TODAY)

    assert (a.reported, a.reported_on, a.reported_kind) == (sachets(190), ago(5), "self_reported")


def test_every_points_cover_is_the_resupply_plans(item, world):
    found = belief.beliefs_for(PROGRAM, item, list(world.values()), on_date=TODAY)
    for name, pt in world.items():
        plan = resupply.plan(PROGRAM, pt, item=item, as_of=TODAY)
        mine = found[pt.pk]
        assert (mine.on_hand, mine.amc, mine.months_of_stock, mine.days_to_stockout, mine.status) == (
            plan["on_hand"],
            plan["amc"],
            plan["months_of_stock"],
            plan["days_to_stockout"],
            plan["status"],
        ), name


def test_on_a_past_day_cover_is_still_the_resupply_plans(item, world):
    """Neither may know, on a past day, about dispensing that had not happened yet."""
    for day in (ago(65), ago(55), ago(35)):
        found = belief.beliefs_for(PROGRAM, item, list(world.values()), on_date=day)
        for name, pt in world.items():
            plan = resupply.plan(PROGRAM, pt, item=item, as_of=day)
            mine = found[pt.pk]
            # An empty point is 0 sachets here and 0 in the plan's pack unit: the same nothing.
            empty = mine.on_hand.amount == 0 and plan["on_hand"].amount == 0
            assert empty or mine.on_hand == plan["on_hand"], (name, day)
            assert (mine.amc, mine.status) == (plan["amc"], plan["status"]), (name, day)


def test_a_stores_subtree_is_its_own_stock_plus_its_childrens(item, world):
    (central,) = belief.network_tree(PROGRAM, item, on_date=TODAY)
    (partner,) = central.children

    assert partner.on_hand == sachets(200)
    assert partner.subtree["on_hand"] == sachets(490)
    assert central.subtree["on_hand"] == sachets(890)
    assert partner.subtree["dispensed"] == sachets(110)
    assert (partner.subtree["unapproved"], partner.subtree["estimated"]) == (sachets(20), sachets(20))
    assert partner.subtree["no_answer_visits"] == 1
    assert sorted(c.point.slug for c in partner.children) == ["worker-a", "worker-b"]


def test_a_store_shows_what_came_in_from_outside_once_never_a_hop_summed_issued(item, world):
    """1000 sachets came into the network. Central -> partner -> workers moves them
    twice more, and a store level must still say 1000, never 2000."""
    (central,) = belief.network_tree(PROGRAM, item, on_date=TODAY)
    (partner,) = central.children

    assert central.subtree["received_from_outside"] == sachets(1000)
    assert partner.subtree["received_from_outside"] == sachets(600)
    assert "issued" not in central.subtree and "issued" not in partner.subtree
    # `issued` stays a per-point figure: what arrived at that one point.
    assert (central.issued, partner.issued) == (sachets(1000), sachets(600))

    da = SupplyDataAccess(program_id=PROGRAM, caller=SYSTEM)
    wired = call_operation("network_tree", da, {"item_id": item.pk, "as_of": TODAY.isoformat()})["roots"][0]
    assert wired["subtree"]["received_from_outside"] == {"amount": "1000", "unit": "sachet"}
    assert "issued" not in wired["subtree"]


def test_subtree_cover_is_recomputed_from_its_workers_paces_not_summed(item, world):
    """Cover is the subtree's stock over the sum of its workers' own paces -- never cover summed.

    With a window named, each worker's pace is over that window: A's 100 sachets over
    the 51 days since its first visit, B's 10 over its 16.
    """
    (central,) = belief.network_tree(PROGRAM, item, on_date=TODAY, window_days=90)
    (partner,) = central.children

    a, b = Decimal("58.8235"), Decimal("18.7500")
    assert partner.subtree["amc"] == Quantity(a + b, "sachet")
    assert partner.subtree["months_of_stock"] == Decimal("490") / (a + b)
    assert partner.subtree["days_to_stockout"] == Decimal("490") / (a + b) * 30


def test_a_stores_cover_uses_its_workers_own_14_day_paces_added(item, world):
    """#2375: the store's cover agrees with the Stock review's "each worker's last 14 days, added".

    By default a store's own window is 90 days, but its subtree is paced on what
    its workers give out now: A 14 sachets in the last 14 days (30 a month), B 28
    (60 a month). Not the 90-day consumption below it, which a 90-day store window
    would give.
    """
    dispense(item, world["a"], 14, ago(2), "v8")
    dispense(item, world["b"], 28, ago(3), "v9")

    (central,) = belief.network_tree(PROGRAM, item, on_date=TODAY)
    (partner,) = central.children

    assert partner.subtree["amc"] == Quantity(Decimal("90.0000"), "sachet")
    assert partner.subtree["months_of_stock"] == Decimal("448") / Decimal("90.0000")
    # What the figure rests on, so a page can say it.
    assert partner.subtree["pace"] == "workers_added"
    assert partner.subtree["amc_window_days"] == 14
    assert (partner.subtree["paced_workers"], partner.subtree["unpaced_workers"]) == (2, 0)
    # The same rule at every level: central's subtree has the same two workers.
    assert central.subtree["amc"] == Quantity(Decimal("90.0000"), "sachet")


def test_a_worker_with_no_pace_yet_adds_nothing_and_is_counted_as_unpaced(item, world):
    dispense(item, world["b"], 28, ago(3), "v9")  # A has given nothing in 14 days

    (central,) = belief.network_tree(PROGRAM, item, on_date=TODAY)
    (partner,) = central.children

    assert partner.subtree["amc"] == Quantity(Decimal("60.0000"), "sachet")
    assert (partner.subtree["paced_workers"], partner.subtree["unpaced_workers"]) == (1, 1)


def test_a_subtree_whose_workers_have_no_pace_has_no_cover(item, world):
    (central,) = belief.network_tree(PROGRAM, item, on_date=TODAY)
    (partner,) = central.children

    assert partner.subtree["amc"].reasons
    assert partner.subtree["status"] == "unknown"
    assert partner.subtree["pace"] == "workers_added"


def test_a_store_with_no_workers_below_keeps_its_90_day_window(item):
    """A store over a dispensing facility and no worker: the store window still decides."""
    store = point("district", "regional_store", min_months_of_stock=Decimal("1"), max_months_of_stock=Decimal("3"))
    clinic = point("clinic", "facility", parent=store)
    move(item, "receipt", 900, ago(80), to=clinic)
    move(item, "consumption", 90, ago(60), frm=clinic)

    (root,) = belief.network_tree(PROGRAM, item, on_date=TODAY)

    assert root.subtree["pace"] == "window"
    assert root.subtree["amc_window_days"] == 90
    assert root.subtree["amc"] == Quantity(Decimal("44.2623"), "sachet")  # 90 over the 61 days since


def test_workers_below_their_minimum_are_counted_up_the_tree(item, world):
    (central,) = belief.network_tree(PROGRAM, item, on_date=TODAY, window_days=90)
    (partner,) = central.children
    assert (partner.workers, partner.workers_below_min) == (2, 1)
    assert (central.workers, central.workers_below_min) == (2, 1)


def test_one_below_minimum_headline_from_beliefs_or_wire_rows(item, world):
    """#2344: one count, one wording, whatever a screen holds -- Beliefs, or the rows an operation returns."""
    beliefs = belief.worker_beliefs(PROGRAM, item, on_date=TODAY, window_days=90)
    statuses = sorted(b.status for b in beliefs)
    expected = sum(1 for s in statuses if s in ("stockout", "below_min", "negative"))

    assert belief.workers_below_minimum(beliefs) == {
        "below": expected,
        "workers": 2,
        "line": f"{expected} of 2 workers below minimum at their own 14-day pace",
    }
    rows = [
        {"kind": "user_held", "status": "below_min"},
        {"kind": "user_held", "status": "stockout"},
        {"kind": "user_held", "status": "ok"},
        {"kind": "central_store", "status": "stockout"},  # a store is not a worker
    ]
    assert belief.workers_below_minimum(rows)["line"] == "2 of 3 workers below minimum at their own 14-day pace"
    assert belief.below_minimum_line(0, 1) == "0 of 1 worker below minimum at their own 14-day pace"


def test_the_tree_carries_the_headline_on_every_store_with_workers(item, world):
    da = SupplyDataAccess(program_id=PROGRAM, caller=SYSTEM)
    tree = call_operation("network_tree", da, {"item_id": item.pk, "as_of": TODAY.isoformat(), "window_days": 90})

    (central,) = tree["roots"]
    (partner,) = central["children"]
    assert partner["below_minimum_line"] == "1 of 2 workers below minimum at their own 14-day pace"
    assert central["below_minimum_line"] == partner["below_minimum_line"]
    assert partner["children"][0]["below_minimum_line"] is None  # a worker has no workers below it


def test_a_parent_loop_is_still_shown_rather_than_dropped(item, world):
    loop_a = point("loop-a", "facility")
    loop_b = point("loop-b", "facility", parent=loop_a)
    SupplyPoint.objects.filter(pk=loop_a.pk).update(parent=loop_b)

    roots = belief.network_tree(PROGRAM, item, on_date=TODAY)

    def slugs(nodes):
        for node in nodes:
            yield node.point.slug
            yield from slugs(node.children)

    shown = list(slugs(roots))
    assert {"loop-a", "loop-b"} <= set(shown)
    assert len(shown) == len(set(shown))


def test_as_of_reproduces_a_past_day(item, world):
    a = belief.point_belief(PROGRAM, world["a"], item, on_date=ago(35))
    assert (a.on_hand, a.dispensed, a.reported, a.no_answer_visits) == (sachets(240), sachets(60), None, 0)
    assert (a.unapproved, a.estimated) == (sachets(0), sachets(0))


def _add_workers(item, world, start, n):
    for i in range(start, start + n):
        w = point(
            f"worker-extra-{i}",
            "user_held",
            parent=world["partner"],
            opportunity_id=OPP,
            connect_username=f"worker-extra-{i}",
        )
        move(item, "distribution", 50, ago(40), frm=world["partner"], to=w)
        dispense(item, w, 5, ago(30), f"extra-{i}", status="pending" if i % 2 else "approved")
        count(item, w, "self_reported", ago(2), 45)
        count(item, w, "reported_receipt", ago(20), 50)


def test_the_query_count_does_not_grow_with_the_workers(item, world):
    _add_workers(item, world, 0, 1)
    with CaptureQueriesContext(connection) as three:
        assert len(belief.worker_beliefs(PROGRAM, item, on_date=TODAY)) == 3
    _add_workers(item, world, 1, 27)
    with CaptureQueriesContext(connection) as thirty:
        rows = belief.worker_beliefs(PROGRAM, item, on_date=TODAY)

    assert len(rows) == 30
    assert len(thirty.captured_queries) == len(three.captured_queries)


def test_the_tree_query_count_does_not_grow_with_the_workers(item, world):
    _add_workers(item, world, 0, 1)
    with CaptureQueriesContext(connection) as three:
        belief.network_tree(PROGRAM, item, on_date=TODAY)
    _add_workers(item, world, 1, 27)
    with CaptureQueriesContext(connection) as thirty:
        (central,) = belief.network_tree(PROGRAM, item, on_date=TODAY)

    assert central.workers == 30
    assert len(thirty.captured_queries) == len(three.captured_queries)


def test_a_reported_receipt_with_no_distribution_is_a_fact_on_the_workers_row(item, world):
    for day, quantity in ((ago(58), "300"), (ago(3), "100")):
        count(item, world["a"], "reported_receipt", day, quantity)

    a = belief.point_belief(PROGRAM, world["a"], item, on_date=TODAY)

    assert a.unmatched_receipts == [
        {
            "reported_on": ago(3).isoformat(),
            "quantity": {"amount": "100", "unit": "sachet"},
            "form_submission_id": "",
            "recorded_from": ago(17).isoformat(),
            "recorded_to": ago(0).isoformat(),
        }
    ]
    assert belief.unmatched_receipts(PROGRAM, world["a"], item, on_date=TODAY) == a.unmatched_receipts


def test_a_reversal_is_not_a_recorded_arrival(item, world):
    """The rejected visit's sachets went back into the bag; nobody delivered them."""
    count(item, world["a"], "reported_receipt", ago(10), "20")

    a = belief.point_belief(PROGRAM, world["a"], item, on_date=TODAY)

    assert [r["reported_on"] for r in a.unmatched_receipts] == [ago(10).isoformat()]
    assert a.issued == sachets(300)


def test_an_unmatched_receipt_after_the_as_of_day_is_not_known_yet(item, world):
    count(item, world["a"], "reported_receipt", ago(3), "100")

    assert belief.point_belief(PROGRAM, world["a"], item, on_date=ago(4)).unmatched_receipts == []


def test_the_operations_put_it_on_the_wire(item, world):
    da = SupplyDataAccess(program_id=PROGRAM, caller=SYSTEM)

    window = {"item_id": item.pk, "as_of": TODAY.isoformat(), "window_days": 90}
    workers = call_operation("worker_stock", da, window)
    tree = call_operation("network_tree", da, window)

    first = workers["workers"][0]
    assert (workers["unit"], workers["as_of"]) == ("sachet", TODAY.isoformat())
    assert first["on_hand"] == {"amount": "200", "unit": "sachet"}
    assert first["unapproved"] == {"amount": "20", "unit": "sachet"}
    assert first["reported_on"] == ago(5).isoformat()
    assert first["variance_reported_minus_ledger"] == {"amount": "-10", "unit": "sachet"}
    assert first["ledger_on_count_day"] == {"amount": "200", "unit": "sachet"}
    assert first["months_of_stock"] == "3.40"
    assert first["unmatched_receipts"] == []
    assert first["subtree"] is None
    assert tree["roots"][0]["subtree"]["on_hand"] == {"amount": "890", "unit": "sachet"}
    assert tree["roots"][0]["subtree"]["status"] == "overstocked"
    assert tree["roots"][0]["children"][0]["workers_below_min"] == 1


def test_worker_stock_narrows_to_one_opportunity(item, world):
    other = point("worker-c", "user_held", parent=world["partner"], opportunity_id=OPP + 1, connect_username="c")
    da = SupplyDataAccess(program_id=PROGRAM, caller=SYSTEM)

    found = call_operation("worker_stock", da, {"item_id": item.pk, "opportunity_id": OPP})

    assert other.pk not in {row["supply_point_id"] for row in found["workers"]}
    assert len(found["workers"]) == 2


def test_the_chain_summarys_network_balance_nets_a_reversal_with_its_visit(item, world):
    """summary._network_balance reads inbound movements of every kind. A reversal
    is one, and it must only undo its visit's consumption -- never add stock."""
    from connect_labs.supply_chain.summary import _network_balance

    points = SupplyPoint.objects.filter(program_id=PROGRAM)
    moves = Movement.objects.for_program(PROGRAM).filter(item=item)

    # 1000 received; 110 dispensed and standing; the rejected visit's 20 out and back in.
    assert _network_balance(moves, points) == {"sachet": Decimal("890")}


def test_the_grouped_count_day_ledger_is_stock_on_hands_own(item, world):
    """belief's grouped figure and soh.stock_on_hand -- which the checks feed reads --
    are one definition: the ledger at the end of the count day, and reported minus it."""
    from connect_labs.supply_chain.stock.services import soh

    move(item, "distribution", 50, ago(2), frm=world["partner"], to=world["a"])
    count(item, world["partner"], "physical_count", ago(40), 180)
    move(item, "transfer", 30, ago(40), frm=world["central"], to=world["partner"])

    found = belief.beliefs_for(PROGRAM, item, list(world.values()), on_date=TODAY)
    for name, pt in world.items():
        mine, theirs = found[pt.pk], soh.stock_on_hand(PROGRAM, pt, item=item, unit="sachet", on_date=TODAY)
        assert (mine.ledger_on_count_day, mine.variance) == (theirs["ledger_on_count_day"], theirs["variance"]), name
    assert found[world["a"].pk].variance == sachets(-10)


def test_a_worker_is_paced_on_the_last_14_days_of_dispensing_by_default(item, world):
    """One pace per worker on every page and in every operation (#2342).

    Worker B's 10 sachets, 15 days ago, are outside the last 14 days; a
    dispense 3 days ago is inside it, averaged over the whole window.
    """
    dispense(item, world["b"], 28, ago(3), "v8")

    b = belief.point_belief(PROGRAM, world["b"], item, on_date=TODAY)

    assert (b.rate_window_days, b.rate_days) == (14, 14)
    assert b.amc == Quantity(Decimal("60.0000"), "sachet")  # 28 over 14 days, a month of 30
    plan = resupply.plan(PROGRAM, world["b"], item=item, as_of=TODAY)
    assert (plan["amc"], plan["amc_window_days"]) == (b.amc, 14)


def test_a_store_releasing_stock_is_paced_on_90_days(item, world):
    """A store's demand is lumpy -- a monthly collection -- so its rate looks back 90 days."""
    central = belief.point_belief(PROGRAM, world["central"], item, on_date=TODAY)

    assert (central.amc_basis, central.rate_window_days, central.rate_days) == (resupply.RELEASES, 90, 71)
    # 600 released 70 days ago, over the 71 days since: inside 90 days, so still a rate.
    assert central.amc == Quantity(Decimal("253.5211"), "sachet")


def test_the_wire_says_the_window(item, world):
    da = SupplyDataAccess(program_id=PROGRAM, caller=SYSTEM)
    dispense(item, world["b"], 28, ago(3), "v8")

    workers = call_operation("worker_stock", da, {"item_id": item.pk, "as_of": TODAY.isoformat()})["workers"]

    assert {w["name"]: w["rate_window_days"] for w in workers} == {"worker-a": 14, "worker-b": 14}


def test_a_worker_who_ran_out_weeks_ago_is_out_not_unknown(item, world):
    """Nothing given out in 14 days because there was nothing to give is a stock-out."""
    move(item, "transfer", 90, ago(40), frm=world["b"], to=world["partner"])

    b = belief.point_belief(PROGRAM, world["b"], item, on_date=TODAY)

    assert b.on_hand == sachets(0)
    assert b.status == "stockout"


def test_a_stores_cover_says_what_it_is_paced_on():
    from connect_labs.supply_chain.templatetags.supply_chain_extras import subtree_pace_text

    added = {
        "pace": "workers_added",
        "amc_window_days": 14,
        "amc": {"amount": "9330", "unit": "sachet"},
        "unpaced_workers": 1,
    }
    assert (
        subtree_pace_text(added)
        == "at its workers' own 14-day paces, added (311 sachets a day); 1 worker with no pace yet"
    )
    assert subtree_pace_text({"pace": "window", "amc_window_days": 90}) == "at the last 90 days' consumption below it"
    assert subtree_pace_text(None) == ""


def test_every_screen_says_the_window_a_pace_is_over():
    from connect_labs.supply_chain.templatetags.supply_chain_extras import pace_line, pace_window

    rate = {"amount": "60", "unit": "sachet"}
    assert pace_window({"amc": rate, "rate_window_days": 14, "rate_days": 14}) == "last 14 days"
    # Demand that began inside the window rests on fewer days, and says so.
    assert pace_window({"amc": rate, "amc_window_days": 14, "rate_days": 9}) == "last 9 days"
    assert pace_window({"amc": {"unconfirmed": ["no rate"]}, "rate_window_days": 14}) == ""
    assert pace_line({"amc": rate, "rate_window_days": 14, "rate_days": 14}) == "2 sachets a day · last 14 days"
