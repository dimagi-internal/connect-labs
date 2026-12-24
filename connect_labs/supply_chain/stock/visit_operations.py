"""Stock from visits: dispensing rules, and the visit reader that applies them.

Registered into the single registry in operations.py, like stock/operations.py,
so the HTTP API and the MCP server both get them with no second list.
Design: docs/superpowers/specs/2026-09-28-supply-stock-from-visits-design.md.
"""

from django.db.models import Q

from connect_labs.supply_chain.operations import ID, QUANTITY, obj, record, register_operation
from connect_labs.supply_chain.stock.services import daily, resupply

_DATE = {"type": "string", "format": "date"}
_PATHS = {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}}
_UNIT = {"type": "string", "minLength": 1}
_FORMS = {"type": "array", "items": {"type": "string", "minLength": 1}}

# Every line kind may narrow itself to some forms (xmlns or name) and, when it
# reads a "given" answer, insist that other answers are present too.
_COMMON = {"forms": _FORMS, "requires_paths": _PATHS}

_STATED_LINE = obj(
    {"kind": {"const": "stated"}, "paths": _PATHS, "unit": _UNIT, **_COMMON},
    required=("kind", "paths", "unit"),
)
_PROTOCOL_LINE = obj(
    {
        "kind": {"const": "protocol"},
        "given_paths": _PATHS,
        # null (or absent) means any answer; an empty list would match none,
        # so the rule would silently never post.
        "given_values": {"type": ["array", "null"], "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "quantity": QUANTITY,
        "unit": _UNIT,
        **_COMMON,
    },
    required=("kind", "given_paths", "quantity", "unit"),
)
_VALUE_MAP_LINE = {
    **obj(
        {
            "kind": {"const": "value_map"},
            "paths": _PATHS,
            "map": {"type": "object", "minProperties": 1, "additionalProperties": QUANTITY},
            "unit": _UNIT,
            **_COMMON,
        },
        required=("kind", "paths", "map", "unit"),
    )
}
_REPORTS = obj(
    {
        "balance_paths": _PATHS,
        "receipt": obj({"quantity_paths": _PATHS, "date_paths": _PATHS}, required=("quantity_paths", "date_paths")),
        # Where the delivery form asks what happened at the home (Where it went totals these).
        "household": obj(
            {
                "dispensed_paths": _PATHS,
                "appetite_paths": _PATHS,
                "returned_paths": _PATHS,
                "leftover_paths": _PATHS,
                "missing_paths": _PATHS,
                "misused_paths": _PATHS,
                "reason_paths": _PATHS,
                "protocol_paths": _PATHS,
            }
        ),
    }
)
_ANSWERS = {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}}
# What a case (a child) is, for the stock forecast: dispensing.validate_cases.
_CASES = obj(
    {
        "enrol": obj(
            {
                "forms": _FORMS,
                "path": {"type": "string", "minLength": 1},
                "equals": {"type": "string", "minLength": 1},
            },
            required=("path", "equals"),
        ),
        "outcome": obj(
            {
                "path": {"type": "string", "minLength": 1},
                "open": _ANSWERS,
                "exit": _ANSWERS,
                "complete": {"type": "array", "items": {"type": "string", "minLength": 1}},
            },
            required=("path", "open", "exit"),
        ),
        "lost_after_days": {"type": "integer", "minimum": 1, "maximum": 365},
        "course_basis": {"enum": ["expected", "protocol"]},
        "dose_basis": {"enum": ["protocol", "delivered"]},
    }
)
_RULE_DATA = obj(
    {
        "opportunity_id": ID,
        "item_id": ID,
        "resupply_point_id": ID,
        "active_from": _DATE,
        "lines": {
            "type": "array",
            "minItems": 1,
            "items": {"oneOf": [_STATED_LINE, _PROTOCOL_LINE, _VALUE_MAP_LINE]},
        },
        "forms": _FORMS,
        "reports": _REPORTS,
        "cases": _CASES,
        "status": {"enum": ["active", "inactive"]},
    },
    required=("opportunity_id", "item_id", "resupply_point_id", "active_from", "lines"),
)


@register_operation(
    name="dispensing_rule_list",
    summary=(
        "The dispensing rules: per opportunity and item, which form answers say what a visit gave out. "
        "Inactive rules are left out unless include_inactive."
    ),
    input_schema=obj({"opportunity_id": ID, "include_inactive": {"type": "boolean"}}),
)
def dispensing_rule_list(access, opportunity_id=None, include_inactive=False):
    return [
        record(rule)
        for rule in access.list_dispensing_rules(opportunity_id=opportunity_id, include_inactive=include_inactive)
    ]


@register_operation(
    name="dispensing_rule_get",
    summary="One dispensing rule, with its lines, the forms it reads and the store its workers hang from.",
    input_schema=obj({"rule_id": ID}, required=("rule_id",)),
)
def dispensing_rule_get(access, rule_id):
    rule = access.get_dispensing_rule(rule_id)
    if rule is None:
        raise ValueError(f"dispensing rule {rule_id} does not exist in this program")
    return record(rule)


@register_operation(
    name="dispensing_rule_upsert",
    summary=(
        "Create or edit what a visit on one opportunity gives out of one item (one rule per opportunity and "
        "item). Each line is one of: stated -- read a number from form paths (form.x, the app's /data/x); "
        "protocol -- the form says only that it was given (given_paths, optional given_values) and the "
        "quantity is fixed; value_map -- read the dose the app chose as text and map each answer to a "
        "quantity. requires_paths lists further answers that must be present; forms limits a line to named "
        "forms (xmlns or name). Protocol and value_map lines make every figure they feed ESTIMATED. Visits "
        "before active_from are never read. reports names where the worker's own app keeps its balance and "
        "receipts. cases says what a child's case is, for the stock forecast: enrol (forms, path, equals), "
        "outcome (path; open, exit and complete answers) and lost_after_days."
    ),
    input_schema=obj({"data": _RULE_DATA}, required=("data",)),
    is_write=True,
)
def dispensing_rule_upsert(access, data):
    return record(access.upsert_dispensing_rule(data))


def parse_until(until):
    """`until` as a day, or None when not given; ValueError for anything that is not YYYY-MM-DD.

    Strict, because a replay's posts are permanent: an `until` read as "no
    limit" would post every visit to today and the history could never be
    rebuilt as intended.
    """
    if until is None:
        return None
    from datetime import date

    try:
        if len(str(until)) != 10:
            raise ValueError
        return date.fromisoformat(str(until))
    except ValueError:
        raise ValueError(f"until {until!r} is not a YYYY-MM-DD day") from None


@register_operation(
    name="visit_consumption_ingest",
    summary=(
        "Read an opportunity's visits and post what each gave out as consumption from the worker's own "
        "stock, per its dispensing rules. Idempotent per visit and item; a visit later rejected or marked "
        "duplicate gets a reversal. until replays history (visits after it wait; a later rejection reads "
        "as pending). Synthetic programs only until the product owner says otherwise."
    ),
    input_schema=obj(
        {"opportunity_id": ID, "until": _DATE, "refresh": {"type": "boolean"}}, required=("opportunity_id",)
    ),
    is_write=True,
    internal=True,
)
def visit_consumption_ingest(access, opportunity_id, until=None, refresh=False):
    from connect_labs.supply_chain import scopes
    from connect_labs.supply_chain.stock.services import visit_reader, visit_source

    # Before any read or write: a bad day, or a real programme, stops the run here.
    day = parse_until(until)
    scopes.require_synthetic(access.program_id, "read visits into the stock ledger")
    # The programme being synthetic says nothing about where the visits come
    # from: the opportunity must be a labs-only one of this programme too, and
    # this runs even for a rule written straight to the database.
    scopes.require_programme_opportunity(access.program_id, opportunity_id)
    visits = visit_source.fetch_visits(opportunity_id, access.access_token, force_refresh=refresh)
    return visit_reader.ingest_visit_consumption(access, opportunity_id=opportunity_id, visits=visits, until=day)


@register_operation(
    name="visit_consumption_reread",
    summary=(
        "Read an opportunity's visits again after a dispensing rule was corrected. A posted visit is "
        "otherwise never re-read, so a corrected rule reaches new visits only. Takes the named items' visit "
        "use off the ledger and starts the visit reader, which posts it afresh under the rules as they stand "
        "now: a few minutes, during which those items show too much stock. An entry somebody removed by hand "
        "stays removed. Synthetic programs only."
    ),
    input_schema=obj(
        {"opportunity_id": ID, "item_ids": {"type": "array", "items": ID, "minItems": 1}},
        required=("opportunity_id", "item_ids"),
    ),
    is_write=True,
)
def visit_consumption_reread(access, opportunity_id, item_ids):
    from django.db import transaction

    from connect_labs.supply_chain import scopes
    from connect_labs.supply_chain.stock.services import visit_reader, visit_source
    from connect_labs.supply_chain.tasks import ingest_visit_consumption

    scopes.require_synthetic(access.program_id, "read visits into the stock ledger again")
    scopes.require_programme_opportunity(access.program_id, opportunity_id)
    visits = visit_source.fetch_visits(opportunity_id, access.access_token)
    cleared = visit_reader.clear_posted(access, opportunity_id=opportunity_id, item_ids=item_ids, visits=visits)
    transaction.on_commit(lambda: ingest_visit_consumption.delay())
    return {"opportunity_id": opportunity_id, "cleared": cleared, "reading": True}


_WINDOW = {
    "type": "integer",
    "minimum": 7,
    "maximum": 730,
    "description": resupply.WINDOW_DAYS_HELP,
}


def _on(as_of):
    from datetime import date

    return date.fromisoformat(as_of) if as_of else None


@register_operation(
    name="worker_stock",
    summary=(
        "What we believe each field worker holds of one item, in its single unit: issued, dispensed (and how "
        "much of that rests on visits not yet approved or on protocol estimates), returned, ledger on hand, the last "
        "count, the ledger on the count day and variance_reported_minus_ledger, days since checked, months "
        "of cover, days to stock-out, and receipts the worker reported that no recorded delivery explains. "
        "One row per worker, by name -- nothing is ranked. as_of reads a past day."
    ),
    input_schema=obj(
        {"item_id": ID, "opportunity_id": ID, "as_of": _DATE, "window_days": _WINDOW}, required=("item_id",)
    ),
)
def worker_stock(access, item_id, opportunity_id=None, as_of=None, window_days=None):
    from connect_labs.supply_chain.stock.services import belief

    item = access._resolve_item(item_id)
    rows = belief.worker_beliefs(
        access._require_program(), item, opportunity_id=opportunity_id, on_date=_on(as_of), window_days=window_days
    )
    return {
        "item_id": item.pk,
        "item_name": item.name,
        "unit": belief.unit_of(item),
        "as_of": as_of,
        "workers": [belief.wire(r) for r in rows],
    }


@register_operation(
    name="worker_stock_days",
    summary=(
        "What every field worker held of one item, day by day: for each worker, the days something moved with "
        "what they received, gave out at visits, and held at the end of the day, in the item's single unit, and "
        "the store that re-supplies them. One row per worker, by name -- nothing is ranked. `days` is how far "
        "back to read (42 unless given); as_of ends it on a past day. One worker with the visits behind each "
        "step is worker_stock_get."
    ),
    input_schema=obj(
        {
            "item_id": ID,
            "opportunity_id": ID,
            "as_of": _DATE,
            "days": {"type": "integer", "minimum": 7, "maximum": daily.MAX_DAYS},
        },
        required=("item_id",),
    ),
)
def worker_stock_days(access, item_id, opportunity_id=None, as_of=None, days=daily.DEFAULT_DAYS):
    return daily.workers_daily(
        access._require_program(),
        access._resolve_item(item_id),
        opportunity_id=opportunity_id,
        on_date=_on(as_of),
        days=days,
    )


@register_operation(
    name="stock_flow",
    summary=(
        "Where one item went, week by week: from what arrived (by the order its receipt belongs to), through "
        "each store, to each field worker, to what their visits gave out -- plus anything lost, expired or sent "
        "outside the network (taken, expired and damaged stock are their own streams, not one lost total). Filter "
        "to one partner with org_id: only the routes that start or end at a place it runs. `nodes` are the "
        "places (column 0 the arrivals, the last the ends); `links` carry "
        "the running total moved along each route at the end of every week in `weeks`, in the item's single "
        "unit. Adjustments are counted in `adjusted`, not drawn. as_of reads a past day."
    ),
    input_schema=obj({"item_id": ID, "as_of": _DATE, "org_id": ID}, required=("item_id",)),
)
def stock_flow(access, item_id, as_of=None, org_id=None):
    from connect_labs.supply_chain.partners.scope import point_ids_of
    from connect_labs.supply_chain.stock.services.flow import flow

    program_id = access._require_program()
    mine = point_ids_of(program_id, org_id) if org_id is not None else None
    return flow(program_id, access._resolve_item(item_id), on_date=_on(as_of), point_ids=mine)


@register_operation(
    name="stock_forecast",
    summary=(
        "Where one item's stock is heading, week by week, for every field worker, every store and the "
        "program: what the children already in treatment are still owed (their course less what their visits "
        "gave them), plus what the children each worker is expected to enrol will need (their last three weeks "
        "of enrolment, times scenario), against what is on hand there -- and the day each runs dry. Children "
        "come from the visits, read by the dispensing rule's cases block; without one the forecast is each "
        "worker's own pace. Every assumption is returned under `basis` with where it came from (measured, "
        "protocol, default); the commodity's protocol ration and course lead when it states them, and "
        "`basis.delivered` says what the visits show children are actually given a day, beside it. "
        "programme.owed is the rest of every child's course; owed_in_horizon is the share of it the "
        "horizon lays out. Orders still to arrive count at the program only, by their expected day. "
        "as_of reads a past day; when the visits stop earlier the forecast starts from the last visit "
        "(`anchor`, `data_to`). course_size is the course to assume when neither the visits nor the "
        "commodity give one. Read-only."
    ),
    input_schema=obj(
        {
            "item_id": ID,
            "opportunity_ids": {"type": "array", "items": ID},
            "as_of": _DATE,
            "horizon_weeks": {"type": "integer", "minimum": 1, "maximum": 26},
            "scenario": {"type": "number", "minimum": 0, "maximum": 3},
            "course_size": {"type": "number", "exclusiveMinimum": 0},
        },
        required=("item_id",),
    ),
)
def stock_forecast(access, item_id, opportunity_ids=None, as_of=None, horizon_weeks=8, scenario=1, course_size=None):
    from decimal import Decimal

    from connect_labs.supply_chain.stock.services import forecast

    return forecast.forecast(
        access._require_program(),
        access._resolve_item(item_id),
        opportunity_ids=opportunity_ids,
        on_date=_on(as_of),
        horizon_weeks=horizon_weeks,
        scenario=Decimal(str(scenario)),
        course_size_fallback=Decimal(str(course_size)) if course_size else None,
    )


def _reported_on_visits(program_id, point, item, visit_ids) -> dict:
    """{"item": {visit_id: [count, ...]}, "any": {visit_id, ...}} -- the counts these visits recorded.

    One query. "item" is this item's balances and receipts, oldest kind
    first; "any" is every visit that recorded a count for any item, which is
    what makes it a stock form rather than a form this item is not read from.
    """
    from connect_labs.supply_chain.models import StockCount

    out = {"item": {}, "any": set()}
    if not visit_ids:
        return out
    rows = (
        StockCount.objects.filter(program_id=program_id, supply_point=point, visit_id__in=visit_ids)
        .order_by("kind", "id")
        .values("visit_id", "item_id", "kind", "quantity", "quantity_unit", "counted_on")
    )
    for row in rows:
        out["any"].add(row["visit_id"])
        if row["item_id"] == item.pk:
            out["item"].setdefault(row["visit_id"], []).append(
                {
                    "kind": row["kind"],
                    "quantity": str(row["quantity"]),
                    "unit": row["quantity_unit"],
                    "on": row["counted_on"].isoformat(),
                }
            )
    return out


def _moved_by_visits(program_id, point, item, visit_ids, on_date) -> dict:
    """{visit_id: [{"quantity": "-5", "unit": "sachet"}, ...]} -- each ledger line a visit posted, in order.

    One query. Signed from the worker's side: consumption leaves (negative), its
    reversal comes back (positive), so a rejected visit reads "-5, +5".
    """
    from connect_labs.supply_chain.models import Movement
    from connect_labs.supply_chain.values import decimal_string

    out = {}
    if not visit_ids:
        return out
    rows = (
        Movement.objects.for_program(program_id)
        .as_of(on_date)
        .filter(item=item, visit_id__in=visit_ids)
        .filter(Q(from_supply_point=point) | Q(to_supply_point=point))
        .order_by("id")
        .values("visit_id", "to_supply_point_id", "quantity", "quantity_unit")
    )
    for row in rows:
        sign = "+" if row["to_supply_point_id"] == point.pk else "-"
        out.setdefault(row["visit_id"], []).append(
            {"quantity": sign + decimal_string(row["quantity"]), "unit": row["quantity_unit"]}
        )
    return out


@register_operation(
    name="network_tree",
    summary=(
        "The network from central store to workers for one item, in its single unit. Each point carries its "
        "own figures (as worker_stock; its issued is what arrived at that one point). A store also carries "
        "subtree figures: received_from_outside (what entered the subtree from beyond it, each unit counted "
        "once), on hand, dispensed and its unapproved/estimated parts summed, cover recomputed (never summed) "
        "at its workers' own paces added -- each worker's last 14 days, the Stock review's figure "
        "(`pace`: workers_added, with paced_workers/unpaced_workers) -- or, for a store with no worker below "
        "it, at the subtree's consumption over the store's own 90 days (`pace`: window), and how many "
        "workers below it are under their minimum. "
        "as_of reads a past day."
    ),
    input_schema=obj({"item_id": ID, "as_of": _DATE, "window_days": _WINDOW}, required=("item_id",)),
)
def network_tree(access, item_id, as_of=None, window_days=None):
    from connect_labs.supply_chain.stock.services import belief

    item = access._resolve_item(item_id)
    roots = belief.network_tree(access._require_program(), item, on_date=_on(as_of), window_days=window_days)
    return {
        "item_id": item.pk,
        "item_name": item.name,
        "unit": belief.unit_of(item),
        "as_of": as_of,
        "roots": [belief.wire(r) for r in roots],
    }


@register_operation(
    name="worker_stock_get",
    summary=(
        "One field worker's stock of one item: the figures worker_stock gives, their day-by-day timeline "
        "(issued up, dispensed down, counts as points), the visits behind each step (status, what the reader "
        "made of it, and the answers at the rule's paths), the stock that arrived, and any receipt the worker "
        "reported that no recorded delivery explains. as_of reads a past day."
    ),
    input_schema=obj(
        {"supply_point_id": ID, "item_id": ID, "as_of": _DATE, "window_days": _WINDOW},
        required=("supply_point_id", "item_id"),
    ),
)
def worker_stock_get(access, supply_point_id, item_id, as_of=None, window_days=None):
    from connect_labs.supply_chain.models import Movement, WorkerVisit
    from connect_labs.supply_chain.stock.services import belief, timeline
    from connect_labs.supply_chain.stock.services.visit_reader import APPROVED_STATUSES, outcome_key

    program_id = access._require_program()
    point = access._require_supply_point(supply_point_id)
    if point.kind != "user_held":
        raise ValueError(f"supply point {supply_point_id} is not a field worker's own holding")
    item = access._resolve_item(item_id)
    on_date = _on(as_of)
    visits = WorkerVisit.objects.filter(program_id=program_id, supply_point=point)
    if on_date is not None:
        visits = visits.filter(visit_date__lte=on_date)
    arrivals = (
        Movement.objects.for_program(program_id)
        .as_of(on_date)
        .filter(to_supply_point=point, item=item, kind__in=belief.ISSUE_KINDS)
        .select_related("from_supply_point")
    )
    key = outcome_key(item.pk)
    worker = belief.point_belief(program_id, point, item, on_date=on_date, window_days=window_days)
    shown = list(visits.order_by("-visit_date", "-id")[:200])
    reported = _reported_on_visits(program_id, point, item, [v.visit_id for v in shown])
    moved = _moved_by_visits(program_id, point, item, [v.visit_id for v in shown], on_date)
    return {
        "item_id": item.pk,
        "item_name": item.name,
        "as_of": as_of,
        "worker": belief.wire(worker),
        "timeline": timeline.worker_timeline(program_id, point, item, on_date=on_date),
        "visits": [
            {
                "visit_id": v.visit_id,
                "xform_id": v.xform_id,
                "visit_date": v.visit_date.isoformat(),
                "status": v.status,
                "approved": v.status in APPROVED_STATUSES,
                "form_name": v.form_name,
                "outcome": v.outcomes.get(key, ""),
                "answers": v.answers,
                # What a stock form recorded for this item: its balance and
                # receipt, which are counts beside the ledger, not an outcome.
                "reported": reported["item"].get(v.visit_id, []),
                "stock_form": v.visit_id in reported["any"] or "stock" in (v.form_name or "").lower(),
                # What the visit moved on the ledger, signed from the worker's side:
                # "-5" given out, "+5" put back when it was rejected. Empty when nothing moved.
                "moved": moved.get(v.visit_id, []),
            }
            for v in shown
        ],
        "arrivals": [
            {
                "occurred_on": m.occurred_on.isoformat(),
                "kind": m.kind,
                "quantity": str(m.quantity),
                "unit": m.quantity_unit,
                "from_supply_point_id": m.from_supply_point_id,
                "from_name": m.from_supply_point.name if m.from_supply_point else "",
                "reference": m.reference,
                "distribution_id": m.distribution_id,
            }
            for m in arrivals.order_by("-occurred_on", "-id")[:100]
        ],
        "unmatched_receipts": worker.unmatched_receipts,
    }
