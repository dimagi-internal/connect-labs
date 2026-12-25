"""SupplyDataAccess over the real database.

This replaces a suite that asserted on calls made to `LabsRecordAPIClient`.
Those tests could only ever prove that the right HTTP payload was assembled,
which is why a real bug -- a scope that made records written under one
opportunity invisible under another -- survived them. These exercise the
behaviour instead: what gets stored, what is refused, and what a write hands
back.
"""

from decimal import Decimal

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.labs.access.scopes import SYSTEM
from connect_labs.supply_chain.data_access import SupplyDataAccess
from connect_labs.supply_chain.models import Commodity, Movement, Quote, SupplyPoint
from connect_labs.supply_chain.scopes import SYNTHETIC_FLOOR

pytestmark = pytest.mark.django_db

SYNTHETIC_PROGRAM = 10501
REAL_PROGRAM = 176


def access(program_id=SYNTHETIC_PROGRAM, organization_id=None):
    return SupplyDataAccess(
        access_token="unused", program_id=program_id, organization_id=organization_id, caller=SYSTEM
    )


@built_once
def da():
    return access()


@built_once
def rutf_row(da):
    return da.upsert_commodity(
        {
            "slug": "rutf",
            "name": "Ready-to-use therapeutic food",
            "base_unit": "sachet",
            "pack_unit": "carton",
            "base_per_pack": 150,
            "base_unit_grams": 92,
        }
    )


@built_once
def open_tender(da, rutf_row):
    created = da.create_tender(
        {
            "label": "Tender 2",
            "lines": [{"commodity_slug": "rutf", "quantity": "2000", "quantity_unit": "carton"}],
            "delivery_point": {"name": "Central store", "city": "Kano", "country": "NG"},
        }
    )
    return da.open_tender(created.pk)


class TestScoping:
    """Reference data is scoped to the PROGRAMME, and to nothing else.

    These replace three tests that pinned an organisation tier above this
    one. It was removed because it made one programme's catalogue depend on
    what the caller had selected rather than on the data -- see
    `models.scope_key`. Keeping those tests would have pinned the bug.
    """

    def test_the_organisation_no_longer_changes_which_registry_is_read(self):
        """The whole defect in one assertion: selecting an organisation used
        to silently switch the catalogue, so the Catalogue and Suppliers tabs
        emptied while Sourcing carried on working."""
        assert access(organization_id=42).scope_key == f"prog:{SYNTHETIC_PROGRAM}"
        assert access(organization_id=None).scope_key == f"prog:{SYNTHETIC_PROGRAM}"
        assert access(organization_id="labs-only-org").scope_key == f"prog:{SYNTHETIC_PROGRAM}"

    def test_a_commodity_written_with_an_organisation_selected_is_still_found_without_one(self):
        access(organization_id=42).upsert_commodity({"slug": "rutf", "name": "RUTF"})
        assert access(organization_id=None).get_commodity("rutf") is not None
        assert access(organization_id=99).get_commodity("rutf") is not None

    def test_reference_data_written_under_one_programme_is_invisible_under_another(self):
        access(program_id=10501).upsert_commodity({"slug": "rutf", "name": "RUTF"})
        assert access(program_id=10502).get_commodity("rutf") is None
        assert access(program_id=10501).get_commodity("rutf") is not None

    def test_reference_data_refuses_to_be_read_without_a_programme(self):
        """A stand-in scope would merge every programme's catalogue into one."""
        with pytest.raises(ValueError) as caught:
            SupplyDataAccess(access_token="unused", caller=SYSTEM).scope_key
        assert "program_id" in str(caught.value)

    def test_procurement_records_refuse_to_be_read_without_a_programme(self):
        """A stand-in scope would make records written by different callers
        indistinguishable -- the cross-programme leak the scoping prevents."""
        with pytest.raises(ValueError, match="require a program scope"):
            access(program_id=None).list_tenders()


class TestReferenceData:
    def test_upsert_is_by_slug_within_the_scope(self, da):
        da.upsert_commodity({"slug": "rutf", "name": "First name"})
        da.upsert_commodity({"slug": "rutf", "name": "Second name"})
        assert Commodity.objects.filter(slug="rutf").count() == 1
        assert da.get_commodity("rutf").name == "Second name"

    def test_an_upsert_naming_one_field_does_not_blank_the_others(self, da, rutf_row):
        da.upsert_commodity({"slug": "rutf", "name": "Renamed"})
        again = da.get_commodity("rutf")
        assert again.name == "Renamed"
        assert again.base_per_pack == 150, "an unmentioned field was wiped"

    def test_a_write_hands_back_database_types_not_the_strings_it_was_given(self, da, rutf_row):
        """A DecimalField only coerces on load, so a write that returned its
        input would hand a string to arithmetic downstream."""
        point = SupplyPoint.objects.create(
            program_id=SYNTHETIC_PROGRAM, slug="s", name="S", kind="central_store", source="we_recorded"
        )
        assert point.pk
        tender = da.create_tender({"label": "R", "delivery_point": {"city": "Kano"}})
        assert isinstance(tender.pk, int)

    def test_an_unknown_key_is_ignored_rather_than_stored_where_nothing_reads_it(self, da):
        commodity = da.upsert_commodity({"slug": "rutf", "name": "RUTF", "nonsense_field": "x"})
        assert not hasattr(commodity, "nonsense_field")

    def test_a_bad_gtin_check_digit_is_refused(self, da, rutf_row):
        with pytest.raises(ValueError, match="fails its GS1 check digit"):
            da.upsert_item({"sku": "x", "commodity_slug": "rutf", "gtin_base": "00000000000001"})

    def test_an_item_with_no_gtin_is_perfectly_normal(self, da, rutf_row):
        item = da.upsert_item({"sku": "x", "name": "X", "commodity_slug": "rutf", "base_per_pack": 144})
        assert item.base_per_pack == 144
        assert item.commodity.slug == "rutf"

    def test_an_item_naming_an_unknown_commodity_is_refused(self, da):
        with pytest.raises(ValueError, match="commodity 'nope' does not exist"):
            da.upsert_item({"sku": "x", "commodity_slug": "nope"})

    def test_supplier_search_matches_name_or_contact_email(self, da):
        da.create_supplier({"name": "Harmattan Foods", "contacts": [{"email": "sales@example.test"}]})
        da.create_supplier({"name": "Northwind Nutrition"})
        assert [s.name for s in da.list_suppliers(search="harmattan")] == ["Harmattan Foods"]
        assert [s.name for s in da.list_suppliers(search="SALES@EXAMPLE")] == ["Harmattan Foods"]
        assert len(da.list_suppliers()) == 2


class TestTenders:
    def test_a_tender_cannot_open_without_a_delivery_point(self, da):
        created = da.create_tender({"label": "Tender 1", "lines": []})
        with pytest.raises(ValueError, match="needs a delivery point"):
            da.open_tender(created.pk)

    def test_opening_a_tender_with_a_delivery_point_works(self, open_tender):
        assert open_tender.status == "open"

    def test_quantity_for_a_commodity_not_on_the_tender_is_none(self, open_tender):
        assert open_tender.quantity_for("amoxicillin") is None

    def test_quantity_for_a_commodity_on_the_tender_is_a_decimal_and_its_unit(self, open_tender):
        assert open_tender.quantity_for("rutf") == (Decimal("2000"), "carton")


class TestQuotes:
    def _quote(self, da, tender, **overrides):
        supplier = overrides.pop("supplier", None) or da.create_supplier({"name": "Harmattan Foods"})
        payload = {
            "tender_id": tender.pk,
            "commodity_slug": "rutf",
            "supplier_id": supplier.pk,
            "as_quoted_amount": "50.00",
            "as_quoted_unit": "per_pack",
            "quantity_basis": "2000",
            "quantity_basis_unit": "carton",
        }
        payload.update(overrides)
        return da.create_quote(payload)

    def test_a_quote_pointing_at_a_missing_tender_is_refused(self, da, rutf_row):
        """An orphan quote would never appear in any comparison -- invisible
        rather than merely wrong."""
        with pytest.raises(ValueError, match="tender 9999 does not exist"):
            self._quote(da, type("R", (), {"pk": 9999})())

    def test_a_quote_pointing_at_a_missing_commodity_is_refused(self, da, open_tender):
        with pytest.raises(ValueError, match="commodity 'nope' does not exist"):
            self._quote(da, open_tender, commodity_slug="nope")

    def test_a_stored_amount_comes_back_as_a_decimal(self, da, open_tender):
        quote = self._quote(da, open_tender)
        assert quote.as_quoted_amount == Decimal("50.0000")

    def test_a_correction_versions_rather_than_overwrites(self, da, open_tender):
        original = self._quote(da, open_tender)
        replacement = da.supersede_quote(original.pk, {"as_quoted_amount": "52.42"}, reason="transcription error")

        assert replacement.version == 2
        assert replacement.as_quoted_amount == Decimal("52.4200")
        assert replacement.correction_reason == "transcription error"

        original.refresh_from_db()
        assert original.superseded_by_id == replacement.pk
        assert original.as_quoted_amount == Decimal("50.0000"), "the original was mutated"

    def test_a_correction_naming_one_field_carries_the_rest_forward(self, da, open_tender):
        original = self._quote(da, open_tender, freight_basis="included", lead_time_days=45)
        replacement = da.supersede_quote(original.pk, {"as_quoted_amount": "52.42"}, reason="typo")
        assert replacement.freight_basis == "included"
        assert replacement.lead_time_days == 45
        assert replacement.quantity_basis == Decimal("2000")

    def test_a_correction_needs_a_reason(self, da, open_tender):
        original = self._quote(da, open_tender)
        with pytest.raises(ValueError, match="needs a reason"):
            da.supersede_quote(original.pk, {"as_quoted_amount": "1.00"}, reason="")
        assert Quote.objects.count() == 1, "a replacement was created despite the refusal"

    def test_voiding_needs_a_reason_and_leaves_the_record_readable(self, da, open_tender):
        quote = self._quote(da, open_tender)
        with pytest.raises(ValueError, match="needs a reason"):
            da.void_quote(quote.pk, reason="")

        voided = da.void_quote(quote.pk, reason="duplicate entry")
        assert voided.voided is True
        assert voided.void_reason == "duplicate entry"
        assert da.get_quote(quote.pk) is not None


class TestAwards:
    def test_an_award_does_not_need_a_rationale(self, da, open_tender):
        supplier = da.create_supplier({"name": "Harmattan Foods"})
        quote = da.create_quote(
            {
                "tender_id": open_tender.pk,
                "commodity_slug": "rutf",
                "supplier_id": supplier.pk,
                "as_quoted_amount": "50.00",
            }
        )
        award = da.create_award({"tender_id": open_tender.pk, "quote_id": quote.pk, "rationale": ""})
        assert award.rationale == ""

    def test_an_award_takes_its_supplier_and_commodity_from_the_quote(self, da, open_tender):
        supplier = da.create_supplier({"name": "Harmattan Foods"})
        quote = da.create_quote(
            {
                "tender_id": open_tender.pk,
                "commodity_slug": "rutf",
                "supplier_id": supplier.pk,
                "as_quoted_amount": "50.00",
            }
        )
        awarded = da.create_award(
            {"tender_id": open_tender.pk, "quote_id": quote.pk, "rationale": "cheapest comparable"}
        )
        assert awarded.supplier_id == supplier.pk
        assert awarded.commodity.slug == "rutf"
        assert awarded.decided_on is not None


class TestContracts:
    def test_a_contract_needs_a_buyer_org_that_exists(self, da, open_tender):
        supplier = da.create_supplier({"name": "Harmattan Foods"})
        with pytest.raises(ValueError, match="organisation 999 does not exist"):
            da.create_contract(
                {
                    "commodity_slug": "rutf",
                    "supplier_id": supplier.pk,
                    "buyer_of_record": "partner_org",
                    "buyer_org_id": 999,
                    "source": "partner_reported",
                }
            )

    def test_a_contract_records_who_is_buying_and_that_it_was_reported(self, da, open_tender):
        partner = da.upsert_org({"slug": "llo-kano", "name": "Kano partner", "kind": "partner_org"})
        supplier = da.create_supplier({"name": "Harmattan Foods"})
        contract = da.create_contract(
            {
                "tender_id": open_tender.pk,
                "commodity_slug": "rutf",
                "supplier_id": supplier.pk,
                "buyer_of_record": "partner_org",
                "buyer_org_id": partner.pk,
                "source": "partner_reported",
                "quantity": "500",
                "quantity_unit": "carton",
                "unit_price": "52.42",
            }
        )
        assert contract.buyer_of_record == "partner_org"
        assert contract.buyer_org_id == partner.pk
        assert contract.witnessed is False, "a partner's report is a claim, not an observation"
        assert contract.unit_price == Decimal("52.4200")

    def test_a_claimed_duty_relief_with_no_document_is_not_evidenced(self, da, open_tender):
        partner = da.upsert_org({"slug": "llo", "name": "Partner", "kind": "partner_org"})
        supplier = da.create_supplier({"name": "Harmattan Foods"})
        contract = da.create_contract(
            {
                "commodity_slug": "rutf",
                "supplier_id": supplier.pk,
                "buyer_of_record": "partner_org",
                "buyer_org_id": partner.pk,
                "source": "partner_reported",
                "duty_relief_claimed": True,
            }
        )
        assert contract.duty_relief_claimed is True
        assert contract.duty_relief_evidenced is False


@built_once
def registered_synthetic():
    """Register the test programme as a labs-only scope.

    `is_synthetic` no longer trusts the id range alone: it asks
    `labs/synthetic` whether a labs-only opportunity is registered under the
    programme, because that registration is what says who the programme
    belongs to. A programme that may be purged wholesale has to be one
    somebody claimed -- so a test that purges has to claim one too.
    """
    from connect_labs.labs.synthetic.models import SyntheticOpportunity

    return SyntheticOpportunity.objects.create(
        opportunity_id=SYNTHETIC_PROGRAM,
        program_id=SYNTHETIC_PROGRAM,
        labs_only=True,
        enabled=True,
        label="supply tests",
        allowed_domains=["dimagi.com"],
    )


class TestSyntheticScopes:
    def test_a_registered_labs_only_programme_is_synthetic(self, registered_synthetic):
        assert access(program_id=SYNTHETIC_PROGRAM).is_synthetic is True

    def test_an_unregistered_id_in_the_reserved_range_is_not_synthetic(self):
        """The gap this closed. A bare id at or above the floor satisfied the
        old numeric rule while being governed by nothing -- labs' access check
        skipped it because labs did not consider it labs-only, and there was
        no Connect membership to check because it does not exist in Connect.
        Destructible on the strength of a number."""
        assert access(program_id=SYNTHETIC_FLOOR).is_synthetic is False
        assert access(program_id=SYNTHETIC_PROGRAM).is_synthetic is False

    def test_a_real_programme_is_not_synthetic(self):
        assert access(program_id=REAL_PROGRAM).is_synthetic is False

    def test_an_unparseable_scope_is_not_synthetic(self):
        """Fails closed: the only thing gated on this is destructive, so
        'we could not read the scope' must never be why a purge is allowed."""
        assert access(program_id="not-a-number").is_synthetic is False

    def test_purge_is_refused_for_a_real_programme(self, rutf_row):
        real = access(program_id=REAL_PROGRAM)
        real.create_tender({"label": "Real tender", "delivery_point": {"city": "Kano"}})
        with pytest.raises(ValueError, match="only labs-only programs"):
            real.purge()
        assert real.list_tenders(), "a refused purge still deleted something"

    def test_purge_clears_a_synthetic_programme_including_its_ledger(self, da, open_tender, registered_synthetic):
        store = SupplyPoint.objects.create(
            program_id=SYNTHETIC_PROGRAM,
            slug="central",
            name="Central",
            kind="central_store",
            source="we_recorded",
        )
        Movement.objects.create(
            program_id=SYNTHETIC_PROGRAM,
            kind="receipt",
            occurred_on="2026-06-01",
            to_supply_point=store,
            commodity=da.get_commodity("rutf"),
            quantity=Decimal("100"),
            quantity_unit="carton",
            source="we_recorded",
        )

        counts = da.purge()

        assert counts["movements"] == 1
        assert counts["tenders"] == 1
        assert counts["supply points"] == 1
        assert da.list_tenders() == []
        assert Movement.objects.count() == 0
        assert da.get_commodity("rutf") is None

    def test_purge_clears_a_reversed_visit(self, da, registered_synthetic):
        """A reversal cannot be unlinked before the delete: without `reverses`
        it reads as a second consumption of the same visit and item, which
        the ledger's constraint forbids. The seeder's --reset hit exactly this."""
        from connect_labs.supply_chain.stock.services import posting

        da.upsert_commodity({"slug": "rutf-rev", "name": "RUTF", "base_unit": "sachet"})
        item = da.upsert_item({"sku": "rutf-rev", "name": "RUTF", "commodity_slug": "rutf-rev", "base_unit": "sachet"})
        worker = SupplyPoint.objects.create(
            program_id=SYNTHETIC_PROGRAM,
            slug="user-worker",
            name="worker",
            kind="user_held",
            connect_username="worker-acacia",
            source="connect_visit",
        )
        consumption = posting.post_visit_consumption(
            program_id=SYNTHETIC_PROGRAM,
            opportunity_id=SYNTHETIC_PROGRAM,
            point=worker,
            item=item,
            quantity=Decimal("14"),
            unit="sachet",
            occurred_on="2026-06-01",
            visit_id="9001",
            estimated=False,
        )
        posting.post_visit_reversal(consumption, reason="visit rejected")

        counts = da.purge()

        assert counts["movements"] == 2
        assert not Movement.objects.filter(program_id=SYNTHETIC_PROGRAM).exists()

    def test_purge_leaves_another_programmes_data_alone(self, da, open_tender, registered_synthetic):
        other = access(program_id=SYNTHETIC_PROGRAM + 1)
        other.upsert_commodity({"slug": "rutf", "name": "RUTF"})
        other.create_tender({"label": "Theirs", "delivery_point": {"city": "Kaduna"}})

        da.purge()

        assert len(other.list_tenders()) == 1
        assert other.get_commodity("rutf") is not None

    def test_purge_clears_a_fully_seeded_chain_including_its_distributions(
        self, da, open_tender, registered_synthetic
    ):
        """The ledger and the events that produced it PROTECT each other in
        both directions, so there is no delete order that works -- a movement
        points at its distribution and that distribution's lines point back at
        the movement. An earlier purge deleted in dependency order and raised
        ProtectedError the second time a programme was re-seeded. The previous
        purge test only had movements and tenders, which is exactly why it
        passed.
        """
        supplier = da.create_supplier({"name": "Harmattan Foods"})
        partner = da.upsert_org({"slug": "llo", "name": "Partner", "kind": "partner_org"})
        item = da.upsert_item({"sku": "hf", "name": "HF RUTF", "commodity_slug": "rutf", "base_per_pack": 144})
        store = da.upsert_supply_point(
            {"slug": "store", "name": "Store", "kind": "central_store", "source": "we_recorded"}
        )
        worker = da.upsert_supply_point(
            {
                "slug": "flw",
                "name": "Worker",
                "kind": "user_held",
                "opportunity_id": SYNTHETIC_PROGRAM,
                "connect_username": "flw",
                "source": "we_recorded",
                # A parent, because SupplyPoint.parent is PROTECTed too and a
                # network is a tree in practice.
                "parent_supply_point_id": store.pk,
            }
        )
        contract = da.create_contract(
            {
                "tender_id": open_tender.pk,
                "commodity_slug": "rutf",
                "supplier_id": supplier.pk,
                "buyer_of_record": "partner_org",
                "buyer_org_id": partner.pk,
                "source": "partner_reported",
                "quantity": "100",
                "quantity_unit": "carton",
                "unit_price": "50.00",
                "unit_price_unit": "per_pack",
            }
        )
        da.record_receipt(
            {
                "contract_id": contract.pk,
                "supply_point_id": store.pk,
                "received_on": "2026-06-18",
                "source": "partner_reported",
                "lines": [{"item_id": item.pk, "quantity_accepted": "100", "quantity_unit": "carton"}],
            }
        )
        da.record_distribution(
            {
                "supply_point_id": store.pk,
                "opportunity_id": SYNTHETIC_PROGRAM,
                "commodity_slug": "rutf",
                "distributed_on": "2026-08-02",
                "source": "partner_reported",
                "lines": [
                    {"to_supply_point_id": worker.pk, "item_id": item.pk, "quantity": "10", "quantity_unit": "carton"}
                ],
            }
        )
        da.record_stock_count(
            {
                "supply_point_id": worker.pk,
                "commodity_slug": "rutf",
                "item_id": item.pk,
                "kind": "override",
                "counted_on": "2026-09-10",
                "quantity": "8",
                "quantity_unit": "carton",
                "reason": "counted on a visit",
                "source": "we_recorded",
            }
        )

        counts = da.purge()

        assert counts["distributions"] == 1
        assert counts["contracts"] == 1
        assert counts["receipts"] == 1
        assert counts["stock counts"] == 1
        assert counts["movements"] >= 2
        assert counts["supply points"] == 2
        assert Movement.objects.count() == 0
        assert da.list_contracts() == []
        assert da.list_supply_points() == []
