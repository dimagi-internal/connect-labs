"""What we believe each worker holds -- and every store above them (design 2026-09-28 §5).

`resupply.plan` reads one point at a time: fine for thirty stores, wrong for
six hundred workers. This computes the same figures for a whole
set of points in a fixed number of grouped queries -- one pass per figure,
grouped by point and unit -- and then does the arithmetic in Python through
the SAME rules (`resupply.rate_from`, `resupply.cover`, `soh._variance`), so
the Workers page and a single point's resupply plan cannot disagree.

Per point, in the item's single unit:

  issued        receipts, issues, transfers, distributions and returns in
  dispensed     consumption out, net of reversals
    unapproved  of which on visits whose status is not (yet) approved
    estimated   of which from protocol lines -- both shown, never netted
  returned      stock handed back (or on) as a return
  on hand       the ledger balance
  reported      the latest on-hand count (never a reported receipt) and its day
  variance      reported MINUS the ledger ON THE COUNT DAY (the grouped form
                of soh.stock_on_hand's own figure; a parity test pins them) -- the sign
                `stock_on_hand` has always used, so a negative variance means
                fewer counted than the ledger says. Against the count day, not
                today: stock that arrived after the count is not a discrepancy
                in it.
  cover         months of stock, days to stock-out, status against the band
  unmatched receipts
                receipts the worker reported with no delivery recorded into
                the point around that day -- a fact on the row, never a rank

Stores carry the same figures summed over their subtree, except that what
came in is `received_from_outside` (each unit once), never a hop-summed
`issued`, which stays a per-point figure. Counts sum up the hierarchy;
cover is recomputed at each level and never summed -- two workers at one
month each are not a store at two months. The rate it is recomputed from is
the SUM of the paces of the points below that give stock out, each over its
own window (a worker's last 14 days): one pace per worker on every page, so
a store's cover agrees with the Stock review's "each worker's last 14 days,
added" (#2375, owner's call 2026-10-12). Only a store with no worker below it
is paced on the subtree's consumption over its own 90-day window.

A reversal (a rejected visit's consumption put back) is a `consumption` INTO
the worker. It restores the balance and cancels the dispensing; it is never
an arrival, so it is not in `issued` and never matches a reported receipt.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Exists, F, Max, Min, OuterRef, Q, Sum

from connect_labs.supply_chain import records
from connect_labs.supply_chain.models import Movement, StockCount, SupplyPoint, WorkerVisit
from connect_labs.supply_chain.stock.services import ledger, resupply, soh
from connect_labs.supply_chain.stock.services.network import _latest_counts
from connect_labs.supply_chain.stock.services.visit_reader import APPROVED_STATUSES, outcome_key
from connect_labs.supply_chain.values import Quantity, unconfirmed

ZERO = Decimal("0")
# What arrives at a point: stock somebody sent or brought. Not `consumption`
# (a reversal is consumption back in) and not `adjustment` (a correction).
ISSUE_KINDS = ("receipt", "issue", "transfer", "distribution", "return")
# Statuses that count a worker as under their minimum.
BELOW = ("stockout", "below_min", "negative")


def is_below_minimum(status) -> bool:
    """Whether a point's status (`resupply.cover`) puts it under its own minimum: out, below it, or negative."""
    return status in BELOW


def below_minimum_line(below: int, workers: int) -> str:
    """THE headline for workers in trouble, worded once for every screen (#2344).

    "16 of 20 workers below minimum at their own 14-day pace": each worker's
    cover against the minimum set on them, at their own pace over their last
    14 days (`resupply.window_for`). Every supply screen prints this string as
    the server made it, so the count and its words cannot drift apart. Other
    counts on those screens are named for what they are ("blockers", "open
    checks"), never "in trouble".
    """
    noun = "worker" if workers == 1 else "workers"
    return f"{below} of {workers} {noun} below minimum at their own {resupply.WORKER_WINDOW_DAYS}-day pace"


def workers_below_minimum(rows) -> dict:
    """{below, workers, line} over field workers -- the one count every screen shows.

    `rows` may be Beliefs or wire rows (worker_stock, network_stock, network
    tree): anything with a kind (or a point) and a status. Stores are not workers
    and are left out; a row with no kind is taken to be a worker (worker_stock
    rows are all workers).
    """
    workers = below = 0
    for row in rows:
        if isinstance(row, Belief):
            kind, status = row.point.kind, row.status
        else:
            kind, status = row.get("kind", "user_held"), row.get("status")
        if kind != "user_held":
            continue
        workers += 1
        below += int(is_below_minimum(status))
    return {"below": below, "workers": workers, "line": below_minimum_line(below, workers)}


# A receipt a worker reports is matched to any delivery recorded into the same
# point from this many days before it to this many days after.
RECEIPT_MATCH_DAYS_BEFORE = 14
RECEIPT_MATCH_DAYS_AFTER = 3


def unit_of(item) -> str:
    """The item's single unit (sachets): every figure here is in it, at every level."""
    return ledger._pack_spec(item)[1] or ledger.pack_unit_of(item) or ""


@dataclass
class Belief:
    """One point's figures. Quantities are Quantity or Unconfirmed, in `unit`."""

    point: SupplyPoint
    unit: str
    issued: object
    dispensed: object
    unapproved: object
    estimated: object
    no_answer_visits: int
    returned: object
    on_hand: object
    reported: Quantity | None
    reported_on: date | None
    reported_kind: str | None
    # The ledger balance at the end of the count day, which `variance` is against.
    ledger_on_count_day: object
    # reported - ledger_on_count_day (the existing stock_on_hand sign). None with no count.
    variance: object
    days_since_checked: int | None
    amc: object
    amc_basis: str
    months_of_stock: object
    days_to_stockout: object
    status: str
    unmatched_receipts: list = field(default_factory=list)
    # The days the rate is averaged over (resupply.observed); None with no demand yet.
    rate_days: int | None = None
    # The window the rate looks back over (resupply.window_for): a field
    # worker's last 14 days, a store's last 90. rate_days is fewer when demand began inside it.
    rate_window_days: int | None = None
    # While those days are too few for a rate: the day one becomes possible
    # (resupply.estimate_from) and demand per day so far (resupply.per_day_so_far).
    rate_estimate_from: date | None = None
    rate_per_day_so_far: Quantity | None = None
    # A worker who handed stock back and has been given or used none since: they have stopped, so no pace.
    handed_back_on: date | None = None
    workers: int = 0
    workers_below_min: int = 0
    subtree: dict | None = None
    children: list = field(default_factory=list)


# Per-unit sums that add up the hierarchy as they are.
_SUMMED = ("in", "out", "issued", "dispensed", "unapproved", "estimated")


def _raw():
    return {
        **{key: {} for key in _SUMMED},
        "in_after_count": {},
        "out_after_count": {},
        "issued_from": {},
        "returned": {},
        # The last day stock came in, went out at a visit, and was handed back (_handed_back_on).
        "last_in": None,
        "last_used": None,
        "last_back": None,
        # {window days: {unit: total}}: demand inside each window a point here
        # is rated over (resupply.window_for) -- a worker's 14 days, a store's 90.
        "c_by": {},
        "r_by": {},
        "c_earliest": None,
        "r_earliest": None,
        "dispenses": False,
        "no_answer": 0,
    }


def _add(bucket, unit, amount):
    bucket[unit] = bucket.get(unit, ZERO) + (amount or ZERO)


def _earlier(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


def _later(a, b):
    return max((day for day in (a, b) if day is not None), default=None)


def _counted_later(program_id, item, on_date, side):
    """True on a movement dated on or before some on-hand count at its point (as of `on_date`).

    Its negation picks out the movements after the latest count, which is how
    the ledger on the count day is had without a query per point.
    """
    counts = StockCount.objects.filter(
        program_id=program_id,
        supply_point_id=OuterRef(side),
        item=item,
        kind__in=records.ON_HAND_COUNT_KINDS,
        counted_on__gte=OuterRef("occurred_on"),
    )
    if on_date is not None:
        counts = counts.filter(counted_on__lte=on_date)
    return Exists(counts)


def _raw_by_point(program_id, item, ids, on_date, windows, end) -> dict:  # noqa: C901
    """Every per-point sum, in five grouped queries whatever the number of points.

    Balances are as of `on_date` (all of the ledger when it is None, as
    `ledger.balance` reads it); rates and dispensing stop at `end`, as
    `resupply.average_monthly_consumption` does. Demand is summed once for
    each of `windows` (days), in the same query.
    """
    raw = {pid: _raw() for pid in ids}
    moves = Movement.objects.for_program(program_id).as_of(on_date).filter(item=item)
    by_end = Q(occurred_on__lte=end)
    in_windows = {
        f"w{days}": Sum("quantity", filter=Q(occurred_on__gte=resupply.window_start(end, days), occurred_on__lte=end))
        for days in windows
    }

    def add_windows(by, unit, row):
        for days in windows:
            _add(by.setdefault(days, {}), unit, row[f"w{days}"])

    inbound = (
        moves.filter(to_supply_point_id__in=ids)
        .annotate(counted_later=_counted_later(program_id, item, on_date, "to_supply_point_id"))
        .values("to_supply_point_id", "from_supply_point_id", "kind", "quantity_unit", "counted_later")
        .annotate(total=Sum("quantity"), latest=Max("occurred_on"))
    )
    for row in inbound:
        bucket, unit, total = raw[row["to_supply_point_id"]], row["quantity_unit"], row["total"]
        _add(bucket["in"], unit, total)
        if not row["counted_later"]:
            _add(bucket["in_after_count"], unit, total)
        if row["kind"] in ISSUE_KINDS:
            _add(bucket["issued"], unit, total)
            bucket["last_in"] = _later(bucket["last_in"], row["latest"])
            _add(bucket["issued_from"].setdefault(row["from_supply_point_id"], {}), unit, total)

    outbound = (
        moves.filter(from_supply_point_id__in=ids)
        .annotate(
            counted_later=_counted_later(program_id, item, on_date, "from_supply_point_id"),
            removed=Exists(Movement.objects.filter(reverses=OuterRef("pk"), kind="adjustment")),
        )
        .values("from_supply_point_id", "kind", "quantity_unit", "counted_later", "removed")
        .annotate(total=Sum("quantity"), by_end=Count("id", filter=by_end), latest=Max("occurred_on"))
    )
    for row in outbound:
        bucket, unit, total = raw[row["from_supply_point_id"]], row["quantity_unit"], row["total"]
        _add(bucket["out"], unit, total)
        if not row["counted_later"]:
            _add(bucket["out_after_count"], unit, total)
        if row["kind"] == "return" and not row["removed"]:
            _add(bucket["returned"], unit, total)
            bucket["last_back"] = _later(bucket["last_back"], row["latest"])
        # resupply.demand_basis: any consumption by the end, reversed or not.
        if row["kind"] == "consumption" and row["by_end"]:
            bucket["dispenses"] = True

    # resupply._demand(RELEASES): what left for another point.
    releases = (
        moves.filter(from_supply_point_id__in=ids, kind__in=resupply.RELEASE_KINDS, to_supply_point__isnull=False)
        .exclude(to_supply_point_id=F("from_supply_point_id"))
        .filter(by_end)
    )
    for row in releases.values("from_supply_point_id", "quantity_unit").annotate(
        **in_windows, earliest=Min("occurred_on")
    ):
        bucket = raw[row["from_supply_point_id"]]
        add_windows(bucket["r_by"], row["quantity_unit"], row)
        bucket["r_earliest"] = _earlier(bucket["r_earliest"], row["earliest"])

    # "Of which unapproved" is the visit's status as it stands now; the as-of
    # rewind (history/) is what shows the status a visit had on a past day.
    unapproved = Exists(
        WorkerVisit.objects.filter(program_id=program_id, visit_id=OuterRef("visit_id"))
        .exclude(visit_id="")
        .exclude(status__in=APPROVED_STATUSES)
    )
    standing = (
        moves.standing_consumption()
        .filter(from_supply_point_id__in=ids)
        .filter(by_end)
        .annotate(unapproved=unapproved)
    )
    for row in standing.values("from_supply_point_id", "quantity_unit", "estimated", "unapproved").annotate(
        total=Sum("quantity"), **in_windows, earliest=Min("occurred_on"), latest=Max("occurred_on")
    ):
        bucket, unit = raw[row["from_supply_point_id"]], row["quantity_unit"]
        _add(bucket["dispensed"], unit, row["total"])
        bucket["last_used"] = _later(bucket["last_used"], row["latest"])
        add_windows(bucket["c_by"], unit, row)
        bucket["c_earliest"] = _earlier(bucket["c_earliest"], row["earliest"])
        if row["estimated"]:
            _add(bucket["estimated"], unit, row["total"])
        if row["unapproved"]:
            _add(bucket["unapproved"], unit, row["total"])

    unanswered = WorkerVisit.objects.filter(
        program_id=program_id, supply_point_id__in=ids, **{f"outcomes__{outcome_key(item.pk)}": "no_answer"}
    ).filter(visit_date__lte=end)
    for row in unanswered.values("supply_point_id").annotate(n=Count("id")):
        raw[row["supply_point_id"]]["no_answer"] = row["n"]
    return raw


def _unmatched_by_point(program_id, item, ids, on_date) -> dict:
    """{point id: [reported receipt with no recorded delivery around it]}, in at most two queries."""
    receipts = StockCount.objects.filter(
        program_id=program_id, supply_point_id__in=ids, item=item, kind="reported_receipt"
    )
    if on_date is not None:
        receipts = receipts.filter(counted_on__lte=on_date)
    receipts = list(receipts.order_by("supply_point_id", "counted_on", "pk"))
    if not receipts:
        return {}
    arrivals: dict[int, set] = {}
    for point_id, day in (
        Movement.objects.for_program(program_id)
        .as_of(on_date)
        .filter(to_supply_point_id__in={r.supply_point_id for r in receipts}, item=item, kind__in=ISSUE_KINDS)
        .order_by()
        .values_list("to_supply_point_id", "occurred_on")
        .distinct()
    ):
        arrivals.setdefault(point_id, set()).add(day)

    from connect_labs.supply_chain.operations import figure

    found: dict[int, list] = {}
    for receipt in receipts:
        earliest = receipt.counted_on - timedelta(days=RECEIPT_MATCH_DAYS_BEFORE)
        latest = receipt.counted_on + timedelta(days=RECEIPT_MATCH_DAYS_AFTER)
        if any(earliest <= day <= latest for day in arrivals.get(receipt.supply_point_id, ())):
            continue
        found.setdefault(receipt.supply_point_id, []).append(
            {
                "reported_on": receipt.counted_on.isoformat(),
                "quantity": figure(Quantity(receipt.quantity, receipt.quantity_unit)),
                "form_submission_id": receipt.form_submission_id,
                # No delivery into this point is recorded anywhere in this span.
                "recorded_from": earliest.isoformat(),
                "recorded_to": latest.isoformat(),
            }
        )
    return found


def _balance(inbound, outbound) -> dict:
    return {u: inbound.get(u, ZERO) - outbound.get(u, ZERO) for u in set(inbound) | set(outbound)}


def _rate(item, unit, total, earliest, end, window_days, basis):
    if resupply._is_durable(item):
        return resupply.DURABLE
    return resupply.rate_from(ledger.collapse(total, item, unit), earliest, end, window_days, basis)


def _handed_back_on(point, raw):
    """The day a worker handed stock back, if nothing has reached them or gone out at a visit since; else None.

    They have stopped, so their recent pace says nothing about what they need next: with it, everybody who hands
    their leftovers in at the end of a campaign reads as running out. A new issue or visit starts the pace again.
    """
    back = raw["last_back"]
    if point.kind != "user_held" or back is None:
        return None
    since = [day for day in (raw["last_in"], raw["last_used"]) if day is not None]
    return back if all(day <= back for day in since) else None


def _belief(point, raw, count, unmatched, item, unit, end, window_days) -> Belief:
    on_hand = ledger.collapse(_balance(raw["in"], raw["out"]), item, unit)
    window_days = resupply.window_for(point, window_days)
    if raw["dispenses"]:
        basis, by, earliest = resupply.CONSUMPTION, raw["c_by"], raw["c_earliest"]
    else:
        basis, by, earliest = resupply.RELEASES, raw["r_by"], raw["r_earliest"]
    total = by.get(window_days, {})
    amc = _rate(item, unit, total, earliest, end, window_days, basis)
    handed_back = _handed_back_on(point, raw)
    if handed_back and not resupply._is_durable(item):
        amc = unconfirmed(f"handed stock back on {handed_back.isoformat()} and has used none since")
    plan = resupply.cover(on_hand, amc, basis, point, item=item, window_days=window_days)
    estimate_on, so_far = (None, None) if handed_back else _waiting(item, unit, total, earliest, end, window_days)

    reported = ledger_on_count_day = variance = None
    if count is not None:
        reported = Quantity(count.quantity, count.quantity_unit)
        before = _balance(raw["in"], raw["out"])
        after = _balance(raw["in_after_count"], raw["out_after_count"])
        ledger_on_count_day = ledger.collapse(
            {u: before.get(u, ZERO) - after.get(u, ZERO) for u in set(before) | set(after)}, item, unit
        )
        variance = soh._variance(ledger_on_count_day, reported, item)
    return Belief(
        point=point,
        unit=unit,
        issued=ledger.collapse(raw["issued"], item, unit),
        dispensed=ledger.collapse(raw["dispensed"], item, unit),
        unapproved=ledger.collapse(raw["unapproved"], item, unit),
        estimated=ledger.collapse(raw["estimated"], item, unit),
        no_answer_visits=raw["no_answer"],
        returned=ledger.collapse(raw["returned"], item, unit),
        on_hand=on_hand,
        reported=reported,
        reported_on=count.counted_on if count else None,
        reported_kind=count.kind if count else None,
        ledger_on_count_day=ledger_on_count_day,
        variance=variance,
        days_since_checked=(end - count.counted_on).days if count else None,
        amc=plan["amc"],
        amc_basis=basis,
        months_of_stock=plan["months_of_stock"],
        days_to_stockout=plan["days_to_stockout"],
        status=plan["status"],
        unmatched_receipts=unmatched,
        rate_days=resupply.observed(earliest, end, window_days),
        rate_window_days=window_days,
        rate_estimate_from=estimate_on,
        rate_per_day_so_far=so_far,
        handed_back_on=handed_back,
    )


def _waiting(item, unit, total, earliest, end, window_days):
    """(the day a rate becomes possible, demand per day so far) while there are too few days for one.

    (None, None) once there are enough days, with none at all, or for a durable item.
    """
    if resupply._is_durable(item):
        return None, None
    estimate_on = resupply.estimate_from(earliest, end, window_days)
    if estimate_on is None:
        return None, None
    return estimate_on, resupply.per_day_so_far(ledger.collapse(total, item, unit), earliest, end)


def _compute(program_id, item, points, on_date, window_days):
    end = on_date or date.today()
    windows = sorted({resupply.window_for(p, window_days) for p in points})
    unit = unit_of(item)
    ids = [p.pk for p in points]
    raw = _raw_by_point(program_id, item, ids, on_date, windows, end)
    counts = _latest_counts(program_id, points, item=item, on_date=on_date)
    unmatched = _unmatched_by_point(program_id, item, ids, on_date)
    beliefs = {
        p.pk: _belief(p, raw[p.pk], counts.get(p.pk), unmatched.get(p.pk, []), item, unit, end, window_days)
        for p in points
    }
    return raw, beliefs, unit, end


def beliefs_for(program_id, item, points, *, on_date=None, window_days=None) -> dict:
    """{supply point id: Belief} for these points, in a fixed number of queries."""
    points = list(points)
    if not points:
        return {}
    return _compute(program_id, item, points, on_date, window_days)[1]


def worker_beliefs(program_id, item, *, opportunity_id=None, on_date=None, window_days=None):
    """Every active worker point, by name. No other order: nothing here ranks workers (§22)."""
    points = SupplyPoint.objects.filter(program_id=program_id, status="active", kind="user_held")
    if opportunity_id is not None:
        points = points.filter(opportunity_id=opportunity_id)
    points = list(points.order_by("name", "pk"))
    found = beliefs_for(program_id, item, points, on_date=on_date, window_days=window_days)
    return [found[p.pk] for p in points]


def point_belief(program_id, point, item, *, on_date=None, window_days=None) -> Belief:
    return beliefs_for(program_id, item, [point], on_date=on_date, window_days=window_days)[point.pk]


def unmatched_receipts(program_id, point, item, *, on_date=None) -> list[dict]:
    """Receipts the worker reported that no recorded delivery explains (design §3.4)."""
    return _unmatched_by_point(program_id, item, [point.pk], on_date).get(point.pk, [])


def _merge(total, raw):
    for key in _SUMMED:
        for unit, amount in raw[key].items():
            _add(total[key], unit, amount)
    for sender, units in raw["issued_from"].items():
        for unit, amount in units.items():
            _add(total["issued_from"].setdefault(sender, {}), unit, amount)
    for days, units in raw["c_by"].items():
        for unit, amount in units.items():
            _add(total["c_by"].setdefault(days, {}), unit, amount)
    total["c_earliest"] = _earlier(total["c_earliest"], raw["c_earliest"])
    total["no_answer"] += raw["no_answer"]


# What a store's subtree cover is paced on (`_subtree_figures`).
PACE_WORKERS_ADDED = "workers_added"  # the workers' (and any dispensing point's) own paces, added
PACE_WINDOW = "window"  # no worker below: the subtree's consumption over the store's own window


def summed_pace(beliefs, item=None):
    """(the sum of these points' own consumption paces, how many had one, how many had none).

    The one rule for "everyone's pace, added": each point's own rate over its
    own window (`resupply.window_for` -- a worker's last 14 days), summed. A
    point that has given nothing out lately has no pace and adds nothing; it
    is counted so a page can say so. Only consumption is added, never
    releases: stock moved between points is not used. Unconfirmed when no
    point has a pace.
    """
    amount, unit, paced, unpaced = ZERO, None, 0, 0
    for b in beliefs:
        rate = b.amc
        if isinstance(rate, Quantity) and b.amc_basis == resupply.CONSUMPTION:
            if unit not in (None, rate.unit):
                rate = ledger.convert(rate.amount, rate.unit, unit, item)
            if isinstance(rate, Quantity):
                amount += rate.amount
                unit = rate.unit
                paced += 1
                continue
        unpaced += 1
    if not paced:
        return (
            unconfirmed(
                "nobody below has given stock out lately (each worker's last "
                f"{resupply.WORKER_WINDOW_DAYS} days), so there is no pace to add up"
            ),
            0,
            unpaced,
        )
    return Quantity(amount.quantize(ledger.QUANTITY_SCALE), unit), paced, unpaced


def _subtree_figures(point, total, members, item, unit, end, window_days, below=()) -> dict:
    """A store and everything below it.

    Counts are summed. What came in is `received_from_outside` -- arrivals
    from beyond the subtree, each sachet once. There is deliberately no
    subtree `issued`: summed hop by hop, a sachet sent central -> partner ->
    worker would be in it three times and read as intake. The rate is
    CONSUMPTION -- releases between points inside it move stock around, they
    do not use it -- and cover is recomputed from it by the point's own band,
    never summed or averaged from the children.

    With workers in `below` (the subtree's Beliefs), the rate is their own
    paces added (`summed_pace`) -- the figure the Stock review shows, so two
    pages cannot give the same twenty workers two paces (#2375). With none,
    it is the subtree's consumption over the store's own window.
    """
    on_hand = ledger.collapse(_balance(total["in"], total["out"]), item, unit)
    outside: dict = {}
    for sender, units in total["issued_from"].items():
        if sender not in members:
            for u, amount in units.items():
                _add(outside, u, amount)
    workers = [b for b in below if b.point.kind == "user_held"]
    if workers and not resupply._is_durable(item):
        # Everyone below who gives stock out: the workers, and any store or
        # facility that dispenses itself.
        givers = [b for b in below if b.point.kind == "user_held" or b.amc_basis == resupply.CONSUMPTION]
        amc = summed_pace(givers, item)[0]
        plan = resupply.cover(on_hand, amc, resupply.CONSUMPTION, point, item=item, window_days=window_days)
        pace = {
            "pace": PACE_WORKERS_ADDED,
            "amc_window_days": max(resupply.window_for(b.point, window_days) for b in workers),
            "paced_workers": sum(1 for b in workers if isinstance(b.amc, Quantity)),
            "unpaced_workers": sum(1 for b in workers if not isinstance(b.amc, Quantity)),
        }
        estimate_on = so_far = None
    else:
        window_days = resupply.window_for(point, window_days)
        consumed = total["c_by"].get(window_days, {})
        amc = _rate(item, unit, consumed, total["c_earliest"], end, window_days, resupply.CONSUMPTION)
        plan = resupply.cover(on_hand, amc, resupply.CONSUMPTION, point, item=item, window_days=window_days)
        estimate_on, so_far = _waiting(item, unit, consumed, total["c_earliest"], end, window_days)
        pace = {"pace": PACE_WINDOW, "amc_window_days": window_days, "paced_workers": 0, "unpaced_workers": 0}
    return {
        **pace,
        "on_hand": on_hand,
        "received_from_outside": ledger.collapse(outside, item, unit),
        "dispensed": ledger.collapse(total["dispensed"], item, unit),
        "unapproved": ledger.collapse(total["unapproved"], item, unit),
        "estimated": ledger.collapse(total["estimated"], item, unit),
        "no_answer_visits": total["no_answer"],
        "amc": plan["amc"],
        "amc_basis": resupply.CONSUMPTION,
        "months_of_stock": plan["months_of_stock"],
        "days_to_stockout": plan["days_to_stockout"],
        "status": plan["status"],
        "rate_estimate_from": estimate_on.isoformat() if estimate_on else None,
        "rate_per_day_so_far": so_far,
    }


def network_tree(program_id, item, *, on_date=None, window_days=None) -> list[Belief]:
    """The network from its top points down, each store carrying its subtree's figures.

    Every active point appears exactly once. A point whose parent is not
    active (or not here) is a root; a parent loop is broken at the first
    point met again and the rest of the loop shown under it, never dropped.
    """
    points = list(
        SupplyPoint.objects.filter(program_id=program_id, status="active")
        .exclude(kind="in_transit")
        .order_by("name", "pk")
    )
    if not points:
        return []
    raw, beliefs, unit, end = _compute(program_id, item, points, on_date, window_days)
    children: dict = {}
    for p in points:
        children.setdefault(p.parent_id, []).append(p)
    visited: set = set()

    def roll(p):
        """(summed raw figures, member ids) of p's subtree; fills p's Belief on the way."""
        visited.add(p.pk)
        node = beliefs[p.pk]
        total, members = _raw(), {p.pk}
        _merge(total, raw[p.pk])
        for child in children.get(p.pk, []):
            if child.pk in visited:
                continue
            below_total, below_members = roll(child)
            _merge(total, below_total)
            members |= below_members
            below = beliefs[child.pk]
            node.children.append(below)
            if child.kind == "user_held":
                node.workers += 1
                node.workers_below_min += int(is_below_minimum(below.status))
            node.workers += below.workers
            node.workers_below_min += below.workers_below_min
        if node.children:
            # Every point in the subtree, the store too: a store that dispenses adds its own pace.
            below = [beliefs[m] for m in members]
            node.subtree = _subtree_figures(p, total, members, item, unit, end, window_days, below)
        return total, members

    present = set(beliefs)
    roots = [p for p in points if p.parent_id not in present]
    for root in roots:
        roll(root)
    for p in points:  # only a parent loop leaves anything unvisited
        if p.pk not in visited:
            roots.append(p)
            roll(p)
    return [beliefs[r.pk] for r in roots]


# Subtree fields that go on the wire as they are (the rest are quantities or ratios).
_SUBTREE_AS_IS = (
    "status",
    "amc_basis",
    "no_answer_visits",
    "rate_estimate_from",
    "pace",
    "amc_window_days",
    "paced_workers",
    "unpaced_workers",
)


def wire(b: Belief) -> dict:
    """A Belief as the operations return it. Quantities as {amount, unit}; ratios as strings."""
    from connect_labs.supply_chain.operations import figure
    from connect_labs.supply_chain.stock.operations import _plain

    def band(value):
        return str(value) if value is not None else None

    def maybe(value):
        return figure(value) if value is not None else None

    subtree = None
    if b.subtree:
        subtree = {key: (value if key in _SUBTREE_AS_IS else _plain(value)) for key, value in b.subtree.items()}
    return {
        "supply_point_id": b.point.pk,
        "name": b.point.name,
        "kind": b.point.kind,
        "connect_username": b.point.connect_username,
        "opportunity_id": b.point.opportunity_id,
        "parent_supply_point_id": b.point.parent_id,
        "unit": b.unit,
        "issued": figure(b.issued),
        "dispensed": figure(b.dispensed),
        "unapproved": figure(b.unapproved),
        "estimated": figure(b.estimated),
        "no_answer_visits": b.no_answer_visits,
        "returned": figure(b.returned),
        "on_hand": figure(b.on_hand),
        "reported": maybe(b.reported),
        "reported_on": b.reported_on.isoformat() if b.reported_on else None,
        "reported_kind": b.reported_kind,
        "ledger_on_count_day": maybe(b.ledger_on_count_day),
        "variance_reported_minus_ledger": maybe(b.variance),
        "days_since_checked": b.days_since_checked,
        "amc": figure(b.amc),
        "amc_basis": b.amc_basis,
        "months_of_stock": _plain(b.months_of_stock),
        "days_to_stockout": _plain(b.days_to_stockout),
        # How many days the rate rests on, and the fewest it needs. With too few,
        # days to stock-out has no figure, and a page says when it will and what
        # the days so far show: "estimate from 9 Oct", "~7 a day so far".
        "rate_days": b.rate_days,
        "rate_window_days": b.rate_window_days,
        "rate_days_needed": resupply.MINIMUM_WINDOW_DAYS,
        "rate_estimate_from": b.rate_estimate_from.isoformat() if b.rate_estimate_from else None,
        "handed_back_on": b.handed_back_on.isoformat() if b.handed_back_on else None,
        "rate_per_day_so_far": maybe(b.rate_per_day_so_far),
        "status": b.status,
        "min_months_of_stock": band(b.point.min_months_of_stock),
        "max_months_of_stock": band(b.point.max_months_of_stock),
        "unmatched_receipts": b.unmatched_receipts,
        "workers": b.workers,
        "workers_below_min": b.workers_below_min,
        # The headline, worded once (below_minimum_line); None for a point with no workers below it.
        "below_minimum_line": below_minimum_line(b.workers_below_min, b.workers) if b.workers else None,
        "subtree": subtree,
        "children": [wire(child) for child in b.children],
    }
