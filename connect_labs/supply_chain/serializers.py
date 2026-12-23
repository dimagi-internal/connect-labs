"""Model -> wire dict, in one place.

The API and the MCP server both return whatever an operation handler returns,
so these functions ARE the published contract. They exist as their own module
for two reasons.

First, the wire shape must not change just because the storage did. The
domain's records used to be `LabsRecord`s whose `data` blob was returned
verbatim; now they are tables. Every key an operation used to emit is emitted
here, so a client written against the old shape still works.

Second, `Decimal` and `date` are not JSON. Numbers go out as strings, because
a float is how a monetary amount silently loses the precision the whole
pricing design refuses to lose -- the same reason the input schemas refuse to
accept one.
"""

from django.core.exceptions import ObjectDoesNotExist

from connect_labs.supply_chain import records
from connect_labs.supply_chain.values import decimal_string


def _num(value):
    """A Decimal as a plain decimal string, or None.

    Shares `values.decimal_string` with the derived-figure wire format, so a
    stored quantity and a computed one are spelled the same way.
    """
    return None if value is None else decimal_string(value)


def _date(value):
    return value.isoformat() if value is not None else None


def _reference_scope(scope_key: str) -> str:
    """Which tier wrote this, kept on the wire as it always was.

    A programme-scoped reference record is one written when no numeric
    organisation id was available; saying so lets it be lifted to
    organisation scope later instead of being silently duplicated.
    """
    return "organization" if (scope_key or "").startswith("org:") else "program"


def org(obj) -> dict:
    return {
        "id": obj.pk,
        "slug": obj.slug,
        "name": obj.name,
        "short_name": obj.short_name,
        # Both join keys, because a caller reconciling against Connect needs
        # to know which is set: the id is the identity, the slug a finding
        # aid (labs.models.LabsOrg). `kind` and `roles` are gone -- what an
        # organisation IS to a purchase is a fact about the purchase
        # (Contract.buyer_of_record), not about the organisation, and
        # storing it here let one body be "the programme" in a way that
        # could not be true in a second programme.
        "connect_organization_id": obj.connect_organization_id,
        "connect_organization_slug": obj.connect_organization_slug,
        "is_linked": obj.is_linked,
        "aliases": obj.aliases,
        "country": obj.country,
        "notes": obj.notes,
    }


def commodity(obj) -> dict:
    return {
        "id": obj.pk,
        "slug": obj.slug,
        "name": obj.name,
        "category": obj.category,
        "base_unit": obj.base_unit,
        "pack_unit": obj.pack_unit,
        "base_per_pack": obj.base_per_pack,
        "base_unit_grams": obj.base_unit_grams,
        "shelf_life_months_minimum": obj.shelf_life_months_minimum,
        "expiry_warning_days": obj.expiry_warning_days,
        "spec_requirements": obj.spec_requirements,
        "course_definition": obj.course_definition,
        "spec_reference": obj.spec_reference,
        "unicef_material_number": obj.unicef_material_number,
        "reference_scope": _reference_scope(obj.scope_key),
    }


def item(obj) -> dict:
    return {
        "id": obj.pk,
        "sku": obj.sku,
        "name": obj.name,
        "commodity_slug": obj.commodity.slug,
        "manufacturer": obj.manufacturer,
        "base_unit": obj.base_unit,
        "pack_unit": obj.pack_unit,
        "base_per_pack": obj.base_per_pack,
        "pack_per_case": obj.pack_per_case,
        "base_unit_grams": obj.base_unit_grams,
        "shelf_life_months": obj.shelf_life_months,
        "gtin_base": obj.gtin_base,
        "gtin_pack": obj.gtin_pack,
        "gtin_case": obj.gtin_case,
        "gpc_brick": obj.gpc_brick,
        "spec_attributes": obj.spec_attributes,
        "status": obj.status,
        "components": obj.components,
        "is_kit": obj.is_kit,
        "one_course_is": obj.one_course_is,
        "components_per": obj.components_per,
        "components_unit": obj.components_unit,
        "stock_class": obj.stock_class,
        "is_durable": obj.is_durable,
        "reference_scope": _reference_scope(obj.scope_key),
    }


def supplier(obj) -> dict:
    return {
        "id": obj.pk,
        "name": obj.name,
        "type": obj.type,
        "country": obj.country,
        "city": obj.city,
        "status": obj.status,
        "contacts": obj.contacts,
        "qualifications": obj.qualifications,
        "connect_organization_id": obj.connect_organization_id,
        "org_id": obj.org_id,
        "notes": obj.notes,
        "origin": obj.origin,
        "reviewed_on": _date(obj.reviewed_on),
        "reference_scope": _reference_scope(obj.scope_key),
    }


def _tender_timing(obj) -> dict:
    """needed_by, start_by and the note that counts back from them (procurement/services/timing.py)."""
    from connect_labs.supply_chain.procurement.services.timing import timing

    out = {
        "needed_by": _date(obj.needed_by),
        "lead_time_days_expected": obj.lead_time_days_expected,
        "partner_splits": obj.partner_splits or [],
    }
    if obj.needed_by is None or not obj.pk:
        return {**out, "start_by": None, "start_by_note": "", "start_by_working": "", "late_to_start": False}
    lead_times = list(
        obj.quotes.filter(voided=False, superseded_by__isnull=True).values_list("lead_time_days", flat=True)
    )
    counted = timing(obj, lead_times)
    return {
        **out,
        "start_by": _date(counted["start_by"]),
        "start_by_note": counted["note"],
        "start_by_working": counted["working"],
        "late_to_start": counted["late"],
    }


def tender(obj) -> dict:
    return {
        "id": obj.pk,
        "label": obj.label,
        "status": obj.status,
        "lines": obj.lines,
        "delivery_points": obj.delivery_points,
        # The first place, for callers written when a tender had exactly one.
        "delivery_point": obj.delivery_point,
        "pickup_accepted": obj.pickup_accepted,
        "incoterm_requested": obj.incoterm_requested,
        "owner_org_id": obj.owner_org_id,
        "slug": obj.slug,
        "brief": obj.brief,
        "hue": obj.hue,
        "invited_org_ids": sorted(obj.invited_orgs.values_list("pk", flat=True)) if obj.pk else [],
        "response_deadline": _date(obj.response_deadline),
        "reminder_interval_days": obj.reminder_interval_days,
        "shelf_life_months_minimum": obj.shelf_life_months_minimum,
        "notes_to_supplier": obj.notes_to_supplier,
        "visibility": obj.visibility,
        "duty_terms": obj.duty_terms,
        "duty_terms_derived": obj.duty_terms_derived,
        "duty_estimate_percent": str(obj.duty_estimate_percent) if obj.duty_estimate_percent is not None else None,
        "duty_terms_set_on": _date(obj.duty_terms_set_on),
        "clearing_estimate_per_unit": (
            str(obj.clearing_estimate_per_unit) if obj.clearing_estimate_per_unit is not None else None
        ),
        "freight_estimate_per_unit": (
            str(obj.freight_estimate_per_unit) if obj.freight_estimate_per_unit is not None else None
        ),
        "import_estimates_set_on": _date(obj.import_estimates_set_on),
        **_tender_timing(obj),
    }


def outreach(obj) -> dict:
    return {
        "id": obj.pk,
        "tender_id": obj.tender_id,
        "supplier_id": obj.supplier_id,
        "channel": obj.channel,
        "sent_on": _date(obj.sent_on),
        "responded": obj.responded,
        "response_kind": obj.response_kind,
        "last_reminder_on": _date(obj.last_reminder_on),
        "responded_on": _date(obj.responded_on),
        "notes": obj.notes,
    }


def quote(obj) -> dict:
    return {
        "id": obj.pk,
        "tender_id": obj.tender_id,
        "supplier_id": obj.supplier_id,
        "item_id": obj.item_id,
        "commodity_slug": obj.commodity.slug,
        "as_quoted_amount": _num(obj.as_quoted_amount),
        "as_quoted_unit": obj.as_quoted_unit,
        "as_quoted_currency": obj.as_quoted_currency,
        "quantity_basis": _num(obj.quantity_basis),
        "quantity_basis_unit": obj.quantity_basis_unit,
        "pack_spec_source": obj.pack_spec_source,
        "base_per_pack_stated": obj.base_per_pack_stated,
        "base_unit_grams_stated": obj.base_unit_grams_stated,
        "freight_basis": obj.freight_basis,
        "freight_amount": _num(obj.freight_amount),
        "duties_basis": obj.duties_basis,
        "duties_amount": _num(obj.duties_amount),
        "fx_rate_to_usd": _num(obj.fx_rate_to_usd),
        "shelf_life_months_stated": obj.shelf_life_months_stated,
        "moq": _num(obj.moq),
        "moq_unit": obj.moq_unit,
        "lead_time_days": obj.lead_time_days,
        "validity_until": _date(obj.validity_until),
        "incoterm": obj.incoterm,
        "stated_spec": obj.stated_spec,
        "received_on": _date(obj.received_on),
        "supplier_reference": obj.supplier_reference,
        "payment_terms": obj.payment_terms,
        "price_holds_for_purchases": obj.price_holds_for_purchases,
        "voided": obj.voided,
        "void_reason": obj.void_reason,
        "version": obj.version,
        "superseded_by_quote_id": obj.superseded_by_quote_id,
        "supersedes_quote_id": obj.supersedes_quote_id,
        "correction_reason": obj.correction_reason,
        "notes": obj.notes,
        "entered_by": obj.entered_by,
        "delivery_mode": obj.delivery_mode,
        "delivery_point_keys": obj.delivery_point_keys,
        "pickup_location": obj.pickup_location,
        "buyer_transport_amount": _num(obj.buyer_transport_amount),
    }


def award(obj) -> dict:
    return {
        "id": obj.pk,
        "tender_id": obj.tender_id,
        "quote_id": obj.quote_id,
        "supplier_id": obj.supplier_id,
        "commodity_slug": obj.commodity.slug,
        "decided_on": _date(obj.decided_on),
        "decided_by": obj.decided_by,
        "rationale": obj.rationale,
        "comparison_snapshot": obj.comparison_snapshot,
        "open_at_decision": obj.open_at_decision,
        "provisional": obj.provisional,
        "assumed_buyer_of_record": obj.assumed_buyer_of_record,
    }


def approval(obj) -> dict:
    return {
        "id": obj.pk,
        "award_id": obj.award_id,
        "approver_org_id": obj.approver_org_id,
        "role": obj.role,
        "status": obj.status,
        "requested_on": _date(obj.requested_on),
        "decided_on": _date(obj.decided_on),
        "note": obj.note,
        "decision_note": obj.decision_note,
        "decision_source": obj.decision_source,
        "decision_recorded_by_org_id": obj.decision_recorded_by_org_id,
        "document_ids": [doc.pk for doc in obj.documents.all()],
        "rests_on_document_id": obj.rests_on_document_id,
    }


def _sourced(obj) -> dict:
    return {
        "source": obj.source,
        "recorded_by_org_id": obj.recorded_by_org_id,
        "witnessed": obj.witnessed,
        "note": obj.note,
    }


def contract(obj) -> dict:
    return {
        "id": obj.pk,
        "tender_id": obj.tender_id,
        "award_id": obj.award_id,
        "supplier_id": obj.supplier_id,
        "item_id": obj.item_id,
        "commodity_slug": obj.commodity.slug,
        "buyer_of_record": obj.buyer_of_record,
        "buyer_org_id": obj.buyer_org_id,
        "reference": obj.reference,
        "signed_on": _date(obj.signed_on),
        "status": obj.status,
        "currency": obj.currency,
        "quantity": _num(obj.quantity),
        "quantity_unit": obj.quantity_unit,
        "unit_price": _num(obj.unit_price),
        "unit_price_unit": obj.unit_price_unit,
        "freight_basis": obj.freight_basis,
        "freight_amount": _num(obj.freight_amount),
        "duties_basis": obj.duties_basis,
        "duties_amount": _num(obj.duties_amount),
        "vat_basis": obj.vat_basis,
        "vat_amount": _num(obj.vat_amount),
        "duty_relief_claimed": obj.duty_relief_claimed,
        "duty_relief_document_id": obj.duty_relief_document_id,
        "duty_relief_evidenced": obj.duty_relief_evidenced,
        "incoterm": obj.incoterm,
        "delivery_supply_point_id": obj.delivery_supply_point_id,
        "promised_lead_time_days": obj.promised_lead_time_days,
        "consideration": obj.consideration,
        "payment_terms": obj.payment_terms,
        "covers_shortfall_of_id": obj.covers_shortfall_of_id,
        "buying_model": obj.buying_model,
        "partner_org_id": obj.partner_org_id,
        **_sourced(obj),
    }


def shipment(obj) -> dict:
    return {
        "id": obj.pk,
        "contract_id": obj.contract_id,
        "reference": obj.reference,
        "sscc": obj.sscc,
        "status": obj.status,
        "is_in_transit": obj.is_in_transit,
        "dispatched_on": _date(obj.dispatched_on),
        "expected_on": _date(obj.expected_on),
        "carrier": obj.carrier,
        "lines": [
            {
                "item_id": line.item_id,
                "batch": line.batch,
                "expiry": _date(line.expiry),
                "quantity": _num(line.quantity),
                "quantity_unit": line.quantity_unit,
            }
            for line in obj.lines.all()
        ],
        "document_ids": [doc.pk for doc in obj.documents.all()],
        "has_certificate": any(doc.kind in records.CERTIFICATE_KINDS for doc in obj.documents.all()),
        "required_documents": obj.required_documents,
        **_sourced(obj),
    }


def charge(obj) -> dict:
    return {
        "id": obj.pk,
        "shipment_id": obj.shipment_id,
        "kind": obj.kind,
        "payee_org_id": obj.payee_org_id,
        "amount": _num(obj.amount),
        "currency": obj.currency,
        "fx_rate_to_usd": _num(obj.fx_rate_to_usd),
        "paid_on": _date(obj.paid_on),
        "document_ids": [doc.pk for doc in obj.documents.all()],
        **_sourced(obj),
    }


def receipt(obj) -> dict:
    return {
        "id": obj.pk,
        "contract_id": obj.contract_id,
        "shipment_id": obj.shipment_id,
        "supply_point_id": obj.supply_point_id,
        "reference": obj.reference,
        "received_on": _date(obj.received_on),
        "received_by": obj.received_by,
        "lines": [
            {
                "item_id": line.item_id,
                "batch": line.batch,
                "expiry": _date(line.expiry),
                "quantity_accepted": _num(line.quantity_accepted),
                "quantity_rejected": _num(line.quantity_rejected),
                "rejection_reason": line.rejection_reason,
                "quantity_unit": line.quantity_unit,
            }
            for line in obj.lines.all()
        ],
        "document_ids": [doc.pk for doc in obj.documents.all()],
        **_sourced(obj),
    }


def invoice(obj) -> dict:
    return {
        "id": obj.pk,
        "contract_id": obj.contract_id,
        "reference": obj.reference,
        "issued_on": _date(obj.issued_on),
        "status": obj.status,
        "currency": obj.currency,
        "amount": _num(obj.amount),
        "quantity_billed": _num(obj.quantity_billed),
        "quantity_unit": obj.quantity_unit,
        "unit_price": _num(obj.unit_price),
        "freight_amount": _num(obj.freight_amount),
        "direction": obj.direction,
        "received_on": _date(obj.received_on),
        "payments": [
            {
                "id": payment.pk,
                "paid_on": _date(payment.paid_on),
                "amount": _num(payment.amount),
                "currency": payment.currency,
                "method": payment.method,
                "reference": payment.reference,
                "confirmed_by_payee_on": _date(payment.confirmed_by_payee_on),
                **_sourced(payment),
            }
            for payment in obj.payments.all()
        ],
        "document_ids": [doc.pk for doc in obj.documents.all()],
        **_sourced(obj),
    }


def payment(obj) -> dict:
    return {
        "id": obj.pk,
        "contract_id": obj.contract_id,
        "invoice_id": obj.invoice_id,
        "paid_on": _date(obj.paid_on),
        "amount": _num(obj.amount),
        "currency": obj.currency,
        "method": obj.method,
        "reference": obj.reference,
        "confirmed_by_payee_on": _date(obj.confirmed_by_payee_on),
        **_sourced(obj),
    }


def commitment(obj) -> dict:
    return {
        "id": obj.pk,
        "kind": obj.kind,
        "owed_to_org_id": obj.owed_to_org_id,
        "owed_to": obj.owed_to_org.name,
        "tender_id": obj.tender_id,
        "contract_id": obj.contract_id,
        "text": obj.text,
        "raised_on": _date(obj.raised_on),
        "due_on": _date(obj.due_on),
        "resolved_on": _date(obj.resolved_on),
        "resolution": obj.resolution,
        "reply_sent_on": _date(obj.reply_sent_on),
        "open": obj.is_open,
        **_sourced(obj),
    }


def document(obj) -> dict:
    return {
        "id": obj.pk,
        "kind": obj.kind,
        "title": obj.title,
        "filename": obj.filename,
        "content_type": obj.content_type,
        "size_bytes": obj.size_bytes,
        "is_stored": obj.is_stored,
        "external_url": obj.external_url,
        "sha256": obj.sha256,
        "uploaded_at": obj.uploaded_at.isoformat() if obj.uploaded_at else None,
        # Read from the declaration, not listed here. This was the sixth
        # place the same list lived, and it still held the original six -- so
        # a document attached to a quote came back with no quote_id and a
        # caller could not tell what it was evidence for.
        "links": {f"{name}_id": getattr(obj, f"{name}_id") for name in records.DOCUMENT_LINKS},
        **_sourced(obj),
    }


def supply_point(obj) -> dict:
    return {
        "id": obj.pk,
        "slug": obj.slug,
        "name": obj.name,
        "kind": obj.kind,
        "is_user_held": obj.is_user_held,
        "opportunity_id": obj.opportunity_id,
        "parent_supply_point_id": obj.parent_id,
        "managed_by_org_id": obj.managed_by_org_id,
        "connect_username": obj.connect_username,
        "connect_user_id": obj.connect_user_id,
        "connect_user_uuid": obj.connect_user_uuid,
        "admin_area": obj.admin_area,
        "latitude": obj.latitude,
        "longitude": obj.longitude,
        # `recorded`, or which stand-in the coordinates are (placement.py):
        # a head office is not a store, and a reader must be able to tell.
        "location_source": obj.location_source,
        "location_precision": obj.location_precision,
        "location_label": obj.location_label,
        "min_months_of_stock": _num(obj.min_months_of_stock),
        "max_months_of_stock": _num(obj.max_months_of_stock),
        "status": obj.status,
        **_sourced(obj),
    }


def _removal(obj) -> dict | None:
    """The removal cancelling this entry, when somebody removed it (`posting.post_removal`)."""
    try:
        removal = obj.reversal
    except ObjectDoesNotExist:
        return None
    if removal.kind != "adjustment":
        return None  # a rejected visit's put-back: shown as its own row, not as a removal
    note = removal.note
    # "Removed by Asha: entered twice" -> "by Asha: entered twice", for a line that already says "Removed <day>".
    said = note[len("Removed ") :] if note.startswith("Removed ") else note
    # The first removals (12 Nov 2026) were signed from get_full_name(), which labs users do not have.
    said = said.removeprefix("by None None: ")
    return {"movement_id": removal.pk, "on": _date(removal.created_at.date()), "note": note, "said": said}


def movement(obj) -> dict:
    return {
        "id": obj.pk,
        "kind": obj.kind,
        "occurred_on": _date(obj.occurred_on),
        "from_supply_point_id": obj.from_supply_point_id,
        "to_supply_point_id": obj.to_supply_point_id,
        "item_id": obj.item_id,
        "commodity_slug": obj.commodity.slug,
        "batch": obj.batch,
        "expiry": _date(obj.expiry),
        "quantity": _num(obj.quantity),
        "quantity_unit": obj.quantity_unit,
        "opportunity_id": obj.opportunity_id,
        "reference": obj.reference,
        "visit_id": obj.visit_id,
        "estimated": obj.estimated,
        "reverses_movement_id": obj.reverses_id,
        "removed": _removal(obj),
        "caused_by": {
            "receipt_id": obj.receipt_id,
            "shipment_id": obj.shipment_id,
            "distribution_id": obj.distribution_id,
            "stock_count_id": obj.stock_count_id,
            "stock_issue_id": obj.stock_issue_id,
        },
        **_sourced(obj),
    }


def custodian(obj) -> dict:
    return {
        "id": obj.pk,
        "supply_point_id": obj.supply_point_id,
        "name": obj.name,
        "phone": obj.phone,
        "role": obj.role,
        "security_measures": list(obj.security_measures or []),
        "starts_on": _date(obj.starts_on),
        "ended_on": _date(obj.ended_on),
        "current": obj.ended_on is None,
        **_sourced(obj),
    }


def partner_plan(obj) -> dict:
    return {
        "id": obj.pk,
        "org_id": obj.org_id,
        "distribution_model": obj.distribution_model,
        "starts_on": _date(obj.starts_on),
        "ended_on": _date(obj.ended_on),
        "current": obj.ended_on is None,
        **_sourced(obj),
    }


def partner_profile(obj) -> dict:
    return {
        "id": obj.pk,
        "org_id": obj.org_id,
        "contact_name": obj.contact_name,
        "contact_email": obj.contact_email,
        "contact_phone": obj.contact_phone,
        "contact_connect_username": obj.contact_connect_username,
        "copy_to": list(obj.copy_to or []),
        "default_buying_model": obj.default_buying_model,
        "handout_every_days": obj.handout_every_days,
        "handout_from_id": obj.handout_from_id,
    }


def stock_issue(obj) -> dict:
    return {
        "id": obj.pk,
        "supply_point_id": obj.supply_point_id,
        "kind": obj.kind,
        "taken_by": obj.taken_by,
        "occurred_on": _date(obj.occurred_on),
        "commodity_slug": obj.commodity.slug,
        "item_id": obj.item_id,
        "batch": obj.batch,
        "quantity": _num(obj.quantity),
        "quantity_unit": obj.quantity_unit,
        "custodian_id": obj.custodian_id,
        "reported_by": obj.reported_by,
        "evidence": obj.evidence,
        "status": obj.status,
        "outcome": obj.outcome,
        "resolved_on": _date(obj.resolved_on),
        "quantity_recovered": _num(obj.quantity_recovered),
        "opportunity_id": obj.opportunity_id,
        "follow_ups": [
            {"id": f.pk, "followed_on": _date(f.followed_on), "by": f.by, "note": f.note} for f in obj.follow_ups.all()
        ],
        **_sourced(obj),
    }


def stock_issue_follow_up(obj) -> dict:
    return {
        "id": obj.pk,
        "issue_id": obj.issue_id,
        "followed_on": _date(obj.followed_on),
        "by": obj.by,
        "note": obj.note,
    }


def quality_test(obj) -> dict:
    return {
        "id": obj.pk,
        "kind": obj.kind,
        "supply_point_id": obj.supply_point_id,
        "tested_on": _date(obj.tested_on),
        "tested_by": obj.tested_by,
        "commodity_slug": obj.commodity.slug if obj.commodity_id else None,
        "item_id": obj.item_id,
        "batch": obj.batch,
        "sample_ref": obj.sample_ref,
        "dispenser": obj.dispenser,
        "collected_by": obj.collected_by,
        "collected_on": _date(obj.collected_on),
        "readings": dict(obj.readings or {}),
        "trials": list(obj.trials or []),
        "storage": dict(obj.storage or {}),
        "result": obj.result,
        "findings": list(obj.findings or []),
        "withdrawn": obj.is_withdrawn,
        "withdrawn_on": _date(obj.withdrawn_on),
        "withdrawn_by": obj.withdrawn_by,
        "withdrawn_reason": obj.withdrawn_reason,
        "opportunity_id": obj.opportunity_id,
        "recorded_at": obj.created_at.isoformat() if obj.created_at else None,
        **_sourced(obj),
    }


def stock_plan(obj) -> dict:
    return {
        "id": obj.pk,
        "item_id": obj.item_id,
        "enrolment_per_flw_per_week": _num(obj.enrolment_per_flw_per_week),
        "buffer_days": obj.buffer_days,
        "buffer_days_by_point": obj.buffer_days_by_point or {},
        "target_cases_by_partner": obj.target_cases_by_partner or {},
        "target_cases": obj.target_cases,
    }


def stock_count(obj) -> dict:
    return {
        "id": obj.pk,
        "supply_point_id": obj.supply_point_id,
        "item_id": obj.item_id,
        "commodity_slug": obj.commodity.slug,
        "batch": obj.batch,
        "kind": obj.kind,
        "counted_on": _date(obj.counted_on),
        "quantity": _num(obj.quantity),
        "quantity_unit": obj.quantity_unit,
        "reason": obj.reason,
        "opportunity_id": obj.opportunity_id,
        "form_submission_id": obj.form_submission_id,
        "visit_id": obj.visit_id,
        "connect_username": obj.connect_username,
        "adjustment_movement_id": obj.adjustment_movement_id,
        **_sourced(obj),
    }


def consignment(obj) -> dict:
    return {
        "id": obj.pk,
        "status": obj.status,
        "from_supply_point_id": obj.from_supply_point_id,
        "to_supply_point_id": obj.to_supply_point_id,
        "via_supply_point_id": obj.via_supply_point_id,
        "commodity_slug": obj.commodity.slug,
        "item_id": obj.item_id,
        "batch": obj.batch,
        "quantity": _num(obj.quantity),
        "quantity_unit": obj.quantity_unit,
        "reference": obj.reference,
        "carrier": obj.carrier,
        "dispatched_on": _date(obj.dispatched_on),
        "expected_on": _date(obj.expected_on),
        "received_on": _date(obj.received_on),
        "quantity_received": _num(obj.quantity_received),
        "received_by": obj.received_by,
        "shortfall_reason": obj.shortfall_reason,
        "dispatch_movement_id": obj.dispatch_movement_id,
        "receipt_movement_id": obj.receipt_movement_id,
        "opportunity_id": obj.opportunity_id,
        **_sourced(obj),
    }


def distribution(obj) -> dict:
    return {
        "id": obj.pk,
        "supply_point_id": obj.supply_point_id,
        "opportunity_id": obj.opportunity_id,
        "commodity_slug": obj.commodity.slug if obj.commodity_id else None,
        "distributed_on": _date(obj.distributed_on),
        "confirmed_on": _date(obj.confirmed_on),
        "status": obj.status,
        "reference": obj.reference,
        "message_text": obj.message_text,
        "lines": [
            {
                "id": line.pk,
                "to_supply_point_id": line.to_supply_point_id,
                "connect_username": line.connect_username,
                "item_id": line.item_id,
                "batch": line.batch,
                "quantity": _num(line.quantity),
                "quantity_given": _num(line.given),
                "quantity_received": _num(line.quantity_received),
                "received_on": _date(line.received_on),
                "received_by": line.received_by,
                "quantity_unit": line.quantity_unit,
                "movement_id": line.movement_id,
            }
            for line in obj.lines.all()
        ],
        "document_ids": [doc.pk for doc in obj.documents.all()],
        "movement_ids": [m.pk for m in obj.movements.all()],
        **_sourced(obj),
    }


def dispensing_rule(obj) -> dict:
    from connect_labs.supply_chain.stock.services import ledger

    return {
        "id": obj.pk,
        "opportunity_id": obj.opportunity_id,
        "item_id": obj.item_id,
        "item_name": obj.item.name,
        "commodity_slug": obj.item.commodity.slug,
        "unit": ledger._pack_spec(obj.item)[1],
        "lines": obj.lines,
        "forms": obj.forms,
        "reports": obj.reports,
        "cases": obj.cases,
        "resupply_supply_point_id": obj.resupply_point_id,
        "active_from": _date(obj.active_from),
        "status": obj.status,
        "estimated": obj.estimated,
    }
