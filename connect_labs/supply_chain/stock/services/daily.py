"""What every field worker held of one item, day by day: the figures behind the stock-over-time charts.

`timeline.worker_timeline` answers it for one worker, with a query each. A page
that draws a whole partner's workers needs all of them, so this reads the same
movements in one grouped query, whatever the number of workers, and carries
each worker's balance forward.

Facts only, by worker name: nothing here ranks a worker (September design §22).
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q, Sum
from django.utils import timezone

from connect_labs.supply_chain.models import Movement, SupplyPoint
from connect_labs.supply_chain.stock.services import belief, ledger
from connect_labs.supply_chain.values import Quantity

ZERO = Decimal("0")
DEFAULT_DAYS = 42
MAX_DAYS = 180


def _number(value: Decimal):
    return int(value) if value == value.to_integral_value() else float(value)


def workers_daily(program_id, item, *, opportunity_id=None, on_date: date | None = None, days: int = DEFAULT_DAYS):
    """{"unit", "from", "to", "workers": [...]}: one row per active worker point, by name.

    A row carries `opening` (held as the window opens) and `days`, one entry for each day something moved:
    {"on", "received", "given", "other", "held"}. `given` is net of visits later rejected; `other` is
    everything else (an adjustment, a loss, stock sent on); `held` is the balance at the end of that day.
    A movement in a unit the item cannot be converted into is left out and counted in `left_out`.
    """
    end = on_date or timezone.localdate()
    start = end - timedelta(days=days - 1)
    unit = belief.unit_of(item)
    points = SupplyPoint.objects.filter(program_id=program_id, status="active", kind="user_held")
    if opportunity_id is not None:
        points = points.filter(opportunity_id=opportunity_id)
    points = list(points.select_related("parent").order_by("name", "pk"))
    ids = {p.pk for p in points}

    by_point: dict[int, dict[date, dict[str, Decimal]]] = {pk: {} for pk in ids}
    left_out = 0
    moves = (
        Movement.objects.for_program(program_id)
        .as_of(end)
        .filter(item=item)
        .filter(Q(to_supply_point_id__in=ids) | Q(from_supply_point_id__in=ids))
        .values("occurred_on", "kind", "quantity_unit", "from_supply_point_id", "to_supply_point_id")
        .annotate(total=Sum("quantity"))
    )
    for move in moves:
        came_from, went_to = move["from_supply_point_id"], move["to_supply_point_id"]
        if came_from == went_to:
            continue  # a transfer to itself moves nothing
        converted = ledger.convert(move["total"], move["quantity_unit"], unit, item)
        if not isinstance(converted, Quantity):
            left_out += 1
            continue
        for point_id, sign in ((went_to, 1), (came_from, -1)):
            if point_id not in ids:
                continue
            day = by_point[point_id].setdefault(move["occurred_on"], {"received": ZERO, "given": ZERO, "other": ZERO})
            if move["kind"] == "consumption":
                day["given"] -= sign * converted.amount  # out is given; back in is a rejected visit's reversal
            elif sign == 1 and move["kind"] in belief.ISSUE_KINDS:
                day["received"] += converted.amount
            else:
                day["other"] += sign * converted.amount

    workers = []
    for point in points:
        held, opening, rows = ZERO, ZERO, []
        for on, day in sorted(by_point[point.pk].items()):
            held += day["received"] - day["given"] + day["other"]
            if on < start:
                opening = held
                continue
            rows.append({"on": on.isoformat(), **{k: _number(v) for k, v in day.items()}, "held": _number(held)})
        workers.append(
            {
                "supply_point_id": point.pk,
                "name": point.name,
                "opportunity_id": point.opportunity_id,
                "store_id": point.parent_id,
                "store_name": point.parent.name if point.parent_id else "",
                "unit": unit,
                "opening": _number(opening),
                "days": rows,
            }
        )
    return {
        "item_id": item.pk,
        "item_name": item.name,
        "unit": unit,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "left_out": left_out,
        "workers": workers,
    }
