"""Fulfilment operations: organisations, and the contract that names who is buying.

Registered into the one registry in operations.py, so the HTTP API and the
MCP server both get them without a second list to keep in step.

These replace the old `purchase_record` / `purchase_list` pair. A purchase
collapsed three different facts with three different dates -- a commitment, a
bill and a settlement -- into one row, which meant the system could not
answer "what have we committed but not paid", and could not represent the
arrangement this tier exists for: somebody else raising the purchase order.
"""

from connect_labs.supply_chain import records
from connect_labs.supply_chain.operations import (
    _CONTRACT_DATA,
    _CONTRACT_DATA_CREATE,
    ID,
    MONEY,
    MONEY_NONZERO,
    QUANTITY,
    _data_with,
    figure,
    obj,
    record,
    register_operation,
)

# The schema describes LabsOrg's own fields and nothing else. It used to
# REQUIRE a `kind` (programme_org | partner_org | supplier | agency) and accept
# a `roles` list, neither of which LabsOrg has: the schema enum-checked the
# value and `_columns()` then dropped it, so a caller got a 200 and their value
# went nowhere. `kind` was the per-programme role crammed onto the
# organisation, and it now lives on the purchase that has it
# (`Contract.buyer_of_record`) -- an organisation is not a partner in general,
# it is the partner on a particular contract.
_ORG_DATA = _data_with(
    ("slug", "name"),
    slug={"type": "string", "minLength": 1},
    name={"type": "string", "minLength": 1},
    short_name={"type": "string"},
    country={"type": "string", "maxLength": 2},
    connect_organization_id=ID,
    connect_organization_slug={"type": "string"},
    aliases={"type": "array", "items": {"type": "string"}},
    notes={"type": "string"},
)


# ---- organisations -----------------------------------------------------


@register_operation(
    name="org_merge",
    summary=(
        "Merge two organisation rows that turn out to be one organisation: every reference moves to "
        "the one you keep, the merged-away slug is kept as an alias, and the empty row is deleted. "
        "Refused when the two are linked to different Connect organisations. Only Dimagi staff, or "
        "someone who administers BOTH organisations, may merge; a labs-only (synthetic) organisation "
        "only by staff."
    ),
    input_schema=obj({"keep_id": ID, "merge_id": ID}, required=("keep_id", "merge_id")),
    is_write=True,
)
def org_merge(access, keep_id, merge_id):
    from connect_labs.labs.models import LabsOrg
    from connect_labs.labs.org_merge import merge_orgs
    from connect_labs.supply_chain.org_access import require_merge

    keep = LabsOrg.objects.filter(pk=keep_id).first()
    merge = LabsOrg.objects.filter(pk=merge_id).first()
    if keep is not None and merge is not None:
        # A merge moves every reference AND every membership onto `keep`, so
        # merging your own row into someone else's was a takeover (#2435 review, S1).
        require_merge(access, keep, merge)
    return merge_orgs(keep_id=keep_id, merge_id=merge_id)


@register_operation(
    name="org_list",
    summary=(
        "List the organisations on file — us, local implementing partners, procurement "
        "agencies. There are hundreds, so pass `search`: a case-insensitive part of a name, "
        "short name, slug or alias. Read this before creating a contract: the buyer of record must be "
        "one of them. Organisations are labs-wide, not per program: an organisation "
        "is the same body wherever it appears."
    ),
    input_schema=obj({"search": {"type": "string"}}),
)
def org_list(access, search=None):
    orgs = access.list_orgs()
    word = (search or "").strip().lower()
    if word:
        orgs = [
            o
            for o in orgs
            if any(word in (v or "").lower() for v in (o.name, o.short_name, o.slug, *(o.aliases or [])))
        ]
    return [record(o) for o in orgs]


@register_operation(
    name="org_upsert",
    summary=(
        "Create or update an organisation by slug. Set connect_organization_id to bind it to a "
        "Connect organisation, which is what lets that partner's own staff sign in and record their "
        "own shipments, receipts and stock counts. Unbound still works — we record on their behalf."
    ),
    input_schema=obj({"data": _ORG_DATA}, required=("data",)),
    is_write=True,
)
def org_upsert(access, data):
    return record(access.upsert_org(data))


# ---- contracts ---------------------------------------------------------


@register_operation(
    name="contract_list",
    summary=(
        "List contracts for this program, optionally filtered by tender or status. "
        "A contract is a commitment; an award is only a decision, and the two are "
        "separate because the organisation that decides is often not the one that buys."
    ),
    input_schema=obj({"tender_id": ID, "status": {"enum": list(records.CONTRACT_STATUSES)}}),
)
def contract_list(access, tender_id=None, status=None):
    return [record(c) for c in access.list_contracts(tender_id=tender_id, status=status)]


@register_operation(
    name="contract_get",
    summary="Fetch one contract, with its buyer of record, price build-up and duty-relief state.",
    input_schema=obj({"contract_id": ID}, required=("contract_id",)),
)
def contract_get(access, contract_id):
    return record(access.get_contract(contract_id))


@register_operation(
    name="contract_create",
    summary=(
        "Record a contract or purchase order. buyer_of_record is required and has no default: import "
        "duty and VAT depend on who imports. Set duty_relief_claimed only alongside a duty_exemption "
        "document. source is required — it says who told you. consideration is priced (the default), "
        "in_kind for a donation, or bundled for goods paid out of something else such as a setup fee; "
        "only a priced contract takes a unit price."
    ),
    input_schema=obj({"data": _CONTRACT_DATA_CREATE}, required=("data",)),
    is_write=True,
)
def contract_create(access, data):
    return record(access.create_contract(data))


@register_operation(
    name="contract_update",
    summary=(
        "Update a contract — typically to record the purchase-order reference once the "
        "buyer supplies it, to attach the duty-exemption document, or to move its status "
        "as goods arrive."
    ),
    input_schema=obj({"contract_id": ID, "data": _CONTRACT_DATA}, required=("contract_id", "data")),
    is_write=True,
)
def contract_update(access, contract_id, data):
    return record(access.update_contract(contract_id, data))


# ---- shipments, receipts, invoices, documents --------------------------
#
# These are the operations a local partner uses when the partner is the buyer
# of record. They are the SAME operations we use -- what differs is `source`
# and `recorded_by_org` on the row. A partner-only write path would be a
# second set of rules to keep in step, and a second place for a bug to hide.

_DATE = {"type": "string", "format": "date"}

_SHIPMENT_LINE = _data_with(
    ("quantity", "quantity_unit"),
    item_id=ID,
    batch={"type": "string"},
    expiry=_DATE,
    quantity=QUANTITY,
    quantity_unit={"type": "string", "minLength": 1},
)

_SHIPMENT_DATA = _data_with(
    ("contract_id", "source"),
    contract_id=ID,
    reference={"type": "string"},
    sscc={"type": "string", "maxLength": 18},
    status={"enum": list(records.SHIPMENT_STATUSES)},
    dispatched_on=_DATE,
    expected_on=_DATE,
    carrier={"type": "string"},
    lines={"type": "array", "items": _SHIPMENT_LINE},
    # What it needs to clear, and who owes each. Sent whole on an update: the
    # list IS the requirement, so a partial merge could not remove one.
    note={"type": "string"},
    required_documents={
        "type": "array",
        "items": _data_with(
            ("kind", "owed_by_org_id"),
            _open=True,
            kind={"enum": list(records.DOCUMENT_KINDS)},
            owed_by_org_id=ID,
        ),
    },
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
)

# An update moves what changed and nothing else. It need not restate the
# order it belongs to, and it cannot change who told us: the record's `source`
# is who FIRST told us; who told us THIS change is the call's own `source`
# (with its sender), kept in the record's history. Requiring both here made a
# forwarder's one-line ETA slip re-send the order and overwrite "the supplier
# told us" with "a partner told us" (docs/superpowers/specs/
# 2026-10-02-supply-tracking-reality.md, ruling 8). `contract_id` and `source`
# stay accepted when they repeat what the record holds -- older callers send
# them -- and a different value is refused by the repository, never applied
# and never silently dropped. `recorded_by_org_id` is not taken at all, so no
# provenance stamping reaches an update.
_UPDATE_OMITS = ("recorded_by_org_id",)


def _update_of(schema: dict) -> dict:
    properties = {k: v for k, v in schema["properties"].items() if k not in _UPDATE_OMITS}
    for key, words in (
        ("contract_id", "Optional; if given, must be the order this record is already on."),
        (
            "source",
            "Optional; if given, must be the record's own (who first told us). Who told you THIS "
            "change is the call's source.sender.",
        ),
    ):
        if key in properties:
            properties[key] = {**properties[key], "description": words}
    return {**schema, "properties": properties, "required": []}


_SHIPMENT_UPDATE = _update_of(_SHIPMENT_DATA)

_CHARGE_DATA = _data_with(
    ("shipment_id", "kind", "payee_org_id", "amount", "source"),
    shipment_id=ID,
    kind={"enum": list(records.CHARGE_KINDS)},
    payee_org_id=ID,
    amount=MONEY_NONZERO,
    currency={"type": "string", "minLength": 3, "maxLength": 3},
    fx_rate_to_usd=MONEY_NONZERO,
    paid_on=_DATE,
    note={"type": "string"},
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
)

_RECEIPT_DATA = _data_with(
    ("supply_point_id", "received_on", "lines", "source"),
    contract_id=ID,
    shipment_id=ID,
    supply_point_id=ID,
    commodity_slug={"type": "string", "minLength": 1},
    reference={"type": "string"},
    received_on=_DATE,
    # The person who signed for the goods, by name.
    received_by={"type": "string", "maxLength": 120},
    lines={
        "type": "array",
        "minItems": 1,
        "items": _data_with(
            ("quantity_accepted", "quantity_unit"),
            item_id=ID,
            batch={"type": "string"},
            expiry=_DATE,
            # Zero accepted is a real receipt: the consignment arrived and
            # was refused in full.
            quantity_accepted={"anyOf": [{"type": "string"}, {"type": "number", "minimum": 0}]},
            quantity_rejected={"anyOf": [{"type": "string"}, {"type": "number", "minimum": 0}]},
            rejection_reason={"type": "string"},
            quantity_unit={"type": "string", "minLength": 1},
        ),
    },
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)

_INVOICE_DATA = _data_with(
    ("contract_id", "source"),
    contract_id=ID,
    reference={"type": "string"},
    issued_on=_DATE,
    status={"enum": list(records.INVOICE_STATUSES)},
    # Who billed: the supplier (the default), or the partner billing us to be reimbursed.
    direction={"enum": list(records.INVOICE_DIRECTIONS)},
    # The day the invoice reached whoever has to pay it.
    received_on=_DATE,
    currency={"type": "string", "minLength": 3, "maxLength": 3},
    amount=MONEY_NONZERO,
    quantity_billed=QUANTITY,
    quantity_unit={"type": "string"},
    # What the invoice charges per quantity_unit, and its freight line. With
    # them the order page can say the bill is above the contract.
    unit_price=MONEY_NONZERO,
    freight_amount=MONEY,
    # Payments the invoice itself says it received -- a "less advance
    # received" line. Each is matched to this invoice and counts as confirmed
    # by the payee on the invoice's date: the supplier's own document says so.
    acknowledges_payment_ids={"type": "array", "items": ID},
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)

_INVOICE_UPDATE = _update_of(_INVOICE_DATA)

# Against the order, or against one of its invoices. An advance is paid on a
# pro-forma before any invoice exists, so it names the contract; an invoice
# that later acknowledges it is matched then (`acknowledges_payment_ids`).
_PAYMENT_DATA = _data_with(
    ("paid_on", "amount", "source"),
    contract_id=ID,
    invoice_id=ID,
    paid_on=_DATE,
    amount=MONEY_NONZERO,
    currency={"type": "string", "minLength": 3, "maxLength": 3},
    method={"type": "string"},
    reference={"type": "string"},
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    note={"type": "string"},
)
_PAYMENT_DATA["anyOf"] = [{"required": ["contract_id"]}, {"required": ["invoice_id"]}]

_DOCUMENT_DATA = _data_with(
    ("kind", "source"),
    kind={"enum": list(records.DOCUMENT_KINDS)},
    title={"type": "string"},
    filename={"type": "string"},
    content_type={"type": "string"},
    content_base64={"type": "string"},
    external_url={"type": "string"},
    note={"type": "string"},
    # The days it holds for, when it has any (a duty exemption's period).
    valid_from=_DATE,
    valid_until=_DATE,
    source={"enum": list(records.SOURCES)},
    recorded_by_org_id=ID,
    # One `<name>_id` per thing a document can evidence, generated from the
    # single declaration. Written out by hand before, so adding a target
    # meant remembering this list too -- and forgetting it fails as
    # "additionalProperties" rather than as anything that names the cause.
    **{f"{name}_id": ID for name in records.DOCUMENT_LINKS},
)


@register_operation(
    name="shipment_list",
    summary="List dispatches against this program's contracts, with their lines and batches.",
    input_schema=obj({"contract_id": ID, "status": {"enum": list(records.SHIPMENT_STATUSES)}}),
)
def shipment_list(access, contract_id=None, status=None):
    return [record(s) for s in access.list_shipments(contract_id=contract_id, status=status)]


@register_operation(
    name="shipment_get",
    summary=(
        "Fetch one shipment with its lines, the documents it requires (and who owes each), the "
        "documents attached to it, and its status and expected date."
    ),
    input_schema=obj({"shipment_id": ID}, required=("shipment_id",)),
)
def shipment_get(access, shipment_id):
    shipment = access.get_shipment(shipment_id)
    return record(shipment) if shipment else None


@register_operation(
    name="shipment_record",
    summary=(
        "Record a dispatch. Lines carry batch and expiry, which a receipt later matches against. A "
        "shipment posts nothing to stock: goods in transit are real, but they are not cover."
    ),
    input_schema=obj({"data": _SHIPMENT_DATA}, required=("data",)),
    is_write=True,
)
def shipment_record(access, data):
    return record(access.record_shipment(data))


@register_operation(
    name="shipment_update",
    summary=(
        "Update a shipment — most often its status as it moves: dispatched, in_transit, "
        "at_customs, cleared, delivered. Everything from dispatched to cleared counts as "
        "in transit and stays out of stock on hand. Send only what changed: the order and who "
        "first told us stay as recorded, and who told you THIS is the call's source (with its sender)."
    ),
    input_schema=obj({"shipment_id": ID, "data": _SHIPMENT_UPDATE}, required=("shipment_id", "data")),
    is_write=True,
)
def shipment_update(access, shipment_id, data):
    return record(access.update_shipment(shipment_id, data))


@register_operation(
    name="charge_list",
    summary=(
        "List what was paid to land this program's consignments — customs fees, clearing agents, "
        "inland freight, storage — optionally for one shipment or one contract. Paid to somebody "
        "other than the supplier, so not part of the contract's price."
    ),
    input_schema=obj({"shipment_id": ID, "contract_id": ID}),
)
def charge_list(access, shipment_id=None, contract_id=None):
    return [record(c) for c in access.list_charges(shipment_id=shipment_id, contract_id=contract_id)]


@register_operation(
    name="charge_record",
    summary=(
        "Record a charge paid to land a shipment: customs_duty, customs_fee, clearing, inland_freight, "
        "storage or other, paid to payee_org_id (an organisation from org_list — customs, a clearing "
        "agent, a haulier). Give fx_rate_to_usd for a charge in local currency, or the contract's "
        "landed total cannot add it. Attach the receipt with document_attach and charge_id."
    ),
    input_schema=obj({"data": _CHARGE_DATA}, required=("data",)),
    is_write=True,
)
def charge_record(access, data):
    return record(access.record_charge(data))


@register_operation(
    name="receipt_list",
    summary="List goods received notes, with accepted and rejected quantities per batch.",
    input_schema=obj({"contract_id": ID, "supply_point_id": ID}),
)
def receipt_list(access, contract_id=None, supply_point_id=None):
    return [record(r) for r in access.list_receipts(contract_id=contract_id, supply_point_id=supply_point_id)]


@register_operation(
    name="receipt_record",
    summary=(
        "Record a goods received note — the event that brings stock into existence. Posts one "
        "movement per accepted line. Rejected quantity is kept on the line and never enters the "
        "ledger. Give commodity_slug when there is no contract to take it from."
    ),
    input_schema=obj({"data": _RECEIPT_DATA}, required=("data",)),
    is_write=True,
)
def receipt_record(access, data):
    return record(access.record_receipt(data))


@register_operation(
    name="invoice_list",
    summary="List supplier invoices against this program's contracts, with their payments.",
    input_schema=obj({"contract_id": ID, "status": {"enum": list(records.INVOICE_STATUSES)}}),
)
def invoice_list(access, contract_id=None, status=None):
    return [record(i) for i in access.list_invoices(contract_id=contract_id, status=status)]


@register_operation(
    name="invoice_record",
    summary=(
        "Record an invoice: a supplier's (the default), or -- when the partner bought on our quote -- the "
        "partner's invoice to us for reimbursement (direction=from_partner; it is not matched against the "
        "supplier's bills). Give quantity_billed so the three-way match can compare it "
        "with what actually arrived — an invoice for more than was received is the single most "
        "common discrepancy, and the only thing that catches it is that comparison. Give unit_price "
        "and freight_amount as billed, so a bill above the contract is flagged. When the invoice says "
        "it received an advance, name that payment in acknowledges_payment_ids."
    ),
    input_schema=obj({"data": _INVOICE_DATA}, required=("data",)),
    is_write=True,
)
def invoice_record(access, data):
    return record(access.record_invoice(data))


@register_operation(
    name="invoice_update",
    summary=(
        "Update an invoice — typically to query or reject it, or to record a figure it bills. Send "
        "only what changed: the order and who told us stay as first recorded."
    ),
    input_schema=obj({"invoice_id": ID, "data": _INVOICE_UPDATE}, required=("invoice_id", "data")),
    is_write=True,
)
def invoice_update(access, invoice_id, data):
    return record(access.update_invoice(invoice_id, data))


@register_operation(
    name="invoice_dispute",
    summary=(
        "Dispute an invoice with the supplier -- typically one billed above the agreed price. The invoice "
        "is marked queried and the reason is kept on it, dated, so the order shows it is disputed and "
        "why, and the history shows who disputed it. Nothing is sent to the supplier from here."
    ),
    input_schema=obj(
        {"invoice_id": ID, "reason": {"type": "string", "minLength": 1}, "disputed_on": _DATE},
        required=("invoice_id", "reason"),
    ),
    is_write=True,
)
def invoice_dispute(access, invoice_id, reason, disputed_on=None):
    from datetime import date

    from connect_labs.supply_chain.values import day_text

    invoice = access.get_invoice(invoice_id)
    if invoice is None:
        raise ValueError(f"invoice {invoice_id} not found")
    if invoice.status == "paid":
        raise ValueError("this invoice is paid in full; a dispute now is a claim on the supplier, not a query")
    day = date.fromisoformat(disputed_on) if disputed_on else date.today()
    line = f"Disputed {day_text(day)}: {reason.strip()}"
    note = f"{invoice.note}\n{line}" if (invoice.note or "").strip() else line
    return record(access.update_invoice(invoice_id, {"status": "queried", "note": note}))


@register_operation(
    name="payment_record",
    summary=(
        "Record a payment: against an invoice (invoice_id), or against the order before any invoice "
        "exists (contract_id) -- an advance paid on a pro-forma. An advance is matched to the invoice "
        "later, when the invoice acknowledges it (invoice_record's acknowledges_payment_ids). An "
        "invoice's status follows from what has been paid against it rather than being asserted, so "
        "'paid' cannot be true of an invoice with money outstanding."
    ),
    input_schema=obj({"data": _PAYMENT_DATA}, required=("data",)),
    is_write=True,
)
def payment_record(access, data):
    return record(access.record_payment(data))


@register_operation(
    name="payment_list",
    summary=(
        "List this program's payments, optionally for one order. invoice_id is null on an advance no "
        "invoice has acknowledged yet."
    ),
    input_schema=obj({"contract_id": ID}),
)
def payment_list(access, contract_id=None):
    return [record(p) for p in access.list_payments(contract_id=contract_id)]


@register_operation(
    name="contract_holds",
    summary=(
        "What an order is waiting on US for: a document a not-yet-received shipment needs that our side "
        "owes, and our open promises on the order. Empty when the next move is not ours."
    ),
    input_schema=obj({"contract_id": ID}, required=("contract_id",)),
)
def contract_holds(access, contract_id):
    from connect_labs.supply_chain.fulfilment.services.holds import holds_on_us

    return [hold.as_dict() for hold in holds_on_us(access._require_contract(contract_id))]


@register_operation(
    name="payment_confirm",
    summary=(
        "Record that the payee confirmed a payment arrived, on confirmed_on (today if omitted). Until "
        "then a payment older than a fortnight appears in checks_list as payment_unconfirmed. Not "
        "before the payment's own date."
    ),
    input_schema=obj({"payment_id": ID, "confirmed_on": _DATE}, required=("payment_id",)),
    is_write=True,
)
def payment_confirm(access, payment_id, confirmed_on=None):
    return record(access.confirm_payment(payment_id, confirmed_on=confirmed_on))


@register_operation(
    name="document_list",
    summary=(
        "List documents, optionally filtered by kind or by what they evidence. Two derivations "
        "depend on a document existing at all: a claimed duty relief, and a batch's conformity."
    ),
    input_schema=obj(
        {
            "kind": {"enum": list(records.DOCUMENT_KINDS)},
            # From the declaration, like the attach schema. Listed by hand,
            # this was the seventh place the same set of targets lived.
            **{f"{name}_id": ID for name in records.DOCUMENT_LINKS},
        }
    ),
)
def document_list(access, kind=None, **links):
    return [record(d) for d in access.list_documents(kind=kind, **links)]


@register_operation(
    name="document_attach",
    summary=(
        "Attach evidence: either upload the file as content_base64 or point at it with external_url. "
        "Give one, not both. Each upload is kept exactly as sent, so a later copy can be compared with the one a "
        "derivation used. Over 12 MB, store it elsewhere and use external_url. With no <thing>_id it "
        "is the program's own document: a duty_exemption attached that way, with valid_from and "
        "valid_until, is the program's duty exemption, and every tender and order whose nil duty rests "
        "on it reads it for an import inside those dates."
    ),
    input_schema=obj({"data": _DOCUMENT_DATA}, required=("data",)),
    is_write=True,
)
def document_attach(access, data):
    return record(access.attach_document(data))


# ---- derived reads -----------------------------------------------------


@register_operation(
    name="contract_landed_cost",
    summary=(
        "The all-in cost of a contract and the buyer it assumed. The buyer of record is an input, "
        "never a default: duty and VAT fall on the importer. A duty relief with no exemption document "
        "comes back unconfirmed, not zero. Charges paid to land its shipments (customs, clearing, inland "
        "freight) are itemised and added. On an order we import (by its Incoterm), clearing gives clearing & "
        "forwarding as {source: paid | estimate | not_recorded, amount}: an estimate (the tender's per-unit "
        "estimate times the quantity) is added to the total, a not-recorded one is not. "
        "duty_relief_unevidenced is true when the duty is nil on a relief no document on file shows. "
        "A contract whose consideration is in_kind or bundled has no "
        "goods cost and says why as {not_costed: reason} instead, with its charges still itemised. Set "
        "compare_buyers to cost it under all three."
    ),
    input_schema=obj({"contract_id": ID, "compare_buyers": {"type": "boolean"}}, required=("contract_id",)),
)
def contract_landed_cost(access, contract_id, compare_buyers=False):
    from connect_labs.supply_chain.fulfilment.services import landed

    contract = access._require_contract(contract_id)
    costed = landed.landed_total(contract)
    out = {
        "contract_id": contract.pk,
        "consideration": costed["consideration"],
        "buyer_of_record": costed["buyer_of_record"],
        "currency": costed["currency"],
        "duty_relief_claimed": costed["duty_relief_claimed"],
        "duty_relief_evidenced": costed["duty_relief_evidenced"],
        **{key: figure(costed[key]) for key in ("goods", "freight", "duty", "vat", "charges_total", "landed_total")},
        # Clearing & forwarding on an order we import: paid, our tender's
        # estimate (calculated), or not recorded. None when it is not ours.
        "clearing": (
            {"source": costed["clearing"]["source"], "amount": figure(costed["clearing"]["amount"])}
            if costed.get("clearing")
            else None
        ),
        # The duty is nil on a relief no document on file shows, so the total rests on it.
        "duty_relief_unevidenced": landed.relief_unevidenced(contract),
        # Paid to somebody other than the supplier to land the goods, one line
        # each, in the currency each was paid in.
        "charges": [
            {
                **charge,
                "amount": figure(charge["amount"]),
                "paid_on": charge["paid_on"].isoformat() if charge["paid_on"] else None,
                "fx_rate_to_usd": f"{charge['fx_rate_to_usd'].normalize():f}" if charge["fx_rate_to_usd"] else None,
                "restated": figure(charge["restated"]) if charge["restated"] else None,
            }
            for charge in costed["charges"]
        ],
    }
    if compare_buyers:
        out["by_buyer"] = {buyer: figure(value) for buyer, value in landed.compare_buyers(contract).items()}
    return out


@register_operation(
    name="contract_match",
    summary=(
        "The three-way match for a contract: ordered against received against invoiced, plus what is "
        "safe to pay now. Computed, never stored. payable_now is the value of what actually ARRIVED, "
        "never what was billed. A shortfall another contract was placed to buy (covers_shortfall_of_id) "
        "reads as status shortfall_covered, naming the covering orders in covered_by. An order on "
        "payment_terms advance reads as paid_in_advance until goods arrive, reports awaiting_delivery and "
        "advance_state (unpaid | part_paid | paid, from the payments recorded, never the terms alone), and "
        "reports what was paid for and refused (or never delivered, once closed) as recoverable -- "
        "never as over-invoiced. refused is what was refused on arrival, in the order's unit; when it is "
        "not zero, still_to_arrive is what has not arrived at all (outstanding stays ordered less accepted)."
    ),
    input_schema=obj({"contract_id": ID}, required=("contract_id",)),
)
def contract_match(access, contract_id):
    from connect_labs.supply_chain.fulfilment.services.match import three_way_match

    contract = access._require_contract(contract_id)
    matched = three_way_match(contract)
    return {
        "contract_id": matched["contract_id"],
        "currency": matched["currency"],
        "status": matched["status"],
        "matches": matched["matches"],
        "covered_by": matched["covered_by"],
        "payment_terms": matched["payment_terms"],
        "advance_state": matched["advance_state"],
        **{
            key: figure(matched[key]) if matched[key] is not None else None
            for key in (
                "ordered",
                "received",
                "invoiced",
                "outstanding",
                "still_to_arrive",
                "over_invoiced",
                "billed_amount",
                "paid_amount",
                "payable_now",
                "awaiting_delivery",
                "recoverable",
                "refused",
            )
        },
    }
