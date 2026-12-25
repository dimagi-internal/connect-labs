"""The domain's checks.

Much of what is tested here is what the module REFUSES to do: rank, phrase,
guess who can answer, or report a state that one list call already shows.
Those absences are the contract a client on top of this surface depends on --
if the product started ranking, a client's own ordering would silently fight
it, and if it re-reported states there would be two paths to the same fact.
"""

from datetime import date, timedelta

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.labs.access.scopes import SYSTEM
from connect_labs.supply_chain.checks import CATEGORIES, KIND_CATEGORIES, KINDS
from connect_labs.supply_chain.data_access import SupplyDataAccess
from connect_labs.supply_chain.operations import call_operation

pytestmark = pytest.mark.django_db

PROGRAM = 10501
OPP = 10501
TODAY = date.today()


@built_once
def da():
    return SupplyDataAccess(access_token="unused", program_id=PROGRAM, caller=SYSTEM)


def op(da, name, **payload):
    return call_operation(name, da, payload)


@built_once
def rutf_without_course(da):
    return op(
        da,
        "commodity_upsert",
        data={"slug": "rutf", "name": "RUTF", "base_unit": "sachet", "pack_unit": "carton", "base_per_pack": 150},
    )


def _read(da, **payload):
    return op(da, "checks_list", **payload)


class TestShape:
    def test_the_contract_declares_every_kind_and_its_category(self, da, rutf_without_course):
        result = _read(da)
        assert result["kinds"] == KIND_CATEGORIES
        assert set(result["by_kind"]) == set(KINDS), "a kind can be produced but not declared"
        assert set(result["kinds"].values()) <= set(CATEGORIES)

    def test_every_check_carries_a_category_a_subject_an_audience_and_its_age(self, da, rutf_without_course):
        for item in _read(da)["checks"]:
            assert item["kind"] in KINDS
            assert item["category"] in CATEGORIES
            assert item["subject"]["type"] and item["subject"]["id"]
            assert item["audience"] in ("supplier", "partner", "internal")
            # `"days_open" in item` was the whole assertion here, which held
            # while every quote check reported None -- a test named for age
            # that never read one. The pair has to agree instead.
            assert "days_open" in item
            if item["since"]:
                assert item["days_open"] == (TODAY - date.fromisoformat(item["since"])).days
            else:
                assert item["days_open"] is None

    def test_nothing_is_ranked_or_worded(self, da, rutf_without_course):
        """No priority, no severity, no drafted message. Prioritising and
        phrasing are judgements about what matters today; a client makes
        them, and a hardcoded page fighting the client is worse than
        neither."""
        for item in _read(da)["checks"]:
            assert not {"priority", "severity", "rank", "urgency", "message", "draft"} & set(item)

    def test_no_check_merely_restates_a_state_one_list_call_would_show(self):
        """The boundary that keeps this narrow. "Who has not replied" and
        "what is at customs" are single columns that outreach_list and
        shipment_list already report; a check re-reading them would be a
        second path to the same fact, and would assert a problem where a
        shipment dispatched yesterday is not one."""
        assert "tender_awaiting_response" not in KINDS
        assert "shipment_stalled" not in KINDS
        assert "shipment_in_transit" not in KINDS
        assert "supplier_never_approached" not in KINDS

    def test_the_order_is_deterministic_so_two_reads_can_be_diffed(self, da, rutf_without_course):
        first = [(e["kind"], e["subject"]["id"]) for e in _read(da)["checks"]]
        second = [(e["kind"], e["subject"]["id"]) for e in _read(da)["checks"]]
        assert first == second == sorted(first)


class TestOurGapsAreOurs:
    def test_a_commodity_with_no_ration_table_is_an_internal_exception(self, da, rutf_without_course):
        found = [e for e in _read(da)["checks"] if e["kind"] == "commodity_course_undefined"]
        assert len(found) == 1
        assert found[0]["audience"] == "internal", "a supplier was asked about our ration table"
        assert "cost_per_course" in found[0]["facts"]["blocks"]

    def test_setting_the_ration_table_clears_it(self, da, rutf_without_course):
        op(
            da,
            "commodity_upsert",
            data={
                "slug": "rutf",
                "course_definition": {
                    "base_units_per_day": "2",
                    "days_per_course": 75,
                    "base_units_per_course": 150,
                    "source": "programme protocol",
                },
            },
        )
        assert _read(da)["by_kind"]["commodity_course_undefined"] == 0


class TestSourcing:
    def test_silence_and_an_unapproached_supplier_are_not_checks(self, da, rutf_without_course):
        """Both are one column on one row, which a list call already reports.
        A check re-reading them would be a second path to the same fact --
        and "never approached" was a judgement about intent: a register of
        nine suppliers of whom four were ever meant to be contacted is a
        perfectly good register, and the database holds nothing that tells
        that apart from an oversight."""
        supplier = op(da, "supplier_create", data={"name": "Nutri K", "status": "identified"})
        tender = op(
            da,
            "tender_create",
            data={
                "label": "Tender 2",
                "delivery_point": {"city": "Kano"},
                "lines": [{"commodity_slug": "rutf", "quantity": "2000", "quantity_unit": "carton"}],
            },
        )
        op(da, "tender_open", tender_id=tender["id"])
        op(
            da,
            "outreach_log",
            data={
                "tender_id": tender["id"],
                "supplier_id": supplier["id"],
                "channel": "manual",
                "sent_on": (TODAY - timedelta(days=3)).isoformat(),
            },
        )

        kinds = {c["kind"] for c in _read(da)["checks"]}
        assert kinds == {"commodity_course_undefined"}

        # The underlying facts are still readable -- just not as checks.
        assert op(da, "outreach_list", tender_id=tender["id"])[0]["responded"] is False
        assert op(da, "supplier_list")[0]["status"] == "contacted"  # a request was sent, so the records now say so


class TestFulfilment:
    @pytest.fixture
    def contracted(self, da, rutf_without_course):
        supplier = op(da, "supplier_create", data={"name": "DABS"})
        partner = op(da, "org_upsert", data={"slug": "llo", "name": "Kano partner"})
        contract = op(
            da,
            "contract_create",
            data={
                "commodity_slug": "rutf",
                "supplier_id": supplier["id"],
                "buyer_of_record": "partner_org",
                "buyer_org_id": partner["id"],
                "source": "partner_reported",
                "quantity": "500",
                "quantity_unit": "carton",
                "unit_price": "52.42",
                "unit_price_unit": "per_pack",
                "duty_relief_claimed": True,
                "duties_basis": "excluded",
                "signed_on": (TODAY - timedelta(days=20)).isoformat(),
            },
        )
        return contract

    def test_a_relief_claimed_without_evidence_is_the_partners_to_answer(self, da, contracted):
        found = [e for e in _read(da)["checks"] if e["kind"] == "duty_relief_unevidenced"]
        assert len(found) == 1
        assert found[0]["audience"] == "partner", "we were asked for the partner's certificate"
        assert found[0]["days_open"] == 20

    def test_a_contract_with_no_purchase_order_reference_is_flagged(self, da, contracted):
        found = [e for e in _read(da)["checks"] if e["kind"] == "contract_reference_unknown"]
        assert len(found) == 1
        assert found[0]["audience"] == "partner"

    def test_a_cost_that_cannot_be_computed_says_why(self, da, contracted):
        found = [e for e in _read(da)["checks"] if e["kind"] == "contract_cost_unconfirmed"]
        assert len(found) == 1
        assert any("evidenced" in reason for reason in found[0]["facts"]["reasons"])

    def test_an_award_with_no_contract_is_flagged_against_its_award_date(self, da, rutf_without_course):
        supplier = op(da, "supplier_create", data={"name": "DABS"})
        tender = op(
            da,
            "tender_create",
            data={
                "label": "Tender 1",
                "delivery_point": {"city": "Kano"},
                "lines": [{"commodity_slug": "rutf", "quantity": "500", "quantity_unit": "carton"}],
            },
        )
        quote = op(
            da,
            "quote_record",
            data={
                "tender_id": tender["id"],
                "commodity_slug": "rutf",
                "supplier_id": supplier["id"],
                "as_quoted_amount": "52.42",
                "as_quoted_unit": "per_pack",
                "quantity_basis": "500",
                "quantity_basis_unit": "carton",
            },
        )
        op(da, "award_create", tender_id=tender["id"], quote_id=quote["id"], rationale="only comparable offer")

        found = [e for e in _read(da)["checks"] if e["kind"] == "award_not_contracted"]
        assert len(found) == 1
        assert found[0]["audience"] == "internal"
        assert found[0]["days_open"] == 0


class TestStock:
    def test_a_worker_who_has_never_reported_is_flagged(self, da, rutf_without_course):
        op(
            da,
            "supply_point_upsert",
            data={
                "slug": "flw-a",
                "name": "Worker A",
                "kind": "user_held",
                "opportunity_id": OPP,
                "connect_username": "flw-a",
                "source": "we_recorded",
            },
        )
        found = [e for e in _read(da, opportunity_id=OPP)["checks"] if e["kind"] == "stock_never_reported"]
        assert len(found) == 1
        assert found[0]["facts"]["connect_username"] == "flw-a"
        assert found[0]["facts"]["holds_stock"] is False

    def test_filtering_by_kind_returns_only_that_kind(self, da, rutf_without_course):
        op(
            da,
            "supply_point_upsert",
            data={
                "slug": "flw-a",
                "name": "Worker A",
                "kind": "user_held",
                "opportunity_id": OPP,
                "connect_username": "flw-a",
                "source": "we_recorded",
            },
        )
        result = _read(da, kinds=["stock_never_reported"])
        assert {e["kind"] for e in result["checks"]} == {"stock_never_reported"}
        assert result["count"] == 1

    def test_a_ledger_and_a_count_that_disagree_is_a_conflict(self, da, rutf_without_course):
        """The disagreement the whole stock design exists to surface. Neither
        side is automatically right, so the gap is reported rather than one
        silently winning."""
        item = op(
            da,
            "item_upsert",
            data={
                "sku": "harmattan",
                "name": "Harmattan RUTF",
                "commodity_slug": "rutf",
                "base_unit": "sachet",
                "pack_unit": "carton",
                "base_per_pack": 144,
            },
        )
        store = op(
            da,
            "supply_point_upsert",
            data={"slug": "central", "name": "Central", "kind": "central_store", "source": "we_recorded"},
        )
        worker = op(
            da,
            "supply_point_upsert",
            data={
                "slug": "flw-a",
                "name": "Worker A",
                "kind": "user_held",
                "opportunity_id": OPP,
                "connect_username": "flw-a",
                "source": "we_recorded",
            },
        )
        op(
            da,
            "movement_record",
            data={
                "kind": "receipt",
                "occurred_on": TODAY.isoformat(),
                "commodity_slug": "rutf",
                "item_id": item["id"],
                "to_supply_point_id": store["id"],
                "quantity": "50",
                "quantity_unit": "carton",
                "source": "we_recorded",
            },
        )
        op(
            da,
            "distribution_record",
            data={
                "supply_point_id": store["id"],
                "opportunity_id": OPP,
                "commodity_slug": "rutf",
                "distributed_on": TODAY.isoformat(),
                "source": "we_recorded",
                "lines": [
                    {
                        "to_supply_point_id": worker["id"],
                        "item_id": item["id"],
                        "quantity": "12",
                        "quantity_unit": "carton",
                    }
                ],
            },
        )
        op(
            da,
            "stock_count_record",
            data={
                "supply_point_id": worker["id"],
                "commodity_slug": "rutf",
                "item_id": item["id"],
                "kind": "self_reported",
                "counted_on": TODAY.isoformat(),
                "quantity": "8",
                "quantity_unit": "carton",
                "source": "commcare_form",
            },
        )

        found = [c for c in _read(da, opportunity_id=OPP)["checks"] if c["kind"] == "stock_variance"]
        assert len(found) == 1
        assert found[0]["category"] == "conflict"
        assert found[0]["facts"]["ledger"] == "12"
        assert found[0]["facts"]["reported"] == "8"
        assert found[0]["facts"]["variance"] == "-4"
        assert found[0]["facts"]["reconcilable"] is True

    def test_stock_arriving_after_the_count_is_not_a_variance_and_matches_the_workers_page(self, da):
        """The worker counted what they held. Stock that reached them afterwards is
        not a discrepancy in that count, and the checks feed must say what the
        Workers page (belief) says."""
        from datetime import timedelta
        from decimal import Decimal

        from connect_labs.supply_chain.models import Commodity, Item, Movement, StockCount, SupplyPoint
        from connect_labs.supply_chain.stock.services import belief
        from connect_labs.supply_chain.values import Quantity

        commodity = Commodity.objects.create(
            scope_key=f"prog:{PROGRAM}", slug="rutf-v", name="RUTF", base_unit="sachet", pack_unit="carton"
        )
        item = Item.objects.create(
            scope_key=f"prog:{PROGRAM}",
            sku="rutf-v",
            name="RUTF",
            commodity=commodity,
            base_unit="sachet",
            pack_unit="carton",
            base_per_pack=150,
        )
        store = SupplyPoint.objects.create(
            program_id=PROGRAM, slug="store-v", name="Store V", kind="central_store", source="we_recorded"
        )
        worker = SupplyPoint.objects.create(
            program_id=PROGRAM,
            slug="flw-v",
            name="Worker V",
            kind="user_held",
            parent=store,
            opportunity_id=OPP,
            connect_username="flw-v",
            source="we_recorded",
        )

        def move(sachets, days_ago, **sides):
            Movement.objects.create(
                program_id=PROGRAM,
                opportunity_id=OPP,
                kind="distribution" if sides.get("from_supply_point") else "receipt",
                occurred_on=TODAY - timedelta(days=days_ago),
                item=item,
                commodity=commodity,
                quantity=Decimal(sachets),
                quantity_unit="sachet",
                source="we_recorded",
                **sides,
            )

        move(1000, 20, to_supply_point=store)
        move(300, 10, from_supply_point=store, to_supply_point=worker)
        StockCount.objects.create(
            program_id=PROGRAM,
            supply_point=worker,
            item=item,
            commodity=commodity,
            kind="self_reported",
            counted_on=TODAY - timedelta(days=5),
            quantity=Decimal("300"),
            quantity_unit="sachet",
            source="commcare_form",
        )
        move(150, 2, from_supply_point=store, to_supply_point=worker)  # after the count

        found = [
            c
            for c in _read(da, opportunity_id=OPP)["checks"]
            if c["kind"] == "stock_variance" and c["subject"]["id"] == worker.pk
        ]
        mine = belief.point_belief(PROGRAM, worker, item)
        assert mine.variance.amount == 0
        assert found == [], "150 sachets that arrived after the count were read as a discrepancy in it"

        StockCount.objects.filter(supply_point=worker).update(quantity=Decimal("280"))
        (check,) = (
            c
            for c in _read(da, opportunity_id=OPP)["checks"]
            if c["kind"] == "stock_variance" and c["subject"]["id"] == worker.pk
        )
        mine = belief.point_belief(PROGRAM, worker, item)
        assert (check["facts"]["ledger"], check["facts"]["variance"], check["facts"]["unit"]) == (
            "300",
            "-20",
            "sachet",
        )
        assert (mine.ledger_on_count_day, mine.variance) == (
            Quantity(Decimal("300"), "sachet"),
            Quantity(Decimal("-20"), "sachet"),
        )
        assert check["facts"]["ledger_on"] == (TODAY - timedelta(days=5)).isoformat()

    def test_a_variance_that_cannot_be_reconciled_says_so_rather_than_computing_one(self, da, rutf_without_course):
        """The store counts cartons, the worker counted sachets, and the
        supplier never stated how many sachets are in a carton."""
        item = op(
            da,
            "item_upsert",
            data={
                "sku": "dabs",
                "name": "DABS RUTF",
                "commodity_slug": "rutf",
                "base_unit": "sachet",
                "pack_unit": "carton",
            },
        )
        store = op(
            da,
            "supply_point_upsert",
            data={"slug": "central", "name": "Central", "kind": "central_store", "source": "we_recorded"},
        )
        worker = op(
            da,
            "supply_point_upsert",
            data={
                "slug": "flw-a",
                "name": "Worker A",
                "kind": "user_held",
                "opportunity_id": OPP,
                "connect_username": "flw-a",
                "source": "we_recorded",
            },
        )
        op(
            da,
            "movement_record",
            data={
                "kind": "receipt",
                "occurred_on": TODAY.isoformat(),
                "commodity_slug": "rutf",
                "item_id": item["id"],
                "to_supply_point_id": store["id"],
                "quantity": "50",
                "quantity_unit": "carton",
                "source": "we_recorded",
            },
        )
        op(
            da,
            "distribution_record",
            data={
                "supply_point_id": store["id"],
                "opportunity_id": OPP,
                "commodity_slug": "rutf",
                "distributed_on": TODAY.isoformat(),
                "source": "we_recorded",
                "lines": [
                    {
                        "to_supply_point_id": worker["id"],
                        "item_id": item["id"],
                        "quantity": "12",
                        "quantity_unit": "carton",
                    }
                ],
            },
        )
        op(
            da,
            "stock_count_record",
            data={
                "supply_point_id": worker["id"],
                "commodity_slug": "rutf",
                "item_id": item["id"],
                "kind": "self_reported",
                "counted_on": TODAY.isoformat(),
                "quantity": "1700",
                "quantity_unit": "sachet",
                "source": "commcare_form",
            },
        )

        found = [c for c in _read(da, opportunity_id=OPP)["checks"] if c["kind"] == "stock_variance"]
        assert len(found) == 1
        assert found[0]["facts"]["reconcilable"] is False
        assert "variance" not in found[0]["facts"], "a variance was computed without the pack spec"
        assert any("carton" in r for r in found[0]["facts"]["reasons"])

    def test_filtering_by_category_narrows_to_that_kind_of_finding(self, da, rutf_without_course):
        op(
            da,
            "supply_point_upsert",
            data={
                "slug": "flw-a",
                "name": "Worker A",
                "kind": "user_held",
                "opportunity_id": OPP,
                "connect_username": "flw-a",
                "source": "we_recorded",
            },
        )
        result = _read(da, opportunity_id=OPP, categories=["missing"])
        assert result["count"] > 0
        assert {c["category"] for c in result["checks"]} == {"missing"}

    def test_dispensing_stock_never_issued_is_a_conflict_not_a_stockout(self, da, rutf_without_course):
        """More has left the point than ever arrived, which is not a level to
        replenish -- it is a movement nobody recorded."""
        item = op(
            da,
            "item_upsert",
            data={
                "sku": "harmattan",
                "name": "Harmattan RUTF",
                "commodity_slug": "rutf",
                "base_unit": "sachet",
                "pack_unit": "carton",
                "base_per_pack": 144,
            },
        )
        worker = op(
            da,
            "supply_point_upsert",
            data={
                "slug": "flw-kumbotso",
                "name": "Worker, Kumbotso",
                "kind": "user_held",
                "opportunity_id": OPP,
                "connect_username": "flw-kumbotso",
                "source": "we_recorded",
            },
        )
        op(
            da,
            "movement_record",
            data={
                "kind": "consumption",
                "occurred_on": TODAY.isoformat(),
                "commodity_slug": "rutf",
                "item_id": item["id"],
                "from_supply_point_id": worker["id"],
                "quantity": "460",
                "quantity_unit": "sachet",
                "source": "connect_visit",
            },
        )

        checks = _read(da, opportunity_id=OPP)["checks"]
        kinds = [c["kind"] for c in checks]
        assert "stock_negative" in kinds
        assert "stock_stockout" not in kinds, "a negative balance was reported as a stockout"
        negative = next(c for c in checks if c["kind"] == "stock_negative")
        assert negative["category"] == "conflict"
        assert negative["facts"]["balance"].startswith("-")


class TestAge:
    def test_a_quote_that_cannot_be_compared_is_flagged_against_the_date_it_arrived(self, da, rutf_without_course):
        """How long a supplier question has gone unanswered is a fact, and the
        one a follow-up decision turns on: a quote blocked for two days and one
        blocked for six months are not the same worklist.

        Award, contract, shipment and stock checks all carried their age. This
        one -- three of the four findings on the real imported tracker -- never
        passed `since`, so it reported None while `Quote.received_on` sat right
        there. The importer goes to the trouble of parsing quote dates and
        flagging the ambiguous ones precisely because they drive this figure.
        """
        arrived = TODAY - timedelta(days=45)
        supplier = op(da, "supplier_create", data={"name": "DABS"})
        tender = op(
            da,
            "tender_create",
            data={
                "label": "Tender 1",
                "delivery_point": {"city": "Kano"},
                "lines": [{"commodity_slug": "rutf", "quantity": "500", "quantity_unit": "carton"}],
            },
        )
        op(da, "tender_open", tender_id=tender["id"])
        op(
            da,
            "quote_record",
            data={
                "tender_id": tender["id"],
                "commodity_slug": "rutf",
                "supplier_id": supplier["id"],
                "as_quoted_amount": "52.42",
                "as_quoted_unit": "per_pack",
                "quantity_basis": "500",
                "quantity_basis_unit": "carton",
                "pack_spec_source": "not_stated",
                "received_on": arrived.isoformat(),
            },
        )

        found = [e for e in _read(da)["checks"] if e["kind"] == "quote_not_comparable"]
        assert len(found) == 1
        assert found[0]["since"] == arrived.isoformat()
        assert found[0]["days_open"] == 45

    def test_a_quote_with_no_recorded_date_has_no_age_rather_than_a_guessed_one(self, da, rutf_without_course):
        """`received_on` is nullable and the tracker leaves it blank where the
        sheet gave no date. An age of 0 would read as "arrived today"."""
        supplier = op(da, "supplier_create", data={"name": "DABS"})
        tender = op(
            da,
            "tender_create",
            data={
                "label": "Tender 1",
                "delivery_point": {"city": "Kano"},
                "lines": [{"commodity_slug": "rutf", "quantity": "500", "quantity_unit": "carton"}],
            },
        )
        op(da, "tender_open", tender_id=tender["id"])
        op(
            da,
            "quote_record",
            data={
                "tender_id": tender["id"],
                "commodity_slug": "rutf",
                "supplier_id": supplier["id"],
                "as_quoted_amount": "52.42",
                "as_quoted_unit": "per_pack",
                "quantity_basis": "500",
                "quantity_basis_unit": "carton",
                "pack_spec_source": "not_stated",
            },
        )

        found = [e for e in _read(da)["checks"] if e["kind"] == "quote_not_comparable"]
        assert len(found) == 1
        assert found[0]["since"] is None
        assert found[0]["days_open"] is None


class TestCourseAppliesToTheCommodity:
    """A ration table is only a gap where a course is a thing.

    The catalogue flagged "No ration table set" against an infant scale --
    equipment, which is not dispensed to a patient over days and will never
    have sachets per course. A check that can never be closed is the same
    defect as a backlog that can never reach zero: it is permanent noise, and
    it teaches people to stop reading the list.

    Which categories have a course is a FACT about the category, not a
    judgement about the commodity, so it is derived from `category` rather
    than stored per commodity or guessed from the name.
    """

    def _commodity(self, da, slug, category):
        return op(
            da,
            "commodity_upsert",
            data={
                "slug": slug,
                "name": slug.replace("-", " ").title(),
                "category": category,
                "base_unit": "unit",
                "pack_unit": "box",
                "base_per_pack": 1,
            },
        )

    def test_equipment_with_no_ration_table_is_not_a_gap(self, da):
        self._commodity(da, "infant-scale", "equipment")
        found = [c for c in _read(da)["checks"] if c["kind"] == "commodity_course_undefined"]
        assert found == []

    def test_a_therapeutic_food_with_no_ration_table_still_is(self, da):
        """The case the check exists for: cost per course and cost per child
        are unconfirmed until the programme states its protocol."""
        self._commodity(da, "rutf", "therapeutic_food")
        found = [c for c in _read(da)["checks"] if c["kind"] == "commodity_course_undefined"]
        assert len(found) == 1
        assert found[0]["audience"] == "internal"

    def test_a_commodity_with_no_category_is_still_flagged(self, da):
        """Fails toward asking. An unset category is not evidence that a
        course does not apply, and staying silent would hide a real gap on
        every commodity created before anyone filled the field in.

        Built through the ORM because the operation's schema will not accept
        a blank category -- so this state is only reachable for rows written
        before the field existed, which is exactly the population at risk.
        """
        from connect_labs.supply_chain.models import Commodity

        Commodity.objects.create(
            scope_key=da.scope_key,
            slug="unknown-thing",
            name="Unknown Thing",
            category="",
            base_unit="unit",
            pack_unit="box",
            base_per_pack=1,
        )
        found = [c for c in _read(da)["checks"] if c["kind"] == "commodity_course_undefined"]
        assert len(found) == 1


class TestCover:
    """Months of stock and the consumption rate behind it, as the checks see them."""

    def _store_with_dispensing(self, da, dispensed):
        """A store left holding 20 cartons of 144 sachets after (days_ago, sachets) dispensed."""
        item = op(
            da,
            "item_upsert",
            data={
                "sku": "harmattan",
                "name": "Harmattan RUTF",
                "commodity_slug": "rutf",
                "base_unit": "sachet",
                "pack_unit": "carton",
                "base_per_pack": 144,
            },
        )
        store = op(
            da,
            "supply_point_upsert",
            data={
                "slug": "store",
                "name": "District store",
                "kind": "regional_store",
                "min_months_of_stock": "3",
                "max_months_of_stock": "6",
                "source": "we_recorded",
            },
        )
        total = sum(sachets for _, sachets in dispensed)
        op(
            da,
            "movement_record",
            data={
                "kind": "receipt",
                "occurred_on": (TODAY - timedelta(days=400)).isoformat(),
                "commodity_slug": "rutf",
                "item_id": item["id"],
                "to_supply_point_id": store["id"],
                "quantity": str(total + 20 * 144),
                "quantity_unit": "sachet",
                "source": "we_recorded",
            },
        )
        for days_ago, sachets in dispensed:
            op(
                da,
                "movement_record",
                data={
                    "kind": "consumption",
                    "occurred_on": (TODAY - timedelta(days=days_ago)).isoformat(),
                    "commodity_slug": "rutf",
                    "item_id": item["id"],
                    "from_supply_point_id": store["id"],
                    "quantity": str(sachets),
                    "quantity_unit": "sachet",
                    "source": "connect_visit",
                },
            )
        return store, item

    def test_below_minimum_states_months_of_stock_at_the_precision_the_stock_page_shows(self, da, rutf_without_course):
        """0.2967031336795968793423739877 months is false precision on counted
        cartons, and it is what the checks page and every alert email printed."""
        self._store_with_dispensing(da, [(days, 700) for days in range(3, 90, 7)])
        check = next(c for c in _read(da)["checks"] if c["kind"] == "stock_below_minimum")
        months = check["facts"]["months_of_stock"]
        assert len(months.split(".")[-1]) <= 2, months

    def test_the_consumption_rate_is_averaged_over_its_window_not_over_all_history(self, da, rutf_without_course):
        """Dispensing from a year ago is not this month's rate.

        With no as-of date the window had no end, so it had no start either:
        every consumption movement ever recorded was summed and then divided by
        the window's ninety days. A store with a long history read far busier
        than it is -- and fell below its minimum on stock that would last.
        """
        store, item = self._store_with_dispensing(
            da,
            [(300, 30_000)] + [(days, 100) for days in range(1, 90, 7)],
        )
        plan = op(da, "resupply_plan", supply_point_id=store["id"], item_id=item["id"])
        amc = plan["amc"]
        # 13 weekly dispensings of 100 sachets in the last 90 days: 1300 / 90 * 30.
        assert amc["unit"] == "sachet"
        assert abs(float(amc["amount"]) - 1300 / 90 * 30) < 1, amc
