"""What an organisation can do through its update link, and the guard around it.

**No shadow write path.** Every action here turns into one ordinary operation
call -- the same `call_operation` the screens, the HTTP API and the MCP tools
use -- with `source="supplier_reported"` and `recorded_by_org_id` set to the
link's organisation. A partner is a party with the same operations (design doc
section 17.2); the link only decides which rows it may name.

**Two guards, deliberately redundant.** The public form offers only in-scope
rows, so a browser cannot pick another contract. `submit` checks again against
the link's own scope, re-read from the database, because the form is not the
only thing that could ever call it and because the page is unauthenticated: a
scope check that lives only in a form's queryset is one refactor away from
gone. Anything outside scope raises `OutOfScope` and nothing is written.

**Attributable.** Each write is recorded three ways: the row it produced
(`source`, `recorded_by_org`), an `UpdateLinkSubmission` naming the link, and
an audit-trail event (docs/AUDIT_LOGGING.md) carrying the link and the
organisation, since there is no user to attribute it to. A link sent to one
person also carries their PersonalID username on all three where the row can
hold it: who it was SENT to, not who is proven to have used it.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from connect_labs.audit_trail.models import Action
from connect_labs.audit_trail.service import record as audit_record
from connect_labs.labs.access.scopes import SYSTEM
from connect_labs.supply_chain import access_relations
from connect_labs.supply_chain import scopes as synthetic_scopes
from connect_labs.supply_chain.access_relations import Relation
from connect_labs.supply_chain.models import (
    AwardApproval,
    Contract,
    Item,
    Movement,
    Payment,
    Shipment,
    SupplyPoint,
)
from connect_labs.supply_chain.operations import call_operation
from connect_labs.supply_chain.update_links.models import UpdateLink, UpdateLinkSubmission
from connect_labs.supply_chain.values import (
    abbreviate_product,
    day_text,
    money_digits,
    possessive,
    quantity_digits,
    quantity_phrase,
)

SOURCE = "supplier_reported"

# The statuses a supplier may move a dispatch to. `planned` is ours: it is
# what an order looks like before anything has left.
SUPPLIER_SHIPMENT_STATUSES = ("dispatched", "in_transit", "at_customs", "cleared", "delivered", "lost")

# An order the supplier can confirm: one we placed. A draft is not an order
# yet -- a supplier confirming it would be accepting something nobody sent --
# and anything later has already moved past confirmation.
CONFIRMABLE = ("placed",)


class OutOfScope(ValueError):
    """The link does not cover this row, or the link is no longer valid.

    A ValueError so it reads as a refusal of the request rather than a crash,
    and its own type so a test (and a reader) can tell a scope refusal from an
    ordinary validation one.
    """


@dataclass
class Scope:
    """Everything a link may name, re-read from the database."""

    link: UpdateLink
    contracts: object
    supply_points: object
    items: object
    shipments: object
    payments: object
    # Approvals asked of the link's organisation, for it to answer itself.
    approvals: object = None
    # The orders the link's organisation SUPPLIES, as opposed to receives. A
    # partner's link covers the order so it can record what reached its store;
    # offering it "Record a dispatch" asked the partner to speak for the
    # distributor (the IPTSc render).
    supplied: object = None
    # The orders it may record goods received against. Every covered order on
    # a listed link (the issuer chose them); on a link that follows its
    # organisation, only those it buys or receives at a store it runs -- a
    # supplier does not record its own goods as received.
    received: object = None

    @property
    def follows_org(self) -> bool:
        return self.link.follows_org


# Orders a link that follows its organisation does not reach: a draft has not
# been sent to anybody, and a cancelled order has nothing left to record.
_NOT_YET_OR_NO_LONGER = ("draft", "cancelled")


def _org_contracts(program_id, org_id):
    """Orders involving the organisation, resolved now: it supplies them, buys
    them, or they are delivered to a store it runs. Nothing else -- not another
    order of the same supplier's that names some other organisation.

    Expressed through the relationship layer (`access_relations`): the supplier,
    buyer and receiver relations of a Contract, and not its tender-owner one, which
    a link has never covered. Pinned equal to the hand-written query this replaced
    by tests/test_access_relations_equivalence.py.
    """
    return access_relations.rows_for(
        Contract,
        [org_id],
        program_id=program_id,
        relations=(Relation.SUPPLIER, Relation.BUYER, Relation.RECEIVER),
        # Phase 2 widened RECEIVER (an order's partner_org, points below a managed one). A link keeps the
        # reach it always had: widening what a link can record against is a product decision, not this one.
        extended=False,
    ).exclude(status__in=_NOT_YET_OR_NO_LONGER)


def _org_points(program_id, org_id):
    # The same stores an issuer could tick: active, and not a field worker's
    # own holding.
    return SupplyPoint.objects.filter(program_id=program_id, managed_by_org_id=org_id, status="active").exclude(
        kind="user_held"
    )


def _receives(contract, org_id) -> bool:
    return contract.buyer_org_id == org_id or (
        contract.delivery_supply_point is not None and contract.delivery_supply_point.managed_by_org_id == org_id
    )


def scope_for(link) -> Scope:
    """The rows this link covers. Filtered by programme as well as by the link.

    A listed link's join rows are already programme-checked when it is issued;
    filtering again here costs nothing and means a row moved between
    programmes (which nothing does today) could not carry a link with it.

    A link that follows its organisation has no join rows: its scope is worked
    out here, from the programme's rows as they are NOW, at every request. An
    order created after the link was issued is covered the moment it exists.
    """
    program_id = link.program_id
    if link.follows_org:
        contracts = _org_contracts(program_id, link.org_id)
        points = _org_points(program_id, link.org_id)
        approvals = AwardApproval.objects.filter(award__tender__program_id=program_id, approver_org_id=link.org_id)
    else:
        contracts = Contract.objects.filter(program_id=program_id, update_links=link)
        points = SupplyPoint.objects.filter(program_id=program_id, update_links=link)
        approvals = AwardApproval.objects.filter(
            award__tender__program_id=program_id, update_links=link, approver_org_id=link.org_id
        )
    contracts = contracts.select_related("commodity", "item", "supplier__org__supplier_profile")
    approvals = approvals.select_related(
        "award__supplier__org__supplier_profile", "award__quote__item", "award__commodity", "approver_org"
    )

    # Products the link can name: what its contracts are for, and what has
    # ever rested at its supply points. Not the programme's catalogue -- the
    # link reads nothing outside its scope, product names included.
    point_ids = list(points.values_list("pk", flat=True))
    item_ids = set(contracts.exclude(item=None).values_list("item_id", flat=True))
    item_ids |= set(
        Movement.objects.filter(program_id=program_id)
        .filter(Q(to_supply_point_id__in=point_ids) | Q(from_supply_point_id__in=point_ids))
        .exclude(item=None)
        .values_list("item_id", flat=True)
    )
    items = Item.objects.filter(pk__in=item_ids).select_related("commodity")
    shipments = Shipment.objects.filter(contract__in=contracts).select_related("contract")
    rows = list(contracts.select_related("delivery_supply_point"))
    supplied = contracts.filter(pk__in=[c.pk for c in rows if _supplies(c, link.org_id)])
    if link.follows_org:
        received = contracts.filter(pk__in=[c.pk for c in rows if _receives(c, link.org_id)])
        # A payment is confirmed by whoever it was paid to: the supplier. A
        # buyer confirming a payment "received" would speak for the payee.
        payments = Payment.objects.filter(contract__in=supplied)
    else:
        received = contracts
        payments = Payment.objects.filter(contract__in=contracts)
    payments = payments.select_related("contract", "invoice")
    return Scope(link, contracts, points, items, shipments, payments, approvals, supplied, received)


def _supplies(contract, org_id) -> bool:
    """Whether the organisation is the one sending the goods on this order.

    Every supplier is a company with its own organisation, so this is that
    organisation and nobody else. (It used to fall back to "anyone not on
    the receiving end" for a supplier with no organisation; there is no such
    supplier any more.)
    """
    return contract.supplier.org_id == org_id


def _require(queryset, obj, what):
    if obj is None or not queryset.filter(pk=obj.pk).exists():
        raise OutOfScope(f"this link does not cover that {what}")
    return obj


def _unit(basis, item=None, contract=None):
    """The unit a quantity was given in, from the product's own ladder.

    The form asks "packs or single units?" rather than for a unit name, so a
    supplier cannot type "ctn" where the ledger holds "carton" and split one
    balance into two that never add up.
    """
    commodity = (item.commodity if item is not None else None) or (contract.commodity if contract else None)
    if basis == "base":
        unit = (item.base_unit if item else "") or (commodity.base_unit if commodity else "")
    else:
        unit = (
            (item.pack_unit if item else "")
            or (contract.quantity_unit if contract else "")
            or (commodity.pack_unit if commodity else "")
        )
    if not unit:
        raise ValueError(f"this product has no {'single' if basis == 'base' else 'pack'} unit on file")
    return unit


def _iso(value):
    return value.isoformat() if value else None


def _provenance(scope, contract=None):
    """Who told us: the supplier, or the partner the link was issued to.

    A link issued to the organisation that runs one of its supply points, or
    that is the buyer on one of its orders, belongs to a partner, and what it
    records is the partner's word. Every other link is a supplier's.

    A link that follows its organisation can cover both roles at once -- a
    distributor that also runs a store -- so a dispatch on an order it
    supplies is the supplier's word whatever else the link covers.
    """
    link = scope.link
    if contract is not None and scope.follows_org and scope.supplied.filter(pk=contract.pk).exists():
        return {"source": SOURCE, "recorded_by_org_id": link.org_id}
    is_partner = (
        scope.supply_points.filter(managed_by_org_id=link.org_id).exists()
        or scope.contracts.filter(buyer_org_id=link.org_id).exists()
    )
    return {"source": "partner_reported" if is_partner else SOURCE, "recorded_by_org_id": link.org_id}


def _drop_empty(data):
    return {key: value for key, value in data.items() if value not in (None, "")}


# ---- the actions -----------------------------------------------------------
#
# Each takes the scope and the form's cleaned data and returns
# (operation name, payload, audit action). None of them writes anything.


def _confirm_order(scope, data):
    contract = _require(scope.supplied, data.get("contract"), "order")
    if contract.status == "draft":
        raise ValueError(f"order {contract} has not been placed yet, so there is nothing to confirm")
    if contract.status not in CONFIRMABLE:
        raise ValueError(f"order {contract} is already {contract.status.replace('_', ' ')}")
    # A status change, not a new record: who recorded the order stays who
    # recorded it. The supplier's part is kept on the submission and the audit.
    payload = {"contract_id": contract.pk, "data": {"status": "confirmed"}}
    return "contract_update", payload, Action.UPDATE


def _confirm_payment(scope, data):
    payment = _require(scope.payments, data.get("payment"), "payment")
    received_on = data.get("received_on") or timezone.localdate()
    # The payee's own word, which is what payment_confirm records: the date
    # they say it arrived. Until it is set, payment_unconfirmed keeps firing.
    return "payment_confirm", {"payment_id": payment.pk, "confirmed_on": received_on.isoformat()}, Action.UPDATE


def _record_shipment(scope, data):
    contract = _require(scope.supplied, data.get("contract"), "order")
    status = data.get("status") or "dispatched"
    if status not in SUPPLIER_SHIPMENT_STATUSES:
        raise ValueError(f"a dispatch cannot be recorded as {status!r}")
    line = _drop_empty(
        {
            "item_id": contract.item_id,
            "batch": data.get("batch"),
            "expiry": _iso(data.get("expiry")),
            "quantity": str(data["quantity"]),
            "quantity_unit": _unit(data.get("unit_basis"), contract.item, contract),
        }
    )
    shipment = _drop_empty(
        {
            "contract_id": contract.pk,
            "reference": data.get("reference"),
            "status": status,
            "dispatched_on": _iso(data.get("dispatched_on")),
            "expected_on": _iso(data.get("expected_on")),
            "carrier": data.get("carrier"),
        }
    )
    return (
        "shipment_record",
        {"data": {**shipment, "lines": [line], **_provenance(scope, contract)}},
        Action.CREATE,
    )


def _update_shipment(scope, data):
    shipment = _require(scope.shipments.filter(contract__in=scope.supplied), data.get("shipment"), "dispatch")
    status = data.get("status")
    if status not in SUPPLIER_SHIPMENT_STATUSES:
        raise ValueError(f"a dispatch cannot be moved to {status!r}")
    changes = _drop_empty({"status": status, "expected_on": _iso(data.get("expected_on"))})
    payload = {
        "shipment_id": shipment.pk,
        # `contract_id` and `source` are required by the shipment schema on an
        # update too; neither is a change. Who recorded the dispatch stays who
        # recorded it; the supplier's part is on the submission and the audit.
        "data": {"contract_id": shipment.contract_id, "source": shipment.source, **changes},
    }
    return "shipment_update", payload, Action.UPDATE


def _record_receipt(scope, data):
    contract = _require(scope.received, data.get("contract"), "order")
    point = _require(scope.supply_points, data.get("supply_point"), "store")
    line = _drop_empty(
        {
            "item_id": contract.item_id,
            "batch": data.get("batch"),
            "expiry": _iso(data.get("expiry")),
            "quantity_accepted": str(data["quantity_accepted"]),
            "quantity_rejected": str(data["quantity_rejected"]) if data.get("quantity_rejected") else None,
            "rejection_reason": data.get("rejection_reason"),
            "quantity_unit": _unit(data.get("unit_basis"), contract.item, contract),
        }
    )
    shipment = _require(scope.shipments, data["shipment"], "dispatch") if data.get("shipment") else None
    receipt = _drop_empty(
        {
            "contract_id": contract.pk,
            "shipment_id": shipment.pk if shipment else None,
            "supply_point_id": point.pk,
            "reference": data.get("reference"),
            "received_on": _iso(data.get("received_on") or timezone.localdate()),
            "received_by": (data.get("received_by") or "").strip(),
        }
    )
    return "receipt_record", {"data": {**receipt, "lines": [line], **_provenance(scope)}}, Action.CREATE


def _record_stock_count(scope, data):
    point = _require(scope.supply_points, data.get("supply_point"), "store")
    item = _require(scope.items, data.get("item"), "product")
    count = _drop_empty(
        {
            "supply_point_id": point.pk,
            "item_id": item.pk,
            "commodity_slug": item.commodity.slug,
            "batch": data.get("batch"),
            # A physical count is an observation: it is kept beside the ledger
            # and the difference shows as a variance. A supplier cannot post an
            # override, which would rewrite our ledger on their word.
            "kind": "physical_count",
            "counted_on": _iso(data.get("counted_on") or timezone.localdate()),
            "quantity": str(data["quantity"]),
            "quantity_unit": _unit(data.get("unit_basis"), item),
            # Who the link was sent to, when it was sent to a person. The
            # count says whose word it is, beside the organisation's.
            "connect_username": scope.link.connect_username,
        }
    )
    return "stock_count_record", {"data": {**count, **_provenance(scope)}}, Action.CREATE


def _record_release(scope, data):
    source_point = _require(scope.supply_points, data.get("from_supply_point"), "store")
    destination = _require(scope.supply_points, data.get("to_supply_point"), "RUTF stock location")
    if source_point.pk == destination.pk:
        raise ValueError("a release has to go somewhere else: pick a different destination")
    item = _require(scope.items, data.get("item"), "product")
    movement = _drop_empty(
        {
            "kind": "transfer",
            "occurred_on": _iso(data.get("occurred_on") or timezone.localdate()),
            "from_supply_point_id": source_point.pk,
            "to_supply_point_id": destination.pk,
            "item_id": item.pk,
            "commodity_slug": item.commodity.slug,
            "batch": data.get("batch"),
            "quantity": str(data["quantity"]),
            "quantity_unit": _unit(data.get("unit_basis"), item),
            "reference": data.get("reference"),
        }
    )
    return "movement_record", {"data": {**movement, **_provenance(scope)}}, Action.CREATE


def _record_answer(scope, data):
    """The approver's own answer, through `approval_decide` as its own word."""
    approval = _require(scope.approvals, data.get("approval"), "approval")
    status = data.get("status")
    if status not in ("approved", "declined"):
        raise ValueError(f"an answer is approved or declined, not {status!r}")
    if not approval.is_pending:
        raise ValueError(f"this approval was already {approval.status} on {approval.decided_on}")
    payload = _drop_empty(
        {
            "approval_id": approval.pk,
            "status": status,
            "note": (data.get("note") or "").strip(),
            "via_update_link_id": scope.link.pk,
        }
    )
    return "approval_decide", payload, Action.UPDATE


def _confirm_handout(scope, data):
    """Whoever handed stock out says how much they gave, through `distribution_confirm`."""
    from connect_labs.supply_chain.update_links.forms import _handout_lines

    line = _require(_handout_lines(scope, given=False), data.get("line"), "handout")
    # More places on the same handout, already matched by name; each must still be one this link can speak to.
    waiting = {w.pk for w in _handout_lines(scope, given=False).filter(distribution_id=line.distribution_id)}
    others = [o for o in data.get("other_lines") or [] if o["line_id"] in waiting and o["line_id"] != line.pk]
    if len(others) != len(data.get("other_lines") or []):
        raise OutOfScope("one of those places is not on this handout")
    payload = {
        "distribution_id": line.distribution_id,
        "data": {
            "confirmed_on": _iso(data.get("handed_out_on") or timezone.localdate()),
            "lines": [{"line_id": line.pk, "quantity_given": str(data["quantity_given"])}]
            + [{"line_id": other["line_id"], "quantity_given": other["quantity_given"]} for other in others],
            **_provenance(scope),
        },
    }
    return "distribution_confirm", payload, Action.UPDATE


def _confirm_received(scope, data):
    """The receiver says how much reached them: the other side of the same handover."""
    from connect_labs.supply_chain.update_links.forms import _handout_lines

    line = _require(_handout_lines(scope, given=True), data.get("line"), "handout")
    payload = {
        "line_id": line.pk,
        "data": {
            "quantity_received": str(data["quantity_received"]),
            "received_on": _iso(data.get("received_on") or timezone.localdate()),
            # Who said it: the person the link was sent to, else the organisation behind it.
            "received_by": scope.link.connect_username or scope.link.org.name,
        },
    }
    return "distribution_receipt_confirm", payload, Action.UPDATE


def _confirm_bag(scope, data):
    """One worker says what reached them of everything handed over that day, product by product."""
    from connect_labs.supply_chain.update_links.forms import bag_lines

    mine = {line.pk for line in bag_lines(scope)}
    lines = data.get("lines") or []
    if not lines or {line["line_id"] for line in lines} != mine:
        raise OutOfScope("this hand-out has changed since the page was opened. Open the link again")
    payload = {
        "data": {
            "lines": [{**line, "quantity_received": str(line["quantity_received"])} for line in lines],
            "received_on": _iso(data.get("received_on") or timezone.localdate()),
            "received_by": scope.link.connect_username or scope.link.org.name,
        }
    }
    return "distribution_receipts_confirm", payload, Action.UPDATE


def _attach_answer_document(link, data, result):
    """The approver's signed letter -- uploaded, or linked -- held against the approval it records."""
    url = (data.get("document_url") or "").strip()
    content = data.get("document_content_base64") or ""
    if not (url or content) or not isinstance(result, dict):
        return
    where = (
        {
            "filename": data.get("document_filename") or "confirmation",
            "content_type": data.get("document_content_type") or "application/octet-stream",
            "content_base64": content,
        }
        if content
        else {"external_url": url}
    )
    call_operation(
        "document_attach",
        link_access(link),
        {
            "data": {
                "kind": "other",
                "title": f"{possessive(link.org.name)} signed confirmation",
                **where,
                "approval_id": result["id"],
                "source": "partner_reported",
                "recorded_by_org_id": link.org_id,
            }
        },
    )


def _receive_stock(scope, data):
    """A partner signs for stock another store sent it, through `consignment_receive`."""
    from connect_labs.supply_chain.update_links.forms import arriving

    consignment = _require(arriving(scope), data.get("consignment"), "delivery")
    payload = {
        "consignment_id": consignment.pk,
        "data": _drop_empty(
            {
                "received_on": _iso(data.get("received_on") or timezone.localdate()),
                "quantity_received": str(data["quantity_received"]),
                "received_by": (data.get("received_by") or "").strip(),
                "shortfall_reason": (data.get("shortfall_reason") or "").strip(),
            }
        ),
    }
    return "consignment_receive", payload, Action.UPDATE


def _attach_delivery_photo(link, data, result, *, held_by):
    """The photo taken when the goods were signed for, held against the record of their arrival."""
    content = data.get("photo_content_base64") or ""
    if not content or not isinstance(result, dict):
        return
    call_operation(
        "document_attach",
        link_access(link),
        {
            "data": {
                "kind": "photo",
                "title": f"Photo with {possessive(link.org.name)} goods received",
                "filename": (data.get("photo_filename") or "photo.jpg")[:255],
                "content_type": data.get("photo_content_type") or "application/octet-stream",
                "content_base64": content,
                held_by: result["id"],
                **_provenance(scope_for(link)),
            }
        },
    )


# What an action does after its one operation, when it has a second record to
# keep. Separate from the handlers because those only describe a write.
AFTER = {
    "record_answer": _attach_answer_document,
    "record_receipt": partial(_attach_delivery_photo, held_by="receipt_id"),
    "receive_stock": partial(_attach_delivery_photo, held_by="consignment_id"),
}


ACTIONS = {
    "record_answer": _record_answer,
    "confirm_order": _confirm_order,
    "confirm_payment": _confirm_payment,
    "record_shipment": _record_shipment,
    "update_shipment": _update_shipment,
    "record_receipt": _record_receipt,
    "receive_stock": _receive_stock,
    "record_stock_count": _record_stock_count,
    "record_release": _record_release,
    "confirm_handout": _confirm_handout,
    "confirm_received": _confirm_received,
    "confirm_bag": _confirm_bag,
}


def _quantity(value, unit):
    return quantity_phrase(value, unit)


def _describe_receipt(rid):
    from connect_labs.supply_chain.models import Receipt

    receipt = Receipt.objects.filter(pk=rid).select_related("supply_point").first()
    if receipt is None:
        return ""
    parts = []
    for line in receipt.lines.all():
        text = f"{_quantity(line.quantity_accepted, line.quantity_unit)} accepted"
        if line.quantity_rejected:
            reason = f" ({line.rejection_reason})" if line.rejection_reason else ""
            text += f", {quantity_digits(line.quantity_rejected)} rejected{reason}"
        if line.batch:
            text += f", batch {line.batch}"
        if line.expiry:
            text += f", expires {line.expiry:%-d %b %Y}"
        parts.append(text)
    ref = f"{receipt.reference}: " if receipt.reference else ""
    signed = f", signed for by {receipt.received_by}" if receipt.received_by else ""
    return ref + "; ".join(parts) + f" at {receipt.supply_point.name}{signed}"


def _describe_consignment(rid):
    from connect_labs.supply_chain.models import Consignment

    c = Consignment.objects.filter(pk=rid).select_related("from_supply_point", "to_supply_point", "commodity").first()
    if c is None or c.quantity_received is None:
        return ""
    what = c.item.name if c.item_id else c.commodity.name
    text = f"{_quantity(c.quantity_received, c.quantity_unit)} of {what} received at {c.to_supply_point.name}"
    text += f" from {c.from_supply_point.name}"
    missing = c.quantity - c.quantity_received
    if missing > 0:
        text += f", {quantity_digits(missing)} missing"
        text += f" ({c.shortfall_reason})" if c.shortfall_reason else ""
    return text + (f", signed for by {c.received_by}" if c.received_by else "")


def _describe_movement(rid):
    movement = Movement.objects.filter(pk=rid).select_related("from_supply_point", "to_supply_point", "item").first()
    if movement is None:
        return ""
    text = _quantity(movement.quantity, movement.quantity_unit)
    if movement.reference:
        text = f"{movement.reference}: {text}"
    if movement.from_supply_point and movement.to_supply_point:
        text += f" from {movement.from_supply_point.name} to {movement.to_supply_point.name}"
    # What moved -- "50 units" alone does not say. (The day it happened is the
    # row's own column.)
    if movement.item_id:
        text += f" ({movement.item.name})"
    if movement.batch:
        text += f", batch {movement.batch}"
    return text


def _describe_count(rid):
    from connect_labs.supply_chain.models import StockCount

    count = StockCount.objects.filter(pk=rid).select_related("supply_point").first()
    return f"{_quantity(count.quantity, count.quantity_unit)} at {count.supply_point.name}" if count else ""


def _describe_payment(rid):
    payment = Payment.objects.filter(pk=rid).first()
    if payment is None or payment.confirmed_by_payee_on is None:
        return ""
    ref = f" ({payment.reference})" if payment.reference else ""
    received = day_text(payment.confirmed_by_payee_on)
    return f"{payment.currency} {money_digits(payment.amount)}{ref} received on {received}"


def _describe_contract(rid):
    contract = Contract.objects.filter(pk=rid).first()
    return f"{contract.reference or contract} is {contract.status.replace('_', ' ')}" if contract else ""


def _describe_shipment(rid):
    """What a dispatch carried, and where it stood: "AWB-31: 40 cartons, batch
    B-12 — dispatched". The quantity and batch are what the supplier typed and
    what the programme will receive against; a status alone read back neither."""
    shipment = Shipment.objects.filter(pk=rid).prefetch_related("lines").first()
    if shipment is None:
        return ""
    parts = []
    for line in shipment.lines.all():
        text = _quantity(line.quantity, line.quantity_unit)
        if line.batch:
            text += f", batch {line.batch}"
        parts.append(text)
    status = shipment.status.replace("_", " ")
    name = shipment.reference or "Dispatch"
    return f"{name}: {'; '.join(parts)} — {status}" if parts else f"{name} is {status}"


def _describe_approval(rid):
    approval = (
        AwardApproval.objects.filter(pk=rid)
        .select_related("award__supplier__org__supplier_profile", "award__quote__item", "award__commodity")
        .first()
    )
    if approval is None or approval.is_pending:
        return ""
    award = approval.award
    what = abbreviate_product(award.quote.item.name if award.quote.item_id else award.commodity.name)
    text = f"{approval.status} {what}, awarded to {award.supplier.name}, on {day_text(approval.decided_on)}"
    if approval.decision_note:
        # The approver's words as written, less a closing full stop the
        # sentence around them supplies.
        text = f"{text}: “{approval.decision_note.strip().rstrip('.')}”"
    # The signed letter it rests on, by name: the approver can see it arrived.
    letters = [d.filename or d.title for d in approval.documents.all() if d.filename or d.title]
    if letters:
        text = f"{text}, with the signed confirmation {', '.join(letters)}"
    return text


def _describe_handout(rid):
    from connect_labs.supply_chain.models import Distribution

    run = Distribution.objects.filter(pk=rid).prefetch_related("lines").first()
    if run is None:
        return ""
    lines = list(run.lines.all())
    given = sum(1 for line in lines if line.is_confirmed)
    received = sum(1 for line in lines if line.quantity_received is not None)
    name = run.reference or f"Handout {run.pk}"
    return f"{name}: {given} of {len(lines)} places confirmed as given, {received} as received"


def _describe_handout_line(line_id):
    """What one place confirmed: its own quantity. The whole handout's progress is not what the person just said."""
    from connect_labs.supply_chain.models import DistributionLine

    line = DistributionLine.objects.filter(pk=line_id).select_related("distribution", "to_supply_point").first()
    if line is None or line.quantity_received is None:
        return ""
    name = line.distribution.reference or f"handout {line.distribution_id}"
    text = f"{_quantity(line.quantity_received, line.quantity_unit)} received at {line.to_supply_point.name} ({name})"
    if line.quantity_given is not None and line.quantity_given != line.quantity_received:
        text += f". {quantity_digits(line.quantity_given)} were recorded as given"
    return text


def _describe_bag(line_ids):
    """What one worker confirmed, product by product: "120 sachets of ORS, 58 capsules of Vitamin A (60 given)"."""
    from connect_labs.supply_chain.models import DistributionLine

    lines = DistributionLine.objects.filter(pk__in=line_ids).select_related("distribution__commodity")
    parts = []
    for line in sorted(lines, key=lambda x: x.distribution.commodity.name.lower()):
        if line.quantity_received is None:
            continue
        product = abbreviate_product(line.distribution.commodity.name)
        text = f"{_quantity(line.quantity_received, line.quantity_unit)} of {product}"
        if line.quantity_given is not None and line.quantity_given != line.quantity_received:
            text += f" ({quantity_digits(line.quantity_given)} given)"
        parts.append(text)
    return ", ".join(parts)


_DESCRIBERS = {
    "consignment_receive": _describe_consignment,
    "distribution_confirm": _describe_handout,
    "distribution_receipt_confirm": _describe_handout,
    "distribution_receipts_confirm": _describe_handout,
    "approval_decide": _describe_approval,
    "receipt_record": _describe_receipt,
    "movement_record": _describe_movement,
    "stock_count_record": _describe_count,
    "payment_confirm": _describe_payment,
    "contract_update": _describe_contract,
    "shipment_record": _describe_shipment,
    "shipment_update": _describe_shipment,
}


def _read_back(operation, result_id, payload=None) -> str:
    if operation == "distribution_receipt_confirm" and payload:
        # The result is the whole handout; the person confirmed one line of it.
        return _describe_handout_line(payload["line_id"])
    if operation == "distribution_receipts_confirm" and payload:
        return _describe_bag([line["line_id"] for line in payload["data"]["lines"]])
    describer = _DESCRIBERS.get(operation)
    if describer is None or result_id is None:
        return ""
    return describer(result_id)


def describe(submission) -> str:
    """What one submission put on the record, in the supplier's own terms.

    Read back from the row the write produced -- so it repeats what the
    programme holds, not what the browser sent -- AT THE MOMENT OF THE WRITE,
    and kept on the submission. Re-reading the row later made an early
    submission report the row's current state: a dispatch recorded as
    dispatched read "at customs" once somebody moved it on.

    Submissions made before the snapshot existed are read back live, the best
    there is for them. Empty when the row is gone.
    """
    if submission.summary:
        return submission.summary
    return _read_back(submission.operation, submission.result_id)


def _contract_of(operation, result_id):
    """The order a write touched, or None. Kept on the submission so the order
    page can filter in the database."""
    from connect_labs.supply_chain.models import Receipt

    if result_id is None:
        return None
    if operation == "contract_update":
        return result_id
    if operation == "receipt_record":
        return Receipt.objects.filter(pk=result_id).values_list("contract_id", flat=True).first()
    if operation == "payment_confirm":
        return Payment.objects.filter(pk=result_id).values_list("contract_id", flat=True).first()
    if operation in ("shipment_record", "shipment_update"):
        return Shipment.objects.filter(pk=result_id).values_list("contract_id", flat=True).first()
    return None


# What each action leaves on the record, as a reader names it. The read-back
# rows were titled by the form's verb ("Record a release — ..."), which read
# as a log of button presses rather than of what exists now.
RECORD_NOUNS = {
    "record_answer": "Answer",
    "confirm_order": "Order confirmed",
    "confirm_payment": "Payment confirmed",
    "record_shipment": "Dispatch",
    "update_shipment": "Dispatch update",
    "record_receipt": "Goods received",
    "receive_stock": "Delivery signed for",
    "record_stock_count": "Stock count",
    "record_release": "Release",
    "confirm_handout": "Handout confirmed",
    "confirm_received": "Handout received",
    "confirm_bag": "Hand-out received",
}


def record_noun(action: str) -> str:
    return RECORD_NOUNS.get(action, action.replace("_", " ").capitalize())


# The form field that says when each action happened, in the words of the
# organisation recording it. An action without one (moving a dispatch along)
# happened when it was recorded.
HAPPENED_ON_FIELDS = {
    "confirm_order": "confirmed_on",
    "confirm_payment": "received_on",
    "record_shipment": "dispatched_on",
    "record_receipt": "received_on",
    "receive_stock": "received_on",
    "record_stock_count": "counted_on",
    "record_release": "occurred_on",
    "confirm_handout": "handed_out_on",
    "confirm_received": "received_on",
    "confirm_bag": "received_on",
}


def happened_on(action, data, submitted_at):
    """The date an action happened: the one the organisation gave, else the day it was recorded."""
    field = HAPPENED_ON_FIELDS.get(action)
    stated = data.get(field) if field else None
    return stated or timezone.localdate(submitted_at)


def when(submission) -> dict:
    """{on, at, caught_up}: when it happened, when it was typed, and whether they differ.

    `caught_up` says the record was made on a later day than the thing it
    records, which is the ordinary case for a distributor updating a week at
    once -- and the only case in which the typing time is worth showing.
    """
    on = submission.happened_on or timezone.localdate(submission.submitted_at)
    return {
        "on": on,
        "at": submission.submitted_at,
        "caught_up": on != timezone.localdate(submission.submitted_at),
    }


def updates_for_contract(contract) -> list[dict]:
    """Every submission through any link that touched this order, newest first.

    The programme-side half of the update link: the order page says what the
    supplier reported, through which organisation's link, and when -- rather
    than leaving the confirmation to be inferred from a status word.

    Asked of the database: a submission carries the order it touched, so this
    is one query however many links and submissions the programme has.
    """
    submissions = list(
        UpdateLinkSubmission.objects.filter(link__program_id=contract.program_id, contract=contract).select_related(
            "link__org"
        )
    )
    # A release names no order -- it moves stock of an item between places --
    # so it was missing from the order it continues. Add the releases of this
    # order's item made through the links that reported on this order.
    if contract.item_id:
        link_ids = {submission.link_id for submission in submissions}
        releases = UpdateLinkSubmission.objects.filter(
            link_id__in=link_ids, action="record_release", contract__isnull=True
        ).select_related("link__org")
        moved = set(
            Movement.objects.filter(
                pk__in=[r.result_id for r in releases if r.result_id], item_id=contract.item_id
            ).values_list("pk", flat=True)
        )
        submissions += [r for r in releases if r.result_id in moved]
    updates = [
        {
            "org": submission.link.org.name,
            "org_id": submission.link.org_id,
            "title": record_noun(submission.action),
            "detail": describe(submission),
            **when(submission),
        }
        for submission in submissions
    ]
    # Newest EVENT first, not newest keystroke: three things typed in one
    # sitting read in the order they happened. Sorted here rather than in SQL
    # so a submission from before `happened_on` existed sorts by its own day.
    updates.sort(key=lambda update: (update["on"], update["at"]), reverse=True)
    return updates


def link_access(link):
    """The data access a link's writes run under.

    SYSTEM, because there is no user: the page authenticates nobody, and the
    token is the authority. `labs/access/scopes.py` asks that every such entry
    point be greppable and pinned (test_scope_authorisation.py lists this
    module). With no user and no request, `stamp_provenance` leaves the
    payload alone -- so the `source` and `recorded_by_org_id` set above are
    what the row records, and they are set here, from the link, never from
    anything the browser sent.
    """
    from connect_labs.supply_chain.data_access import SupplyDataAccess

    return SupplyDataAccess(program_id=link.program_id, caller=SYSTEM)


@transaction.atomic
def submit(link, action, data, *, verified: bool = False, client_id: str = "", device_time=None) -> dict:
    """Carry out one action through its ordinary operation. Returns the operation's result.

    One transaction: the write, whatever follows it (an attached letter), the
    submission and the audit event land together or not at all. The public
    view answers a refusal with a normal page, which would otherwise commit a
    half-done write under ATOMIC_REQUESTS.
    """
    link = UpdateLink.objects.select_related("org").filter(pk=link.pk).first()
    if link is None or not link.is_usable:
        raise OutOfScope("this link is no longer valid")
    if client_id:
        # The same entry sent again (a retry after a dropped connection) is the
        # entry already recorded, not another one.
        prior = UpdateLinkSubmission.objects.filter(link=link, client_id=client_id).first()
        if prior is not None:
            return {"id": prior.result_id, "duplicate": True}
    handler = ACTIONS.get(action)
    if handler is None:
        raise ValueError(f"no action {action!r}")

    operation, payload, audit_action = handler(scope_for(link), data)
    now = timezone.now()

    def then(result):
        # Inside the call: the attached letter and the submission row are
        # part of what the partner did, and history records them against it.
        if action in AFTER:
            AFTER[action](link, data, result)
        result_id = result.get("id") if isinstance(result, dict) else None
        UpdateLinkSubmission.objects.create(
            link=link,
            action=action,
            connect_username=link.connect_username,
            verified=verified,
            client_id=client_id,
            device_time=device_time,
            operation=operation,
            result_type=operation.split("_", 1)[0],
            result_id=result_id,
            summary=_read_back(operation, result_id, payload),
            contract_id=_contract_of(operation, result_id),
            submitted_at=now,
            happened_on=happened_on(action, data, now),
        )

    # Channel "supplier", for the link's organisation: the partner reported
    # this themselves. The access is SYSTEM (no user), which would otherwise
    # record it as an unattended import.
    result = call_operation(
        operation,
        link_access(link),
        payload,
        channel="supplier",
        acting_org_id=link.org_id,
        then=then,
    )
    result_id = result.get("id") if isinstance(result, dict) else None
    # A queryset update on purpose: when a link was last used is housekeeping,
    # not a change to the link worth a line of its history.
    UpdateLink.objects.filter(pk=link.pk).update(last_used_at=now)
    audit_record(
        audit_action,
        resource_type=f"supply_{operation}",
        resource_id=result_id,
        program_id=link.program_id,
        labs_only=synthetic_scopes.is_synthetic(link.program_id),
        metadata={
            "via": "supply_update_link",
            "update_link_id": link.pk,
            "org_id": link.org_id,
            "connect_username": link.connect_username,
            "verified": verified,
            "action": action,
            "operation": operation,
        },
    )
    return result


@transaction.atomic
def attach_photo(link, client_id: str, *, filename: str, content_type: str, content: bytes) -> dict:
    """Hold a photo against the stock count a field entry made. Returns ``{"id", "duplicate"}``.

    The count is found by the phone's own entry id, so a photo can only go to an entry THIS link
    made -- not to another link's, and not to any other record. Sent twice, the second is
    acknowledged and ignored. Goes through the ordinary ``document_attach`` operation, marked as
    the organisation's word like everything else behind a link.
    """
    import base64

    link = UpdateLink.objects.select_related("org").filter(pk=link.pk).first()
    if link is None or not link.is_usable:
        raise OutOfScope("this link is no longer valid")
    submission = UpdateLinkSubmission.objects.select_for_update().filter(link=link, client_id=client_id).first()
    if submission is None or submission.operation != "stock_count_record" or not submission.result_id:
        raise OutOfScope("that entry has not been sent yet")
    if submission.photo_attached:
        return {"id": submission.result_id, "duplicate": True}
    result = call_operation(
        "document_attach",
        link_access(link),
        {
            "data": {
                "kind": "photo",
                "title": f"Photo with {possessive(link.org.name)} stock count",
                "filename": filename[:255] or "photo.jpg",
                "content_type": content_type,
                "content_base64": base64.b64encode(content).decode("ascii"),
                "stock_count_id": submission.result_id,
                **_provenance(scope_for(link)),
            }
        },
        channel="supplier",
        acting_org_id=link.org_id,
    )
    UpdateLinkSubmission.objects.filter(pk=submission.pk).update(photo_attached=True)
    audit_record(
        Action.CREATE,
        resource_type="supply_document_attach",
        resource_id=result.get("id") if isinstance(result, dict) else None,
        program_id=link.program_id,
        labs_only=synthetic_scopes.is_synthetic(link.program_id),
        metadata={
            "via": "supply_update_link",
            "update_link_id": link.pk,
            "org_id": link.org_id,
            "connect_username": link.connect_username,
            "action": "attach_photo",
            "operation": "document_attach",
        },
    )
    return {"id": submission.result_id, "duplicate": False}
