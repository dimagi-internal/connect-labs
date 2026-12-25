"""Supplier update links: a door for an organisation with no labs login.

THIS REPOSITORY IS PUBLIC. Every organisation, product and number is invented.

Most of this file is adversarial, because the page behind a link is the one
place in the domain that authenticates nobody. What must hold:

  - every write goes through the ordinary operation, marked
    `supplier_reported` and attributed to the link's organisation;
  - the link reaches exactly the contracts and supply points it was issued
    for -- not another contract of the same supplier, not another programme,
    not after it expires, not after it is revoked;
  - an unknown, expired and revoked token are indistinguishable from outside;
  - the raw token is never stored.
"""

import io
import re
from datetime import timedelta
from unittest.mock import patch

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from connect_labs.labs.access.scopes import SYSTEM
from connect_labs.supply_chain.data_access import SupplyDataAccess
from connect_labs.supply_chain.models import Contract, Item, Movement, Receipt, Shipment, StockCount
from connect_labs.supply_chain.operations import call_operation
from connect_labs.supply_chain.update_links import forms, service, tokens
from connect_labs.supply_chain.update_links.models import UpdateLink, UpdateLinkSubmission

pytestmark = pytest.mark.django_db

PROGRAM = 10501
OTHER_PROGRAM = 10502


def op(da, name, **payload):
    return call_operation(name, da, payload)


@built_once
def da():
    return SupplyDataAccess(access_token="unused", program_id=PROGRAM, caller=SYSTEM)


@pytest.fixture
def other_da():
    return SupplyDataAccess(access_token="unused", program_id=OTHER_PROGRAM, caller=SYSTEM)


def _world(da, suffix=""):
    op(
        da,
        "commodity_upsert",
        data={"slug": "ors-zinc", "name": "ORS/zinc co-pack", "base_unit": "copack", "pack_unit": "carton"},
    )
    item = op(
        da,
        "item_upsert",
        data={
            "sku": f"eha-copack{suffix}",
            "name": "EHA co-pack",
            "commodity_slug": "ors-zinc",
            "base_unit": "copack",
            "pack_unit": "carton",
            "base_per_pack": 50,
        },
    )
    eha = op(da, "org_upsert", data={"slug": f"eha{suffix}", "name": f"EHA Clinics{suffix}"})
    supplier = op(da, "supplier_create", data={"org_id": eha["id"], "type": "distributor"})
    warehouse = op(
        da,
        "supply_point_upsert",
        data={
            "slug": f"eha-warehouse{suffix}",
            "name": "EHA warehouse",
            "kind": "central_store",
            "source": "we_recorded",
        },
    )
    llo = op(
        da,
        "supply_point_upsert",
        data={"slug": f"llo-store{suffix}", "name": "LLO store", "kind": "facility", "source": "we_recorded"},
    )
    ours = op(da, "org_upsert", data={"slug": f"programme{suffix}", "name": "Programme team"})

    def contract(reference):
        return op(
            da,
            "contract_create",
            data={
                "commodity_slug": "ors-zinc",
                "supplier_id": supplier["id"],
                "item_id": item["id"],
                "buyer_of_record": "programme_org",
                "buyer_org_id": ours["id"],
                "source": "we_recorded",
                "reference": reference,
                "status": "placed",
                "quantity": "100",
                "quantity_unit": "carton",
                "delivery_supply_point_id": warehouse["id"],
            },
        )

    return {
        "item": item,
        "eha": eha,
        "warehouse": warehouse,
        "llo": llo,
        "contract": contract(f"PO-1{suffix}"),
        "other_contract": contract(f"PO-2{suffix}"),
    }


@built_once
def world(da):
    return _world(da)


@built_once
def issued(da, world):
    """A link for EHA covering ONE of its two contracts and the two stores."""
    return op(
        da,
        "update_link_issue",
        data={
            "org_id": world["eha"]["id"],
            "contract_ids": [world["contract"]["id"]],
            "supply_point_ids": [world["warehouse"]["id"], world["llo"]["id"]],
            "label": "EHA — CHC co-packs",
        },
    )


def _link(issued):
    return UpdateLink.objects.get(pk=issued["id"])


class TestAResetTakesItsLinksWithIt:
    """A seeder's --reset purges the programme and seeds it again.

    The link rows are not reached by purge's cascade: an update link only
    points at its contracts through a join table, so deleting the contracts
    left the link standing -- listed on /supply/links/ as a working link that
    covers nothing, and still accepted at its URL. The same for an alert
    watching the whole programme. A reset has to take both with it.
    """

    def test_purge_removes_the_programmes_links_and_alerts_and_no_one_elses(self, da, other_da, issued):
        from connect_labs.labs.synthetic.models import SyntheticOpportunity
        from connect_labs.supply_chain.alerts.models import AlertSubscription

        SyntheticOpportunity.objects.create(
            opportunity_id=PROGRAM, program_id=PROGRAM, labs_only=True, enabled=True, label="links", allowed_domains=[]
        )
        op(
            da,
            "alert_subscription_create",
            data={"check_kinds": ["stock_below_minimum"], "recipient_email": "a@x.org"},
        )
        theirs = _world(other_da, suffix="-other")
        op(
            other_da,
            "update_link_issue",
            data={"org_id": theirs["eha"]["id"], "contract_ids": [theirs["contract"]["id"]]},
        )

        da.purge()

        assert not UpdateLink.objects.filter(program_id=PROGRAM).exists()
        assert not AlertSubscription.objects.filter(program_id=PROGRAM).exists()
        assert UpdateLink.objects.filter(program_id=OTHER_PROGRAM).count() == 1


# ---- issuing ---------------------------------------------------------------


class TestIssuing:
    def test_the_raw_token_is_returned_once_and_only_a_keyed_hash_is_stored(self, issued):
        raw = issued["token"]
        assert len(raw) >= 40
        assert issued["url"].endswith(f"/supply/u/{raw}/")
        link = _link(issued)
        assert raw not in {link.token_hash, link.token_hint, link.label}
        assert link.token_hash == tokens.hash_token(raw)
        # A bare sha256 would let a leaked table test guesses offline.
        import hashlib

        assert link.token_hash != hashlib.sha256(raw.encode()).hexdigest()

    def test_the_list_never_carries_the_token(self, da, issued):
        listed = op(da, "update_link_list")
        assert [row["id"] for row in listed] == [issued["id"]]
        assert issued["token"] not in str(listed)
        assert listed[0]["state"] == "active"
        assert listed[0]["org_name"] == "EHA Clinics"

    def test_a_link_must_cover_something(self, da, world):
        with pytest.raises(ValueError, match="at least one"):
            op(da, "update_link_issue", data={"org_id": world["eha"]["id"]})

    def test_a_link_cannot_cover_another_programmes_rows(self, da, other_da, world):
        theirs = _world(other_da, suffix="-x")
        with pytest.raises(ValueError, match="contract"):
            op(
                da,
                "update_link_issue",
                data={"org_id": world["eha"]["id"], "contract_ids": [theirs["contract"]["id"]]},
            )
        with pytest.raises(ValueError, match="supply point"):
            op(
                da,
                "update_link_issue",
                data={"org_id": world["eha"]["id"], "supply_point_ids": [theirs["warehouse"]["id"]]},
            )

    def test_expiry_is_bounded(self, da, world):
        import jsonschema

        with pytest.raises(jsonschema.ValidationError):
            op(
                da,
                "update_link_issue",
                data={"org_id": world["eha"]["id"], "contract_ids": [world["contract"]["id"]], "expires_in_days": 400},
            )

    def test_revoke_is_scoped_to_the_programme(self, da, other_da, issued):
        with pytest.raises(ValueError, match="not found"):
            op(other_da, "update_link_revoke", link_id=issued["id"])
        assert _link(issued).revoked_at is None
        op(da, "update_link_revoke", link_id=issued["id"])
        assert _link(issued).revoked_at is not None
        assert op(da, "update_link_list")[0]["state"] == "revoked"


# ---- finding a link from its token --------------------------------------


class TestTheToken:
    def test_a_good_token_finds_its_link(self, issued):
        assert tokens.find_usable_link(issued["token"]).pk == issued["id"]

    def test_unknown_expired_and_revoked_all_find_nothing(self, da, issued):
        assert tokens.find_usable_link("not-a-token") is None
        assert tokens.find_usable_link("") is None
        assert tokens.find_usable_link("x" * 5000) is None

        UpdateLink.objects.filter(pk=issued["id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        assert tokens.find_usable_link(issued["token"]) is None

        UpdateLink.objects.filter(pk=issued["id"]).update(expires_at=timezone.now() + timedelta(days=1))
        op(da, "update_link_revoke", link_id=issued["id"])
        assert tokens.find_usable_link(issued["token"]) is None


# ---- what a link can do ---------------------------------------------------


class TestWritesGoThroughTheOrdinaryOperations:
    def test_confirming_the_order_moves_the_contract_status(self, issued, world):
        link = _link(issued)
        with patch.object(service, "call_operation", wraps=service.call_operation) as called:
            service.submit(link, "confirm_order", {"contract": Contract.objects.get(pk=world["contract"]["id"])})
        assert Contract.objects.get(pk=world["contract"]["id"]).status == "confirmed"
        assert called.call_args.args[0] == "contract_update"

    def test_confirming_an_order_does_not_change_who_recorded_it(self, issued, world):
        before = Contract.objects.get(pk=world["contract"]["id"])
        service.submit(_link(issued), "confirm_order", {"contract": before})
        after = Contract.objects.get(pk=world["contract"]["id"])
        assert (after.source, after.recorded_by_org_id) == (before.source, before.recorded_by_org_id)
        assert after.source == "we_recorded"

    def test_moving_a_dispatch_does_not_change_who_recorded_it(self, da, issued, world):
        recorded = op(
            da,
            "shipment_record",
            data={"contract_id": world["contract"]["id"], "status": "dispatched", "source": "we_recorded"},
        )
        before = Shipment.objects.get(pk=recorded["id"])
        service.submit(_link(issued), "update_shipment", {"shipment": before, "status": "in_transit"})
        after = Shipment.objects.get(pk=recorded["id"])
        assert after.status == "in_transit"
        assert (after.source, after.recorded_by_org_id) == ("we_recorded", before.recorded_by_org_id)

    def test_a_shipment_is_supplier_reported_by_the_links_organisation(self, issued, world):
        link = _link(issued)
        result = service.submit(
            link,
            "record_shipment",
            {
                "contract": Contract.objects.get(pk=world["contract"]["id"]),
                "reference": "AWB-778",
                "status": "dispatched",
                "dispatched_on": timezone.now().date(),
                "quantity": "40",
                "unit_basis": "pack",
                "batch": "B-12",
            },
        )
        shipment = Shipment.objects.get(pk=result["id"])
        assert shipment.source == "supplier_reported"
        assert shipment.recorded_by_org_id == world["eha"]["id"]
        assert shipment.lines.get().quantity_unit == "carton"

    def test_a_receipt_puts_stock_in_the_ledger_attributed_to_the_supplier(self, issued, world):
        link = _link(issued)
        result = service.submit(
            link,
            "record_receipt",
            {
                "contract": Contract.objects.get(pk=world["contract"]["id"]),
                "supply_point": _point(world["warehouse"]),
                "received_on": timezone.now().date(),
                "quantity_accepted": "38",
                "quantity_rejected": "2",
                "rejection_reason": "crushed",
                "unit_basis": "pack",
            },
        )
        receipt = Receipt.objects.get(pk=result["id"])
        assert (receipt.source, receipt.recorded_by_org_id) == ("supplier_reported", world["eha"]["id"])
        movement = Movement.objects.get(receipt=receipt)
        assert movement.to_supply_point_id == world["warehouse"]["id"]

    def test_a_receipt_names_the_dispatch_it_received_and_that_dispatch_is_delivered(self, da, issued, world):
        """The IPTSc walkthrough's shape: the distributor records a dispatch on
        its link, the partner records the goods arriving on its own. Without
        the receipt naming the dispatch, the consignment read "in transit — not
        counted as stock" beside the stock it had become, and went overdue the
        day after its expected date."""
        yesterday = timezone.now().date() - timedelta(days=1)
        dispatched = op(
            da,
            "shipment_record",
            data={
                "contract_id": world["contract"]["id"],
                "status": "dispatched",
                "expected_on": (yesterday - timedelta(days=1)).isoformat(),
                "source": "supplier_reported",
            },
        )
        form = forms.RecordReceiptForm(prefix="record_receipt")
        form.limit_to_scope(service.scope_for(_link(issued)))
        assert list(form.fields["shipment"].queryset.values_list("pk", flat=True)) == [dispatched["id"]]
        assert form.fields["shipment"].required is False

        result = service.submit(
            _link(issued),
            "record_receipt",
            {
                "contract": Contract.objects.get(pk=world["contract"]["id"]),
                "shipment": Shipment.objects.get(pk=dispatched["id"]),
                "supply_point": _point(world["warehouse"]),
                "received_on": yesterday,
                "quantity_accepted": "40",
                "unit_basis": "pack",
            },
        )
        assert Receipt.objects.get(pk=result["id"]).shipment_id == dispatched["id"]
        assert Shipment.objects.get(pk=dispatched["id"]).status == "delivered"
        overdue = [c for c in op(da, "checks_list")["checks"] if c["kind"] == "shipment_overdue"]
        assert overdue == []

    def test_a_receipt_cannot_name_a_dispatch_on_another_order(self, da, issued, world):
        elsewhere = op(
            da,
            "shipment_record",
            data={"contract_id": world["other_contract"]["id"], "status": "dispatched", "source": "we_recorded"},
        )
        with pytest.raises(ValueError):
            op(
                da,
                "receipt_record",
                data={
                    "contract_id": world["contract"]["id"],
                    "shipment_id": elsewhere["id"],
                    "supply_point_id": world["warehouse"]["id"],
                    "received_on": timezone.now().date().isoformat(),
                    "source": "we_recorded",
                    "lines": [{"quantity_accepted": "1", "quantity_unit": "carton"}],
                },
            )
        assert Shipment.objects.get(pk=elsewhere["id"]).status == "dispatched"

    def test_a_partner_link_records_as_partner_reported(self, da, world):
        """SCHI's link, for the store SCHI runs, stamped the partner's own
        goods received note as `supplier_reported` -- the IPTSc walkthrough
        showed a partner's receipt labelled as the supplier's word."""
        partner = op(da, "org_upsert", data={"slug": "schi", "name": "SCHI"})
        store = op(
            da,
            "supply_point_upsert",
            data={
                "slug": "schi-store",
                "name": "SCHI store",
                "kind": "regional_store",
                "managed_by_org_id": partner["id"],
                "source": "we_recorded",
            },
        )
        issued = op(
            da,
            "update_link_issue",
            data={
                "org_id": partner["id"],
                "contract_ids": [world["contract"]["id"]],
                "supply_point_ids": [store["id"]],
            },
        )
        result = service.submit(
            _link(issued),
            "record_receipt",
            {
                "contract": Contract.objects.get(pk=world["contract"]["id"]),
                "supply_point": _point(store),
                "received_on": timezone.now().date(),
                "quantity_accepted": "5",
                "unit_basis": "pack",
            },
        )
        receipt = Receipt.objects.get(pk=result["id"])
        assert (receipt.source, receipt.recorded_by_org_id) == ("partner_reported", partner["id"])

    def test_a_stock_count_is_a_physical_count_reported_by_the_supplier(self, issued, world):
        link = _link(issued)
        result = service.submit(
            link,
            "record_stock_count",
            {
                "supply_point": _point(world["warehouse"]),
                "item": _item(world),
                "counted_on": timezone.now().date(),
                "quantity": "120",
                "unit_basis": "pack",
            },
        )
        count = StockCount.objects.get(pk=result["id"])
        assert (count.kind, count.source, count.recorded_by_org_id) == (
            "physical_count",
            "supplier_reported",
            world["eha"]["id"],
        )

    def test_a_release_is_a_transfer_between_two_points_in_scope(self, issued, world):
        link = _link(issued)
        result = service.submit(
            link,
            "record_release",
            {
                "from_supply_point": _point(world["warehouse"]),
                "to_supply_point": _point(world["llo"]),
                "item": _item(world),
                "occurred_on": timezone.now().date(),
                "quantity": "10",
                "unit_basis": "pack",
            },
        )
        movement = Movement.objects.get(pk=result["id"])
        assert movement.kind == "transfer"
        assert (movement.source, movement.recorded_by_org_id) == ("supplier_reported", world["eha"]["id"])

    def test_every_write_is_logged_against_the_link_and_audited(self, issued, world):
        link = _link(issued)
        with patch.object(service, "audit_record") as audited:
            service.submit(link, "confirm_order", {"contract": Contract.objects.get(pk=world["contract"]["id"])})
        submission = UpdateLinkSubmission.objects.get(link=link)
        assert (submission.operation, submission.result_id) == ("contract_update", world["contract"]["id"])
        assert audited.called
        metadata = audited.call_args.kwargs["metadata"]
        assert metadata["update_link_id"] == link.pk
        assert metadata["org_id"] == world["eha"]["id"]
        assert _link(issued).last_used_at is not None

    def test_confirming_a_payment_sets_the_payees_confirmation_date(self, da, issued, world):
        invoice = op(
            da,
            "invoice_record",
            data={"contract_id": world["contract"]["id"], "amount": "500.00", "source": "we_recorded"},
        )
        payment = op(
            da,
            "payment_record",
            data={"invoice_id": invoice["id"], "paid_on": "2026-09-01", "amount": "500.00", "source": "we_recorded"},
        )
        from connect_labs.supply_chain.models import Payment

        link = _link(issued)
        service.submit(
            link,
            "confirm_payment",
            {
                "payment": Payment.objects.get(pk=payment["id"]),
                "received_on": timezone.now().date(),
            },
        )
        assert Payment.objects.get(pk=payment["id"]).confirmed_by_payee_on == timezone.now().date()

        # Once confirmed, the page stops offering to confirm it again: the
        # supplier's next visit found "Confirm a payment was received" still
        # listed with the payment it had just confirmed.
        from connect_labs.supply_chain.update_links.forms import ConfirmPaymentForm

        form = ConfirmPaymentForm(scope=service.scope_for(_link(issued)))
        assert not form.is_available()


def _point(row):
    from connect_labs.supply_chain.models import SupplyPoint

    return SupplyPoint.objects.get(pk=row["id"])


def _item(world):
    from connect_labs.supply_chain.models import Item

    return Item.objects.get(pk=world["item"]["id"])


class TestTheScopeHolds:
    """The service is the second line: the form's querysets are the first. A
    caller that reaches `submit` with a row the form would never have offered
    is still refused, and nothing is written."""

    def test_another_contract_of_the_same_supplier_is_refused(self, issued, world):
        link = _link(issued)
        other = Contract.objects.get(pk=world["other_contract"]["id"])
        with pytest.raises(service.OutOfScope):
            service.submit(link, "confirm_order", {"contract": other})
        assert Contract.objects.get(pk=other.pk).status == "placed"
        with pytest.raises(service.OutOfScope):
            service.submit(
                link,
                "record_shipment",
                {"contract": other, "status": "dispatched", "quantity": "1", "unit_basis": "pack"},
            )
        assert not Shipment.objects.exists()

    def test_another_programmes_contract_and_point_are_refused(self, other_da, issued, world):
        theirs = _world(other_da, suffix="-x")
        link = _link(issued)
        with pytest.raises(service.OutOfScope):
            service.submit(link, "confirm_order", {"contract": Contract.objects.get(pk=theirs["contract"]["id"])})
        with pytest.raises(service.OutOfScope):
            service.submit(
                link,
                "record_stock_count",
                {
                    "supply_point": _point(theirs["warehouse"]),
                    "item": _item(world),
                    "counted_on": timezone.now().date(),
                    "quantity": "1",
                    "unit_basis": "pack",
                },
            )
        assert not StockCount.objects.exists()

    def test_a_point_outside_the_link_is_refused_even_as_a_destination(self, da, issued, world):
        elsewhere = op(
            da,
            "supply_point_upsert",
            data={"slug": "elsewhere", "name": "Elsewhere", "kind": "facility", "source": "we_recorded"},
        )
        link = _link(issued)
        with pytest.raises(service.OutOfScope):
            service.submit(
                link,
                "record_release",
                {
                    "from_supply_point": _point(world["warehouse"]),
                    "to_supply_point": _point(elsewhere),
                    "item": _item(world),
                    "occurred_on": timezone.now().date(),
                    "quantity": "1",
                    "unit_basis": "pack",
                },
            )
        assert not Movement.objects.exists()

    def test_an_expired_or_revoked_link_writes_nothing(self, da, issued, world):
        link = _link(issued)
        UpdateLink.objects.filter(pk=link.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        with pytest.raises(service.OutOfScope):
            service.submit(
                _link(issued), "confirm_order", {"contract": Contract.objects.get(pk=world["contract"]["id"])}
            )
        UpdateLink.objects.filter(pk=link.pk).update(expires_at=timezone.now() + timedelta(days=1))
        op(da, "update_link_revoke", link_id=link.pk)
        with pytest.raises(service.OutOfScope):
            service.submit(
                _link(issued), "confirm_order", {"contract": Contract.objects.get(pk=world["contract"]["id"])}
            )
        assert Contract.objects.get(pk=world["contract"]["id"]).status == "placed"


# ---- the public page --------------------------------------------------------


def _url(token):
    return reverse("supply_chain:update_link_public", args=[token])


class TestThePublicPage:
    def test_it_needs_no_login_and_shows_only_what_is_in_scope(self, client, issued, world):
        response = client.get(_url(issued["token"]))
        assert response.status_code == 200
        body = response.content.decode()
        assert "EHA Clinics" in body
        assert "PO-1" in body
        assert "PO-2" not in body, "the page shows a contract outside the link's scope"
        assert response["X-Robots-Tag"] == "noindex, nofollow"
        assert response["Referrer-Policy"] == "same-origin"

    def test_each_dispatch_says_how_much_it_carried(self, client, da, issued, world):
        """A supplier who has just recorded a dispatch saw it listed with a
        reference and a status but not the quantity it had typed."""
        op(
            da,
            "shipment_record",
            data={
                "contract_id": world["contract"]["id"],
                "reference": "AWB-9",
                "status": "dispatched",
                "source": "supplier_reported",
                "lines": [{"quantity": "40", "quantity_unit": "carton"}],
            },
        )
        body = client.get(_url(issued["token"])).content.decode()
        assert re.search(r"AWB-9 — 40 cartons, dispatched", body)

    def test_unknown_expired_and_revoked_look_identical(self, client, da, issued):
        unknown = client.get(_url("definitely-not-a-token"))
        UpdateLink.objects.filter(pk=issued["id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        expired = client.get(_url(issued["token"]))
        UpdateLink.objects.filter(pk=issued["id"]).update(expires_at=timezone.now() + timedelta(days=1))
        op(da, "update_link_revoke", link_id=issued["id"])
        revoked = client.get(_url(issued["token"]))
        assert unknown.status_code == expired.status_code == revoked.status_code == 404
        assert unknown.content == expired.content == revoked.content

    def test_the_page_says_what_was_recorded_not_just_that_something_was(self, client, issued, world):
        """After a receipt the banner read "Recorded: record goods received" --
        not what was received. The supplier who just typed 96 and 4 had no way
        to see the programme got 96 and 4, and neither did anyone watching."""
        response = client.post(
            _url(issued["token"]),
            {
                "action": "record_receipt",
                "record_receipt-contract": world["contract"]["id"],
                "record_receipt-supply_point": world["warehouse"]["id"],
                "record_receipt-received_on": "2026-09-20",
                "record_receipt-reference": "GRN-7",
                "record_receipt-quantity_accepted": "96",
                "record_receipt-quantity_rejected": "4",
                "record_receipt-rejection_reason": "crushed",
                "record_receipt-unit_basis": "pack",
                "record_receipt-batch": "B-1",
                "record_receipt-received_by": "Test Receiver",
            },
            follow=True,
        )
        body = response.content.decode()
        assert "signed for by Test Receiver" in body
        assert "96 cartons accepted" in body
        assert "4 rejected (crushed)" in body
        assert "B-1" in body and "EHA warehouse" in body

        client.post(
            _url(issued["token"]),
            {
                "action": "record_release",
                "record_release-from_supply_point": world["warehouse"]["id"],
                "record_release-to_supply_point": world["llo"]["id"],
                "record_release-item": world["item"]["id"],
                "record_release-occurred_on": "2026-09-21",
                "record_release-quantity": "30",
                "record_release-unit_basis": "pack",
            },
        )
        body = client.get(_url(issued["token"]) + "?done=record_release").content.decode()
        assert "30 cartons from EHA warehouse to LLO store" in body
        # The read-back names what was released, not only how many.
        item_name = Item.objects.get(pk=world["item"]["id"]).name
        assert f"to LLO store ({item_name})" in body

    def _sign(self, client, issued, world, **extra):
        fields = {
            "contract": world["contract"]["id"],
            "supply_point": world["warehouse"]["id"],
            "received_on": "2026-09-20",
            "quantity_accepted": "10",
            "unit_basis": "pack",
            **extra,
        }
        return client.post(
            _url(issued["token"]),
            {"action": "record_receipt", **{f"record_receipt-{k}": v for k, v in fields.items()}},
        )

    def test_goods_cannot_be_received_without_somebody_signing_for_them(self, client, issued, world):
        assert "This field is required" in self._sign(client, issued, world).content.decode()
        assert not Receipt.objects.exists()

    def test_signing_with_a_photo_keeps_the_name_and_the_picture_on_the_receipt(self, client, issued, world):
        picture = io.BytesIO()
        Image.new("RGB", (8, 8), "white").save(picture, "JPEG")
        photo = SimpleUploadedFile("cartons.jpg", picture.getvalue(), content_type="text/html")
        self._sign(client, issued, world, received_by="Test Receiver", photo=photo)
        receipt = Receipt.objects.get()
        assert receipt.received_by == "Test Receiver"
        document = receipt.documents.get()
        assert (document.kind, document.content_type) == ("photo", "image/jpeg")

    def test_the_photo_is_shown_back_before_it_is_sent(self, client, issued):
        body = client.get(_url(issued["token"])).content.decode()
        assert "data-photo-preview" in body
        assert "supply_chain/photo_preview" in body

    def test_a_file_that_is_not_a_picture_is_refused_and_nothing_is_received(self, client, issued, world):
        fake = SimpleUploadedFile("cartons.jpg", b"<html>", content_type="image/jpeg")
        self._sign(client, issued, world, received_by="Test Receiver", photo=fake)
        assert not Receipt.objects.exists()

    def test_posting_an_action_writes_and_redirects_back(self, client, issued, world):
        response = client.post(
            _url(issued["token"]), {"action": "confirm_order", "confirm_order-contract": world["contract"]["id"]}
        )
        assert response.status_code == 302
        assert response["Location"] == _url(issued["token"]) + "?done=confirm_order"
        assert Contract.objects.get(pk=world["contract"]["id"]).status == "confirmed"

    def test_posting_another_contracts_id_is_refused_by_the_form(self, client, issued, world):
        response = client.post(
            _url(issued["token"]),
            {"action": "confirm_order", "confirm_order-contract": world["other_contract"]["id"]},
        )
        assert response.status_code == 200
        assert Contract.objects.get(pk=world["other_contract"]["id"]).status == "placed"

    def test_the_form_is_csrf_protected(self, issued, world):
        from django.test import Client

        strict = Client(enforce_csrf_checks=True)
        response = strict.post(
            _url(issued["token"]), {"action": "confirm_order", "confirm_order-contract": world["contract"]["id"]}
        )
        assert response.status_code == 403
        assert Contract.objects.get(pk=world["contract"]["id"]).status == "placed"

    def test_a_browser_can_submit_the_form_it_was_given(self, issued, world):
        """The page's own referrer policy must not break its own forms.

        Under `Referrer-Policy: no-referrer` a browser sends `Origin: null` on
        a form POST (Fetch spec, "serializing a request origin"), and Django's
        CSRF check refuses a null origin. The test client sends no Origin at
        all, so every other test here passed while every real submission on
        labs came back 403 -- found by filming the supplier using the link.
        This replays the POST with the Origin a browser would actually send.
        """
        import re

        from django.test import Client

        browser = Client(enforce_csrf_checks=True)
        page = browser.get(_url(issued["token"]))
        policy = page["Referrer-Policy"]
        assert re.search(
            r'<meta name="referrer" content="%s">' % re.escape(policy), page.content.decode()
        ), "the meta tag and the header disagree, and a browser obeys the stricter one"
        # What a browser serialises as the Origin of a same-origin POST.
        origin = "null" if policy == "no-referrer" else "http://testserver"
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode()).group(1)
        response = browser.post(
            _url(issued["token"]),
            {
                "csrfmiddlewaretoken": token,
                "action": "confirm_order",
                "confirm_order-contract": world["contract"]["id"],
            },
            HTTP_ORIGIN=origin,
        )
        assert response.status_code == 302, "a supplier's own browser was refused by CSRF"
        assert Contract.objects.get(pk=world["contract"]["id"]).status == "confirmed"

    def test_the_token_never_leaves_for_another_site(self, client, issued):
        """No referrer to other origins: the URL is the credential."""
        response = client.get(_url(issued["token"]))
        assert response["Referrer-Policy"] in ("same-origin", "no-referrer")

    def test_repeated_bad_tokens_are_throttled(self, client):
        from django.core.cache import cache

        cache.clear()
        codes = [client.get(_url(f"guess-{n}")).status_code for n in range(40)]
        assert 429 in codes
        cache.clear()

    def test_rotating_a_forged_forwarded_address_does_not_escape_the_throttle(self, client):
        from django.core.cache import cache

        cache.clear()
        # The load balancer appends the address it saw; everything left of
        # that is whatever the caller sent.
        codes = [
            client.get(_url(f"guess-{n}"), HTTP_X_FORWARDED_FOR=f"10.0.0.{n}, 203.0.113.9").status_code
            for n in range(40)
        ]
        assert 429 in codes
        cache.clear()

    def test_the_token_never_reaches_the_audit_trail(self, client, issued, world):
        from connect_labs.audit_trail.models import AuditEvent

        client.post(
            _url(issued["token"]), {"action": "confirm_order", "confirm_order-contract": world["contract"]["id"]}
        )
        paths = list(AuditEvent.objects.values_list("path", flat=True))
        assert paths, "the write was not audited"
        assert not any(issued["token"] in path for path in paths)

    def test_the_token_never_reaches_analytics(self, client, issued):
        body = client.get(_url(issued["token"])).content.decode()
        assert "labs-analytics" not in body


class TestTheStaffScreens:
    @pytest.fixture
    def user(self, django_user_model):
        return django_user_model.objects.create(username="amina", email="amina@example.org")

    @pytest.fixture
    def scoped(self, client, user):
        client.force_login(user)
        session = client.session
        session["labs_oauth"] = {"access_token": "t", "expires_at": 9999999999}
        session.save()
        return client

    def test_issuing_shows_the_link_once(self, scoped, world):
        with (
            patch("connect_labs.supply_chain.form_views._access") as access,
            patch("connect_labs.supply_chain.form_views.has_program_context", return_value=True),
        ):
            access.return_value = SupplyDataAccess(access_token="unused", program_id=PROGRAM, caller=SYSTEM)
            response = scoped.post(
                reverse("supply_chain:update_link_issue"),
                {
                    "org": world["eha"]["id"],
                    "contracts": [world["contract"]["id"]],
                    "supply_points": [world["warehouse"]["id"]],
                    "expires_in_days": 30,
                    "label": "EHA",
                },
            )
        assert response.status_code == 200
        body = response.content.decode()
        match = re.search(r"/supply/u/([A-Za-z0-9_\-]+)/", body)
        assert match, "the issued link is not shown"
        assert tokens.find_usable_link(match.group(1)) is not None


class TestTheReadBackSaysWhatThatSubmissionReported:
    """CodeRabbit on #1975: a recorded shipment read back as its reference and
    status only; every submission was re-read from the row as it is NOW, so a
    dispatch later moved to customs rewrote what the first submission said;
    and the order page filtered submissions in Python."""

    def _dispatch(self, issued, world, **extra):
        return service.submit(
            _link(issued),
            "record_shipment",
            {
                "contract": Contract.objects.get(pk=world["contract"]["id"]),
                "reference": "AWB-31",
                "status": "dispatched",
                "quantity": "40",
                "unit_basis": "pack",
                "batch": "B-12",
                **extra,
            },
        )

    def test_a_recorded_shipment_reads_back_its_quantity_and_batch(self, issued, world):
        self._dispatch(issued, world)
        (update,) = service.updates_for_contract(Contract.objects.get(pk=world["contract"]["id"]))
        assert "40 cartons" in update["detail"]
        assert "batch B-12" in update["detail"]
        assert "AWB-31" in update["detail"]

    def test_each_submission_keeps_what_it_reported_when_the_row_moves_on(self, issued, world):
        recorded = self._dispatch(issued, world)
        service.submit(
            _link(issued),
            "update_shipment",
            {"shipment": Shipment.objects.get(pk=recorded["id"]), "status": "at_customs"},
        )
        updates = service.updates_for_contract(Contract.objects.get(pk=world["contract"]["id"]))
        newest, first = updates
        assert "at customs" in newest["detail"]
        assert "dispatched" in first["detail"] and "at customs" not in first["detail"]
        # The public page reads the same snapshot.
        first_submission = UpdateLinkSubmission.objects.order_by("pk").first()
        assert "dispatched" in service.describe(first_submission)

    def test_the_order_page_asks_the_database_for_its_submissions(
        self, da, issued, world, django_assert_max_num_queries
    ):
        other = op(
            da,
            "update_link_issue",
            data={"org_id": world["eha"]["id"], "contract_ids": [world["other_contract"]["id"]]},
        )
        for n in range(5):
            service.submit(
                UpdateLink.objects.get(pk=other["id"]),
                "record_shipment",
                {
                    "contract": Contract.objects.get(pk=world["other_contract"]["id"]),
                    "reference": f"ELSEWHERE-{n}",
                    "quantity": "1",
                    "unit_basis": "pack",
                },
            )
        self._dispatch(issued, world)
        contract = Contract.objects.get(pk=world["contract"]["id"])
        with django_assert_max_num_queries(2):
            updates = service.updates_for_contract(contract)
        assert [u["detail"].split(":")[0] for u in updates] == ["AWB-31"]


class TestHistoryNamesThePartner:
    """A link's write is the partner reporting for itself, not an import."""

    def test_a_submission_reads_supplier_and_the_orgs_name_on_the_order_timeline(self, issued, world):
        from connect_labs.supply_chain.history.models import OperationCall, Revision
        from connect_labs.supply_chain.history.timeline import timeline_for_contract

        service.submit(_link(issued), "confirm_order", {"contract": Contract.objects.get(pk=world["contract"]["id"])})

        call = OperationCall.objects.get(operation="contract_update")
        assert (call.channel, call.acting_org_id, call.actor) == ("supplier", world["eha"]["id"], None)
        # The submission row is part of what the partner did, recorded against the same call.
        submission = UpdateLinkSubmission.objects.get()
        # Filtered by model too: another model's revision can share the pk, depending on
        # which tests ran first on this database (a collision, not a second submission).
        from django.contrib.contenttypes.models import ContentType

        submission_type = ContentType.objects.get_for_model(UpdateLinkSubmission)
        revision = Revision.objects.get(content_type=submission_type, object_id=str(submission.pk), action="create")
        assert revision.call == call
        entries = timeline_for_contract(world["contract"]["id"], program_id=PROGRAM)
        assert "Supplier · EHA Clinics" in {entry.actor for entry in entries}
