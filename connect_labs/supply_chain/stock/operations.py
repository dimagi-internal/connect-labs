"""Network and stock operations.

Registered into the single registry in operations.py, so the HTTP API and the
MCP server both get them with no second list.

The reads here return *derived* figures, and every one of them can come back
`Unconfirmed` with reasons instead of a number. That is the contract an agent
reading this surface works against: it will never be handed a plausible zero
where the honest answer was "the supplier never stated the pack size".

Note what is absent: nothing ranks, prioritises or recommends. `resupply_plan`
classifies a point against its own min/max band and stops; deciding what to
do about a network of them, and in what order, belongs to a client.
"""

from connect_labs.supply_chain import records
from connect_labs.supply_chain.operations import (
    ID,
    MONEY,
    QUANTITY,
    _data_with,
    figure,
    obj,
    record,
    register_operation,
)
from connect_labs.supply_chain.stock.services import ledger, network, resupply, soh
from connect_labs.supply_chain.values import quantity_digits

_DATE = {"type": "string", "format": "date"}


def _day(value):
    """An `as_of` argument -- an ISO string from a caller, or a date from a page -- as a date, or None."""
    from datetime import date

    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(value)


_SUPPLY_POINT_DATA = _data_with(
    ("slug", "name", "kind", "source"),
    slug={"type": "string", "minLength": 1},
    name={"type": "string", "minLength": 1},
    kind={"enum": list(records.SUPPLY_POINT_KINDS)},
    opportunity_id=ID,
    parent_supply_point_id=ID,
    managed_by_org_id=ID,
    connect_username={"type": "string"},
    connect_user_id=ID,
    connect_user_uuid={"type": "string"},
    admin_area={"type": "string"},
    latitude={"type": "number"},
    longitude={"type": "number"},
    min_months_of_stock=MONEY,
    max_months_of_stock=MONEY,
    status={"enum": ["active", "inactive"]},
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)

_MOVEMENT_DATA = _data_with(
    ("kind", "occurred_on", "commodity_slug", "quantity", "quantity_unit", "source"),
    kind={"enum": list(records.MOVEMENT_KINDS)},
    occurred_on=_DATE,
    from_supply_point_id=ID,
    to_supply_point_id=ID,
    item_id=ID,
    commodity_slug={"type": "string", "minLength": 1},
    batch={"type": "string"},
    expiry=_DATE,
    # Not QUANTITY: an adjustment is the one kind allowed to be negative,
    # because that is how a stock count's variance gets into the ledger.
    quantity={"type": ["string", "number"]},
    quantity_unit={"type": "string", "minLength": 1},
    opportunity_id=ID,
    reference={"type": "string"},
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)

_STOCK_COUNT_DATA = _data_with(
    ("supply_point_id", "commodity_slug", "kind", "counted_on", "quantity", "quantity_unit", "source"),
    supply_point_id=ID,
    item_id=ID,
    commodity_slug={"type": "string", "minLength": 1},
    batch={"type": "string"},
    kind={"enum": list(records.ON_HAND_COUNT_KINDS)},
    counted_on=_DATE,
    # A count of zero is a real and important observation -- it is a
    # stockout -- so this is not the nonzero variant.
    quantity={"anyOf": [{"type": "string"}, {"type": "number", "minimum": 0}]},
    quantity_unit={"type": "string", "minLength": 1},
    reason={"type": "string"},
    opportunity_id=ID,
    form_submission_id={"type": "string"},
    visit_id={"type": "string"},
    connect_username={"type": "string"},
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)

_DISTRIBUTION_DATA = _data_with(
    ("supply_point_id", "opportunity_id", "commodity_slug", "distributed_on", "lines", "source"),
    supply_point_id=ID,
    opportunity_id=ID,
    commodity_slug={"type": "string", "minLength": 1},
    distributed_on=_DATE,
    reference={"type": "string"},
    lines={
        "type": "array",
        "minItems": 1,
        "items": _data_with(
            ("quantity", "quantity_unit"),
            to_supply_point_id=ID,
            connect_username={"type": "string"},
            item_id=ID,
            batch={"type": "string"},
            quantity=QUANTITY,
            quantity_unit={"type": "string", "minLength": 1},
        ),
    },
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)

_CUSTODIAN_DATA = _data_with(
    ("supply_point_id", "name", "starts_on", "source"),
    supply_point_id=ID,
    name={"type": "string", "minLength": 1},
    phone={"type": "string"},
    role={"type": "string"},
    security_measures={"type": "array", "items": {"enum": list(records.SECURITY_MEASURES)}, "uniqueItems": True},
    starts_on=_DATE,
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)

_STOCK_ISSUE_DATA = _data_with(
    ("supply_point_id", "kind", "occurred_on", "commodity_slug", "quantity", "quantity_unit", "source"),
    supply_point_id=ID,
    kind={"enum": list(records.STOCK_ISSUE_KINDS)},
    taken_by={"type": "string"},
    occurred_on=_DATE,
    commodity_slug={"type": "string", "minLength": 1},
    item_id=ID,
    batch={"type": "string"},
    quantity=QUANTITY,
    quantity_unit={"type": "string", "minLength": 1},
    custodian_id=ID,
    reported_by={"type": "string"},
    evidence={"type": "string"},
    opportunity_id=ID,
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)

_STOCK_ISSUE_UPDATE = _data_with(
    ("source",),
    status={"enum": ["open", "following_up"]},
    taken_by={"type": "string"},
    evidence={"type": "string"},
    reported_by={"type": "string"},
    custodian_id=ID,
    note={"type": "string"},
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
)


# ---- supply points -----------------------------------------------------


@register_operation(
    name="supply_point_list",
    summary=(
        "The places stock can rest in this program — central and regional stores, facilities, and "
        "each field worker's own holding (kind=user_held). Filter by opportunity to get one "
        "opportunity's network."
    ),
    input_schema=obj(
        {
            "opportunity_id": ID,
            "kind": {"enum": list(records.SUPPLY_POINT_KINDS)},
            "include_inactive": {"type": "boolean"},
        }
    ),
)
def supply_point_list(access, opportunity_id=None, kind=None, include_inactive=False):
    return [
        record(p)
        for p in access.list_supply_points(opportunity_id=opportunity_id, kind=kind, include_inactive=include_inactive)
    ]


@register_operation(
    name="supply_point_get",
    summary="Fetch one supply point, with its parent, its manager and its min/max months-of-stock band.",
    input_schema=obj({"supply_point_id": ID}, required=("supply_point_id",)),
)
def supply_point_get(access, supply_point_id):
    return record(access.get_supply_point(supply_point_id))


@register_operation(
    name="supply_point_upsert",
    summary=(
        "Create or update a supply point by slug. A kind=user_held point must name the Connect user "
        "whose stock it is (connect_username). Set min_months_of_stock and max_months_of_stock to "
        "make the resupply band data rather than a rule in code."
    ),
    input_schema=obj({"data": _SUPPLY_POINT_DATA}, required=("data",)),
    is_write=True,
)
def supply_point_upsert(access, data):
    return record(access.upsert_supply_point(data))


# ---- the ledger --------------------------------------------------------


@register_operation(
    name="movement_list",
    summary=(
        "List stock movements, newest first. The ledger is append-only: a correction is "
        "an adjustment movement naming its cause, never an edit, which is what makes a "
        "balance on any past date reproducible."
    ),
    input_schema=obj(
        {
            "supply_point_id": ID,
            "item_id": ID,
            "kind": {"enum": list(records.MOVEMENT_KINDS)},
            "since": _DATE,
            "as_of": _DATE,
            "limit": {"type": "integer", "minimum": 1, "maximum": 2000},
        }
    ),
)
def movement_list(access, supply_point_id=None, item_id=None, kind=None, since=None, as_of=None, limit=500):
    rows = [
        record(m)
        for m in access.list_movements(
            supply_point_id=supply_point_id, item_id=item_id, kind=kind, since=since, until=as_of, limit=limit
        )
    ]
    # A visit's movement is described by the form it came from, which a person recognises;
    # its visit id is only something to look up.
    visit_ids = {r["visit_id"] for r in rows if r.get("visit_id")}
    forms = {}
    if visit_ids:
        from connect_labs.supply_chain.models import WorkerVisit

        forms = dict(
            WorkerVisit.objects.filter(program_id=access._require_program(), visit_id__in=visit_ids)
            .exclude(form_name="")
            .values_list("visit_id", "form_name")
        )
    for row in rows:
        if row.get("visit_id"):
            row["visit_form"] = forms.get(row["visit_id"], "")
    return rows


@register_operation(
    name="movement_record",
    summary=(
        "Post one movement to the ledger — a transfer between stores, a loss, an expiry write-off. "
        "Use receipt_record or distribution_record for those events instead. A movement must touch at "
        "least one supply point, and only kind=adjustment may carry a negative quantity."
    ),
    input_schema=obj({"data": _MOVEMENT_DATA}, required=("data",)),
    is_write=True,
)
def movement_record(access, data):
    return record(access.record_movement(data))


@register_operation(
    name="movement_remove",
    summary=(
        "Remove one ledger entry that should not have been posted -- a wrong receipt, a "
        "handout that never happened, a refill counted that should not have been. Nothing is "
        "deleted: a removal is posted that cancels the entry on its own date, every figure "
        "leaves both out, and the entry stays on the ledger marked removed, with who removed "
        "it, when and why. Give the reason. An entry is removed once; a removal, or a "
        "rejected visit's put-back, cannot be removed."
    ),
    input_schema=obj(
        {"movement_id": ID, "reason": {"type": "string", "minLength": 5, "maxLength": 500}},
        required=("movement_id", "reason"),
    ),
    is_write=True,
)
def movement_remove(access, movement_id, reason):
    return record(access.remove_movement(movement_id, reason))


# ---- consignments: our own stock on the road ---------------------------

_CONSIGNMENT_DATA = _data_with(
    (
        "from_supply_point_id",
        "to_supply_point_id",
        "commodity_slug",
        "quantity",
        "quantity_unit",
        "dispatched_on",
        "source",
    ),
    from_supply_point_id=ID,
    to_supply_point_id=ID,
    commodity_slug={"type": "string", "minLength": 1},
    item_id=ID,
    batch={"type": "string"},
    quantity={"type": ["number", "string"], "exclusiveMinimum": 0},
    quantity_unit={"type": "string", "minLength": 1},
    dispatched_on=_DATE,
    expected_on=_DATE,
    reference={"type": "string"},
    carrier={"type": "string"},
    opportunity_id=ID,
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)


@register_operation(
    name="consignment_dispatch",
    summary=(
        "Send stock from one of our places to another -- a warehouse to a partner's office -- that "
        "leaves now and arrives later. The sender's stock drops at once; the destination does not count "
        "it until consignment_receive. Give expected_on when the sender said when it would arrive; "
        "leave it out when nobody did. For goods coming FROM A SUPPLIER use shipment_record instead."
    ),
    input_schema=obj({"data": _CONSIGNMENT_DATA}, required=("data",)),
    is_write=True,
)
def consignment_dispatch(access, data):
    return record(access.dispatch_consignment(data))


@register_operation(
    name="consignment_receive",
    summary=(
        "Record that a consignment arrived. Received short, the difference is written off as a loss "
        "naming the consignment rather than left on the road. Give received_by, the person who counted "
        "it in, and shortfall_reason when some was missing."
    ),
    input_schema=obj(
        {
            "consignment_id": ID,
            "data": _data_with(
                ("received_on",),
                received_on=_DATE,
                quantity_received={"type": ["number", "string"], "minimum": 0},
                received_by={"type": "string", "maxLength": 120},
                shortfall_reason={"type": "string", "maxLength": 255},
            ),
        },
        required=("consignment_id", "data"),
    ),
    is_write=True,
)
def consignment_receive(access, consignment_id, data):
    return record(access.receive_consignment(consignment_id, data))


@register_operation(
    name="consignment_list",
    summary="Consignments between our own places -- dispatched (on the road) or received.",
    input_schema=obj({"status": {"enum": list(records.CONSIGNMENT_STATUSES)}, "supply_point_id": ID}),
)
def consignment_list(access, status=None, supply_point_id=None):
    return [record(c) for c in access.list_consignments(status=status, supply_point_id=supply_point_id)]


# ---- counts ------------------------------------------------------------


@register_operation(
    name="stock_count_list",
    summary="List reported stock counts — worker self-reports, physical stock takes, and overrides.",
    input_schema=obj(
        {
            "supply_point_id": ID,
            "item_id": ID,
            "kind": {"enum": list(records.STOCK_COUNT_KINDS)},
            "limit": {"type": "integer", "minimum": 1, "maximum": 2000},
        }
    ),
)
def stock_count_list(access, supply_point_id=None, item_id=None, kind=None, limit=500):
    return [
        record(c)
        for c in access.list_stock_counts(supply_point_id=supply_point_id, item_id=item_id, kind=kind, limit=limit)
    ]


@register_operation(
    name="stock_count_record",
    summary=(
        "Record what somebody says is actually on hand. An observation is simply kept, so the "
        "variance against the ledger stays visible; an override additionally posts the difference as "
        "an adjustment and requires a reason. A quantity of zero is a real observation — it is a "
        "stockout."
    ),
    input_schema=obj({"data": _STOCK_COUNT_DATA}, required=("data",)),
    is_write=True,
)
def stock_count_record(access, data):
    return record(access.record_stock_count(data))


# ---- custodians --------------------------------------------------------


@register_operation(
    name="custodian_list",
    summary=(
        "Who is responsible for the stock at a storage point, and what security is in place, kept as "
        "history: the current custodian has no ended_on. Filter to one point, or to current custodians only."
    ),
    input_schema=obj({"supply_point_id": ID, "current_only": {"type": "boolean"}}),
)
def custodian_list(access, supply_point_id=None, current_only=False):
    return [record(c) for c in access.list_custodians(supply_point_id=supply_point_id, current_only=current_only)]


@register_operation(
    name="custodian_assign",
    summary=(
        "Name the person responsible for a storage point (name, phone) and the security in place, from a day on. "
        "The custodian before is ended that day, not overwritten, so who held the stock on any past day stays "
        "answerable. Record the same person again to change the security."
    ),
    input_schema=obj({"data": _CUSTODIAN_DATA}, required=("data",)),
    is_write=True,
)
def custodian_assign(access, data):
    return record(access.assign_custodian(data))


# ---- stock issues ------------------------------------------------------


@register_operation(
    name="stock_issue_list",
    summary=(
        "Stock issues — missing or taken, damaged, expired — newest first, each with its status and how it "
        "ended. open_only leaves out the resolved ones."
    ),
    input_schema=obj(
        {
            "supply_point_id": ID,
            "status": {"enum": list(records.STOCK_ISSUE_STATUSES)},
            "kind": {"enum": list(records.STOCK_ISSUE_KINDS)},
            "open_only": {"type": "boolean"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 2000},
        }
    ),
)
def stock_issue_list(access, supply_point_id=None, status=None, kind=None, open_only=False, limit=500):
    return [
        record(i)
        for i in access.list_stock_issues(
            supply_point_id=supply_point_id, status=status, kind=kind, open_only=open_only, limit=limit
        )
    ]


@register_operation(
    name="stock_issue_follow_up_add",
    summary=(
        "Add a line to a stock issue's follow-up log: who is following up, what was done and when "
        '("3 Nov: called the clinic; 8 cartons to be returned"). The first line moves an issue nobody had looked '
        "at to being followed up. Only for an issue that is still open; read the log with stock_issue_list."
    ),
    input_schema=obj(
        {
            "issue_id": ID,
            "data": _data_with(
                ("by", "note"),
                by={"type": "string", "minLength": 1, "maxLength": 255},
                note={"type": "string", "minLength": 1},
                followed_on=_DATE,
            ),
        },
        required=("issue_id", "data"),
    ),
    is_write=True,
)
def stock_issue_follow_up_add(access, issue_id, data):
    from datetime import date

    from django.db import transaction

    from connect_labs.supply_chain.models import StockIssue, StockIssueFollowUp

    with transaction.atomic():
        issue = (
            StockIssue.objects.select_for_update().filter(program_id=access._require_program(), pk=issue_id).first()
        )
        if issue is None:
            raise ValueError(f"stock issue {issue_id} does not exist in this program")
        if issue.status == "resolved":
            raise ValueError("this issue is closed; a follow-up log is for issues still being dealt with")
        line = StockIssueFollowUp.objects.create(
            program_id=issue.program_id,
            issue=issue,
            followed_on=date.fromisoformat(data["followed_on"]) if data.get("followed_on") else date.today(),
            by=data["by"].strip(),
            note=data["note"].strip(),
        )
        if issue.status == "open":
            issue.status = "following_up"
            issue.save()
    return record(line)


@register_operation(
    name="stock_issue_summary",
    summary=(
        "How many stock issues are still open, how many are being followed up, how old the oldest is, and the "
        "same per partner (the organisation that runs the store). The figure the Overview shows."
    ),
    input_schema=obj({"opportunity_id": ID}),
)
def stock_issue_summary(access, opportunity_id=None):
    from connect_labs.supply_chain.stock.services import issues

    return issues.open_issue_summary(access._require_program(), opportunity_id=opportunity_id)


@register_operation(
    name="stock_issue_report",
    summary=(
        "Report stock that is missing, taken, damaged or expired: where, which batch, how much, when, who "
        "reported it and the evidence. The quantity comes off the point's balance at once, linked to the issue, "
        "and the custodian in post that day is recorded as responsible. Resolve it later; a recovery puts the "
        "stock back linked to the issue."
    ),
    input_schema=obj({"data": _STOCK_ISSUE_DATA}, required=("data",)),
    is_write=True,
)
def stock_issue_report(access, data):
    return record(access.report_stock_issue(data))


@register_operation(
    name="stock_issue_update",
    summary=(
        "Follow up an open issue: set it to being followed up, record who took it, add evidence. "
        "Resolve it with stock_issue_resolve."
    ),
    input_schema=obj({"issue_id": ID, "data": _STOCK_ISSUE_UPDATE}, required=("issue_id", "data")),
    is_write=True,
)
def stock_issue_update(access, issue_id, data):
    return record(access.update_stock_issue(issue_id, data))


@register_operation(
    name="stock_issue_resolve",
    summary=(
        "Close an issue as recovered, replaced or written off. Recovered or replaced stock goes back on the "
        "ledger as a movement linked to the issue (all of it, or quantity_recovered); written off posts nothing "
        "more, because the loss was posted when the issue was reported."
    ),
    input_schema=obj(
        {
            "issue_id": ID,
            "data": _data_with(
                ("outcome", "resolved_on", "source"),
                outcome={"enum": list(records.STOCK_ISSUE_OUTCOMES)},
                resolved_on=_DATE,
                quantity_recovered=QUANTITY,
                note={"type": "string"},
                source={"enum": list(records.SOURCES)},
                recorded_by_org_id=ID,
            ),
        },
        required=("issue_id", "data"),
    ),
    is_write=True,
)
def stock_issue_resolve(access, issue_id, data):
    return record(access.resolve_stock_issue(issue_id, data))


# ---- distributions ----------------------------------------------------


@register_operation(
    name="distribution_list",
    summary="List resupply runs from a store out to field workers, with their lines.",
    input_schema=obj(
        {
            "opportunity_id": ID,
            "supply_point_id": ID,
            "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
        }
    ),
)
def distribution_list(access, opportunity_id=None, supply_point_id=None, limit=200):
    return [
        record(d)
        for d in access.list_distributions(opportunity_id=opportunity_id, supply_point_id=supply_point_id, limit=limit)
    ]


@register_operation(
    name="distribution_get",
    summary="Fetch one distribution run, with every line and the movements it posted.",
    input_schema=obj({"distribution_id": ID}, required=("distribution_id",)),
)
def distribution_get(access, distribution_id):
    return record(access.get_distribution(distribution_id))


@register_operation(
    name="distribution_record",
    summary=(
        "Record a resupply run out to field workers: one header, one line per worker, each line "
        "posting a movement. Name each worker by to_supply_point_id or by connect_username. This is "
        "what a local partner uses to tell us what they distributed."
    ),
    input_schema=obj({"data": _DISTRIBUTION_DATA}, required=("data",)),
    is_write=True,
)
def distribution_record(access, data):
    return record(access.record_distribution(data))


_PLAN_LINE = _data_with(
    ("quantity", "quantity_unit"),
    to_supply_point_id=ID,
    connect_username={"type": "string"},
    item_id=ID,
    batch={"type": "string"},
    quantity=QUANTITY,
    quantity_unit={"type": "string", "minLength": 1},
)

_DISTRIBUTION_PLAN_DATA = _data_with(
    ("supply_point_id", "opportunity_id", "commodity_slug", "distributed_on", "source"),
    supply_point_id=ID,
    opportunity_id=ID,
    commodity_slug={"type": "string", "minLength": 1},
    distributed_on=_DATE,
    reference={"type": "string"},
    lines={"type": "array", "items": _PLAN_LINE},
    # Fill the lines from the saved stock plan (stock_plan_view): what to issue each field worker this week, less what
    # they hold. Give this or lines, not both.
    from_forecast={"type": "boolean"},
    item_id=ID,
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)

_DISTRIBUTION_CONFIRM_DATA = _data_with(
    ("lines",),
    confirmed_on=_DATE,
    lines={
        "type": "array",
        "minItems": 1,
        "items": _data_with(
            ("quantity_given",),
            # A line of the plan, by its id. Leave it out for a handout nobody planned; then name the
            # place (to_supply_point_id or connect_username) and quantity_unit.
            line_id=ID,
            to_supply_point_id=ID,
            connect_username={"type": "string"},
            item_id=ID,
            batch={"type": "string"},
            quantity_given={"type": ["number", "string"], "minimum": 0},
            quantity_unit={"type": "string", "minLength": 1},
        ),
    },
    # The message the confirmation was read from, kept as the run's evidence.
    message_text={"type": "string"},
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
)


@register_operation(
    name="distribution_plan",
    summary=(
        "Plan a handout run that has not happened: which store it leaves, who is to get how much. "
        "Nothing moves in the ledger; the planned quantities count as committed until the run is "
        "confirmed. Give lines, or from_forecast to fill them from the saved stock plan (the per-worker "
        "what-to-issue of stock_plan_view; the flag keeps its old name). Confirm it with distribution_confirm."
    ),
    input_schema=obj({"data": _DISTRIBUTION_PLAN_DATA}, required=("data",)),
    is_write=True,
)
def distribution_plan(access, data):
    return record(access.plan_distribution(data))


@register_operation(
    name="distribution_confirm",
    summary=(
        "Say what was actually handed out on a planned run (from a WhatsApp message, a photo of a paper "
        "list, a form, or the plan as it stood). Each line you confirm posts a movement for the quantity "
        "GIVEN, which may differ from the plan: the difference is shown, not hidden. Lines you leave out "
        "stay planned. Add a line without line_id for a handout nobody planned. Pass the message as "
        "message_text to keep it as evidence; attach a photo with document_attach and distribution_id."
    ),
    input_schema=obj(
        {"distribution_id": ID, "data": _DISTRIBUTION_CONFIRM_DATA}, required=("distribution_id", "data")
    ),
    is_write=True,
)
def distribution_confirm(access, distribution_id, data):
    return record(access.confirm_distribution(distribution_id, data))


@register_operation(
    name="distribution_receipt_confirm",
    summary=(
        "The other side of a handout: the person it went to (a field worker or facility) says how much "
        "reached them. Kept beside what the giver said was given, so a gap between the two is visible."
    ),
    input_schema=obj(
        {
            "line_id": ID,
            "data": _data_with(
                ("quantity_received",),
                quantity_received={"type": ["number", "string"], "minimum": 0},
                received_on=_DATE,
                received_by={"type": "string", "maxLength": 150},
            ),
        },
        required=("line_id", "data"),
    ),
    is_write=True,
)
def distribution_receipt_confirm(access, line_id, data):
    return record(access.confirm_distribution_receipt(line_id, data))


@register_operation(
    name="distribution_receipt_confirm_all",
    summary=(
        "Confirm receipt for a whole handout in one step: every line that was given and not yet confirmed "
        "received counts as received exactly as given, except the lines named in exceptions "
        "({line_id: quantity actually received}). Lines already confirmed are left alone."
    ),
    input_schema=obj(
        {
            "distribution_id": ID,
            "exceptions": {
                "type": "object",
                "additionalProperties": {"type": ["number", "string"], "minimum": 0},
            },
            "received_by": {"type": "string", "maxLength": 150},
        },
        required=("distribution_id",),
    ),
    is_write=True,
)
def distribution_receipt_confirm_all(access, distribution_id, exceptions=None, received_by=""):
    from django.db import transaction

    from connect_labs.supply_chain.models import Distribution

    run = Distribution.objects.filter(program_id=access._require_program(), pk=distribution_id).first()
    if run is None:
        raise ValueError(f"distribution {distribution_id} does not exist in this program")
    exceptions = {str(k): v for k, v in (exceptions or {}).items()}
    unknown = set(exceptions) - {str(line.pk) for line in run.lines.all()}
    if unknown:
        raise ValueError(f"lines {', '.join(sorted(unknown))} are not on this handout")
    with transaction.atomic():
        for line in run.lines.all():
            if line.quantity_received is not None or line.quantity_given is None or line.quantity_given <= 0:
                continue
            quantity = exceptions.get(str(line.pk), line.quantity_given)
            data = {"quantity_received": quantity}
            if received_by:
                data["received_by"] = received_by
            access.confirm_distribution_receipt(line.pk, data)
    return record(Distribution.objects.get(pk=distribution_id))


@register_operation(
    name="distribution_receipts_confirm",
    summary=(
        "One person confirms everything they were handed at once: several handout lines, which may be different "
        "products and so different handouts, all to the same place. Each line keeps what the giver said was given "
        "beside what the receiver says arrived. All of them are recorded, or none."
    ),
    input_schema=obj(
        {
            "data": _data_with(
                ("lines",),
                lines={
                    "type": "array",
                    "minItems": 1,
                    "items": obj(
                        {"line_id": ID, "quantity_received": {"type": ["number", "string"], "minimum": 0}},
                        required=("line_id", "quantity_received"),
                    ),
                },
                received_on=_DATE,
                received_by={"type": "string", "maxLength": 150},
            ),
        },
        required=("data",),
    ),
    is_write=True,
)
def distribution_receipts_confirm(access, data):
    from django.db import transaction

    from connect_labs.supply_chain.models import DistributionLine

    ids = [line["line_id"] for line in data["lines"]]
    if len(set(ids)) != len(ids):
        raise ValueError("a line is named twice")
    places = set(
        DistributionLine.objects.filter(distribution__program_id=access._require_program(), pk__in=ids).values_list(
            "to_supply_point_id", flat=True
        )
    )
    if len(places) > 1:
        raise ValueError("these lines went to different places; each place confirms its own")
    shared = {k: data[k] for k in ("received_on", "received_by") if data.get(k)}
    with transaction.atomic():
        runs = [
            access.confirm_distribution_receipt(
                line["line_id"], {**shared, "quantity_received": line["quantity_received"]}
            )
            for line in data["lines"]
        ]
    return record(runs[0])


def _pack_of(item, commodity):
    """The carton size of a handed-out product: {base, pack, per_pack}, from the trade item else the product."""
    for source in (item, commodity):
        if source is not None and source.base_per_pack and source.base_unit and source.pack_unit:
            return {"base": source.base_unit, "pack": source.pack_unit, "per_pack": source.base_per_pack}
    return None


@register_operation(
    name="distribution_message_match",
    summary=(
        "Read a handout message (a pasted WhatsApp text or email: one 'Place - N cartons' per line) and "
        "match it against a planned run. A line counted in sachets where the plan is in cartons (or the "
        "reverse) is converted with the product's carton size when the size is known and the sum is exact; "
        "otherwise it is flagged. Returns, per planned line, what the message says was given and "
        "the difference from the plan, plus names it could not place and lines it could not read. Writes "
        "nothing: confirm what it found with distribution_confirm. Do not use it for a photo; read the photo "
        "yourself and call distribution_confirm."
    ),
    input_schema=obj(
        {"distribution_id": ID, "text": {"type": "string", "minLength": 1}}, required=("distribution_id", "text")
    ),
)
def distribution_message_match(access, distribution_id, text):
    from connect_labs.supply_chain.distribution import messages

    run = access.get_distribution(distribution_id)
    if run is None:
        raise ValueError(f"distribution {distribution_id} does not exist in this program")
    read = messages.read_message(text)
    planned = [
        {
            "line_id": line.pk,
            "name": line.to_supply_point.name,
            "quantity": line.quantity,
            "unit": line.quantity_unit,
            "pack": _pack_of(line.item, run.commodity),
        }
        for line in run.lines.select_related("to_supply_point", "item")
        if not line.is_confirmed
    ]
    matched = messages.match_to_plan(read["entries"], planned)

    def plain(row):
        out = {k: (quantity_digits(v) if hasattr(v, "quantize") else v) for k, v in row.items()}
        if row.get("converted_from"):
            was = row["converted_from"]
            out["converted_from"] = {**was, "quantity": quantity_digits(was["quantity"])}
            out["converted_text"] = (
                f"{quantity_digits(was['quantity'])} {was['unit']}s at {was['per_pack']} to the "
                f"{row['unit']} is {quantity_digits(row['given'])} {row['unit']}s"
            )
        gap = row.get("difference")
        if gap:
            out["difference_text"] = f"{quantity_digits(abs(gap))} {'fewer' if gap < 0 else 'more'} than planned"
        return out

    return {
        "distribution_id": run.pk,
        "lines": [plain(row) for row in matched["lines"]],
        "extras": [plain(row) for row in matched["extras"]],
        "unread": read["unread"],
    }


# ---- derived reads ----------------------------------------------------


@register_operation(
    name="stock_on_hand",
    summary=(
        "What is at one supply point: the ledger balance, the last reported count, and the variance. "
        "Both are returned because they routinely disagree and the disagreement is the finding; "
        "`basis` says which to plan on. A variance whose units cannot be reconciled comes back "
        "unconfirmed."
    ),
    input_schema=obj(
        {"supply_point_id": ID, "item_id": ID, "unit": {"type": "string"}, "as_of": _DATE},
        required=("supply_point_id",),
    ),
)
def stock_on_hand(access, supply_point_id, item_id=None, unit=None, as_of=None):
    point = access._require_supply_point(supply_point_id)
    item = access._resolve_item(item_id)
    result = soh.stock_on_hand(access.program_id, point, item=item, unit=unit, on_date=_day(as_of))
    return {
        "supply_point_id": point.pk,
        "ledger": figure(result["ledger"]),
        "ledger_on_count_day": figure(result["ledger_on_count_day"]) if result["ledger_on_count_day"] else None,
        "reported": figure(result["reported"]) if result["reported"] else None,
        "variance": figure(result["variance"]) if result["variance"] else None,
        "basis": result["basis"],
        "as_of": result["as_of"].isoformat() if result["as_of"] else None,
        "reported_kind": result["reported_kind"],
        "reported_source": result["reported_source"],
    }


@register_operation(
    name="stock_position",
    summary=(
        "The four figures that are not the same figure: on hand, in transit, committed and available. "
        "In-transit stock is real but it is NOT cover. Committed is allocated but not yet moved, so "
        "the same carton is not promised twice."
    ),
    input_schema=obj({"supply_point_id": ID, "item_id": ID}, required=("supply_point_id",)),
)
def stock_position(access, supply_point_id, item_id=None):
    point = access._require_supply_point(supply_point_id)
    item = access._resolve_item(item_id)
    position = ledger.position(access.program_id, point, item=item)
    return {"supply_point_id": point.pk, **{key: figure(value) for key, value in position.items()}}


@register_operation(
    name="stock_by_batch",
    summary=(
        "What is held at a supply point, per batch, soonest expiry first — the "
        "first-expired-first-out issue order, and the index a recall needs to name which "
        "location received which lot. A batch with no stated expiry sorts last rather than "
        "sorting as though it never expires."
    ),
    input_schema=obj({"supply_point_id": ID, "item_id": ID}, required=("supply_point_id",)),
)
def stock_by_batch(access, supply_point_id, item_id=None):
    point = access._require_supply_point(supply_point_id)
    item = access._resolve_item(item_id)
    rows = ledger.balance_by_batch(access.program_id, point, item=item)
    return [
        {
            "batch": row["batch"],
            "expiry": row["expiry"].isoformat() if row["expiry"] else None,
            "quantity": str(row["quantity"]),
            "unit": row["unit"],
        }
        for row in rows
    ]


@register_operation(
    name="resupply_plan",
    summary=(
        "Consumption rate and cover for one supply point: average monthly consumption, months of "
        "stock, days to stockout, reorder point, and how much to send. restocked_from says who acts "
        "on it: supply_point -- sent from the point above; supplier -- reordered, the top of the "
        "network. An AMC over a window shorter than 7 days is refused as unconfirmed. `status` "
        "classifies against the point's own band and recommends nothing."
    ),
    input_schema=obj(
        {
            "supply_point_id": ID,
            "item_id": ID,
            "window_days": {
                "type": "integer",
                "minimum": 1,
                "maximum": 730,
                "description": resupply.WINDOW_DAYS_HELP,
            },
        },
        required=("supply_point_id",),
    ),
)
def resupply_plan(access, supply_point_id, item_id=None, window_days=None):
    point = access._require_supply_point(supply_point_id)
    item = access._resolve_item(item_id)
    plan = resupply.plan(access.program_id, point, item=item, window_days=window_days)
    return {
        "supply_point_id": point.pk,
        "restocked_from": resupply.restocked_from(point),
        "amc_window_days": plan["amc_window_days"],
        "amc_basis": plan["amc_basis"],
        "status": plan["status"],
        "min_months_of_stock": str(plan["min_months_of_stock"]) if plan["min_months_of_stock"] is not None else None,
        "max_months_of_stock": str(plan["max_months_of_stock"]) if plan["max_months_of_stock"] is not None else None,
        **{
            key: _plain(plan[key])
            for key in ("on_hand", "amc", "months_of_stock", "days_to_stockout", "reorder_point", "resupply_quantity")
        },
    }


@register_operation(
    name="network_stock",
    summary=(
        "Stock on hand and cover across a whole network — every field worker on an opportunity, or "
        "every store in a program. A point whose figure cannot be computed appears carrying its "
        "reason, never as a zero and never omitted. Orders still to arrive at a point are listed "
        "beside it (expected_inbound) and never counted as cover."
    ),
    input_schema=obj(
        {
            "opportunity_id": ID,
            "item_id": ID,
            "kind": {"enum": list(records.SUPPLY_POINT_KINDS)},
            "as_of": _DATE,
            "window_days": {
                "type": "integer",
                "minimum": 1,
                "maximum": 730,
                "description": resupply.WINDOW_DAYS_HELP,
            },
        }
    ),
)
def network_stock(access, opportunity_id=None, item_id=None, kind=None, as_of=None, window_days=None):
    return network_stock_payload(
        access, opportunity_id=opportunity_id, item_id=item_id, kind=kind, as_of=_day(as_of), window_days=window_days
    )


def network_stock_payload(
    access,
    opportunity_id=None,
    item_id=None,
    kind=None,
    window_days=None,
    several_items="summed",
    per_point=False,
    as_of=None,
):
    """The network_stock operation's answer. `several_items="refuse"` is the Stock page's (network.network_stock)."""
    item = access._resolve_item(item_id)
    rows = network.network_stock(
        access.program_id,
        opportunity_id=opportunity_id,
        item=item,
        kind=kind,
        on_date=as_of,
        window_days=window_days,
        several_items=several_items,
        per_point=per_point,
    )
    return {
        "summary": network.summarise(rows),
        "points": [
            {
                **{
                    key: row[key]
                    for key in (
                        "supply_point_id",
                        "name",
                        "kind",
                        "connect_username",
                        "admin_area",
                        "opportunity_id",
                        "status",
                        "restocked_from",
                    )
                },
                "reported_on": row["reported_on"].isoformat() if row["reported_on"] else None,
                "reported_kind": row["reported_kind"],
                "amc_basis": row["amc_basis"],
                "amc_window_days": row["amc_window_days"],
                "rate_days": row["rate_days"],
                "item_id": row["item_id"],
                "counted_in_base": row["counted_in_base"],
                "expected_inbound": [
                    {
                        **expected,
                        "outstanding": _plain(expected["outstanding"]),
                        "expected_on": expected["expected_on"].isoformat() if expected["expected_on"] else None,
                    }
                    for expected in row["expected_inbound"]
                ],
                "last_receipt": (
                    {
                        "reference": row["last_receipt"]["reference"],
                        "received_on": row["last_receipt"]["received_on"].isoformat(),
                        "added": _plain(row["last_receipt"]["added"]),
                        "months_before": _plain(row["last_receipt"]["months_before"]),
                    }
                    if row.get("last_receipt")
                    else None
                ),
                "min_months_of_stock": (
                    str(row["min_months_of_stock"]) if row["min_months_of_stock"] is not None else None
                ),
                "max_months_of_stock": (
                    str(row["max_months_of_stock"]) if row["max_months_of_stock"] is not None else None
                ),
                **{
                    key: _plain(row[key])
                    for key in (
                        "on_hand",
                        "on_hand_in_base",
                        "reported",
                        "amc",
                        "amc_in_display_unit",
                        "months_of_stock",
                        "days_to_stockout",
                        "resupply_quantity",
                    )
                },
            }
            for row in rows
        ],
    }


def _plain(value):
    """A derived figure on the wire, whatever kind it is.

    Quantities and money go through `figure`; a bare Decimal (months of
    stock, days to stockout) becomes a string for the same reason money
    does, and None stays None.
    """
    from decimal import Decimal

    if value is None:
        return None
    if isinstance(value, Decimal):
        return str(value.quantize(Decimal("0.01")))
    return figure(value)


@register_operation(
    name="stock_report_ingest",
    summary=(
        "Record worker-reported stock figures from a CommCare deliver form. Idempotent on "
        "form_submission_id. A username with no user_held supply point comes back in `unmatched` "
        "rather than creating one — pass create_missing_points only when the usernames are known "
        "good. Every row lands as a self_reported count beside the ledger; it does not move it. "
        "Labs-only programs and opportunities only until the product owner says otherwise."
    ),
    input_schema=obj(
        {
            "rows": {
                "type": "array",
                "minItems": 1,
                "items": _data_with(
                    ("connect_username", "quantity", "counted_on"),
                    connect_username={"type": "string"},
                    quantity={"anyOf": [{"type": "string"}, {"type": "number", "minimum": 0}]},
                    counted_on=_DATE,
                    batch={"type": "string"},
                    form_submission_id={"type": "string"},
                    visit_id={"type": "string"},
                ),
            },
            "commodity_slug": {"type": "string", "minLength": 1},
            "quantity_unit": {"type": "string", "minLength": 1},
            "opportunity_id": ID,
            "item_id": ID,
            "create_missing_points": {"type": "boolean"},
        },
        required=("rows", "commodity_slug", "quantity_unit", "opportunity_id"),
    ),
    is_write=True,
    internal=True,
)
def stock_report_ingest(
    access,
    rows,
    commodity_slug,
    quantity_unit,
    opportunity_id,
    item_id=None,
    create_missing_points=False,
):
    from connect_labs.supply_chain import scopes
    from connect_labs.supply_chain.stock.services import ingest

    # Before any write, as visit_consumption_ingest: these rows are read from
    # an opportunity's visits, and only a labs-only opportunity of a labs-only
    # programme may be read into the ledger until the product owner says otherwise.
    scopes.require_synthetic(access.program_id, "record worker stock reports")
    scopes.require_programme_opportunity(access.program_id, opportunity_id)
    return ingest.ingest_stock_reports(
        access,
        rows=rows,
        commodity_slug=commodity_slug,
        quantity_unit=quantity_unit,
        opportunity_id=opportunity_id,
        item_id=item_id,
        create_missing_points=create_missing_points,
    )
