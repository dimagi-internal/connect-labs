"""The rewind engine: a program's records as they stood at a past instant.

THIS REPOSITORY IS PUBLIC. Every id, name and figure below is invented.

History is built the realistic way -- through `call_operation`, dated with
`seed_overrides` on a synthetic program -- and each test rewinds inside a
`transaction.atomic()` block it then rolls back, asserting both the rewound
state inside the block and the untouched live state after it. See
docs/superpowers/specs/2026-09-26-supply-sophie-history-design.md §3.5.
"""

import datetime
from decimal import Decimal

import pytest
from canopy_sdk.testing.built_once import built_once
from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from connect_labs.labs.access.scopes import SYSTEM
from connect_labs.supply_chain.data_access import SupplyDataAccess
from connect_labs.supply_chain.history.capture import _snapshot
from connect_labs.supply_chain.history.context import capture_suspended, seed_overrides
from connect_labs.supply_chain.history.models import Revision
from connect_labs.supply_chain.history.rewind import _coerce, rewind
from connect_labs.supply_chain.models import (
    Award,
    Commodity,
    Distribution,
    DistributionLine,
    Movement,
    Quote,
    SupplyPoint,
    Tender,
    WorkerVisit,
)
from connect_labs.supply_chain.operations import call_operation

PROGRAM = 20995
OTHER_PROGRAM = 10995


def _at(month, day=1):
    return datetime.datetime(2026, month, day, 9, 0, tzinfo=datetime.UTC)


T0, T1, T2 = _at(1), _at(2), _at(3)
BETWEEN_T0_T1 = _at(1, 15)
BETWEEN_T1_T2 = _at(2, 15)


@built_once
def registered_synthetic():
    """Register `PROGRAM` as labs-only so `seed_overrides` accepts it (see test_history_capture.py)."""
    from connect_labs.labs.synthetic.models import SyntheticOpportunity

    return SyntheticOpportunity.objects.create(
        opportunity_id=PROGRAM,
        program_id=PROGRAM,
        labs_only=True,
        enabled=True,
        label="history rewind tests",
        allowed_domains=["dimagi.com"],
    )


@built_once
def da(registered_synthetic):
    return SupplyDataAccess(program_id=PROGRAM, caller=SYSTEM)


def op(da, name, when, **payload):
    with seed_overrides(PROGRAM, channel="command", recorded_at=when):
        return call_operation(name, da, payload)


def at(when):
    """Date a direct ORM write, for shapes no operation produces (a delete)."""
    return seed_overrides(PROGRAM, channel="command", recorded_at=when)


def _quote(da, tender_id, supplier_id, when, amount="50.00"):
    return op(
        da,
        "quote_record",
        when,
        data={
            "tender_id": tender_id,
            "commodity_slug": "rutf",
            "supplier_id": supplier_id,
            "as_quoted_amount": amount,
            "as_quoted_unit": "per_pack",
            "quantity_basis": "600",
            "quantity_basis_unit": "carton",
            "validity_until": "2026-06-30",
            "received_on": "2026-01-01",
            "stated_spec": {"energy_kcal_per_100g": 545, "notes": ["peanut based"]},
        },
    )


@built_once
def world(da):
    """At T0: a commodity, a supplier, a tender and one quote on it."""
    op(
        da,
        "commodity_upsert",
        T0,
        data={"slug": "rutf", "name": "RUTF", "base_unit": "sachet", "pack_unit": "carton"},
    )
    supplier = op(da, "supplier_create", T0, data={"name": "Northwind Foods"})
    tender = op(
        da,
        "tender_create",
        T0,
        data={
            "label": "Tender R1",
            "delivery_point": {"city": "Kano"},
            "response_deadline": "2026-03-31",
            "lines": [{"commodity_slug": "rutf", "quantity": "600", "quantity_unit": "carton"}],
        },
    )
    quote = _quote(da, tender["id"], supplier["id"], T0)
    return {"supplier": supplier, "tender": tender, "quote": quote}


def rewound(as_of, check, program_id=PROGRAM):
    """Rewind inside a rolled-back block, run `check` there, and return rewind's count."""
    with transaction.atomic():
        undone = rewind(program_id, as_of)
        check()
        transaction.set_rollback(True)
    return undone


@built_once
def supplier_org():
    from connect_labs.labs.models import LabsOrg
    from connect_labs.supply_chain.models import SupplierProfile

    org = LabsOrg.objects.create(slug="northwind", name="Northwind Foods")
    SupplierProfile.objects.create(org=org)
    return org


def _invited(tender_id):
    return list(Tender.objects.get(pk=tender_id).invited_orgs.values_list("pk", flat=True))


@pytest.mark.django_db
class TestRewindInvitations:
    """Many-to-many link rows rewind like any other row (capture.py records them)."""

    def test_an_invitation_made_after_the_instant_is_absent(self, da, world, supplier_org):
        tender_id = world["tender"]["id"]
        op(da, "tender_invite_org", T1, tender_id=tender_id, org_id=supplier_org.pk)

        rewound(BETWEEN_T0_T1, lambda: _assert_equal(_invited(tender_id), []))
        assert _invited(tender_id) == [supplier_org.pk]

    def test_an_invitation_withdrawn_after_the_instant_is_present(self, da, world, supplier_org):
        tender_id = world["tender"]["id"]
        op(da, "tender_invite_org", T0, tender_id=tender_id, org_id=supplier_org.pk)
        op(da, "tender_uninvite_org", T1, tender_id=tender_id, org_id=supplier_org.pk)

        rewound(BETWEEN_T0_T1, lambda: _assert_equal(_invited(tender_id), [supplier_org.pk]))
        assert _invited(tender_id) == []

    def test_a_deleted_tender_comes_back_with_its_invitations(self, da, world, supplier_org):
        tender_id = world["tender"]["id"]
        op(da, "tender_invite_org", T0, tender_id=tender_id, org_id=supplier_org.pk)
        with at(T1):
            Tender.objects.get(pk=tender_id).delete()

        rewound(BETWEEN_T0_T1, lambda: _assert_equal(_invited(tender_id), [supplier_org.pk]))
        assert not Tender.objects.filter(pk=tender_id).exists()


@pytest.mark.django_db
class TestRewind:
    def test_a_field_updated_after_the_instant_shows_its_old_value(self, da, world):
        tender_id = world["tender"]["id"]
        op(da, "tender_update", T1, tender_id=tender_id, data={"label": "Tender R2"})
        op(da, "tender_update", T2, tender_id=tender_id, data={"label": "Tender R3"})

        def label_is(expected):
            return lambda: _assert_equal(Tender.objects.get(pk=tender_id).label, expected)

        assert rewound(BETWEEN_T0_T1, label_is("Tender R1")) == 2
        assert rewound(BETWEEN_T1_T2, label_is("Tender R2")) == 1
        assert Tender.objects.get(pk=tender_id).label == "Tender R3"

    def test_a_row_created_after_the_instant_is_gone_with_its_children(self, da, world):
        later = op(da, "tender_create", T1, data={"label": "Tender late", "delivery_point": {"city": "Kano"}})
        late_quote = _quote(da, later["id"], world["supplier"]["id"], T1, amount="61.00")
        # An award PROTECTs its quote, so undoing oldest-first would refuse.
        award = op(da, "award_create", T2, tender_id=later["id"], quote_id=late_quote["id"], rationale="cheapest")

        def gone():
            assert not Tender.objects.filter(pk=later["id"]).exists()
            assert not Quote.objects.filter(pk=late_quote["id"]).exists()
            assert not Award.objects.filter(pk=award["id"]).exists()
            assert Tender.objects.filter(pk=world["tender"]["id"]).exists()

        rewound(BETWEEN_T0_T1, gone)
        assert Tender.objects.filter(pk=later["id"]).exists()
        assert Quote.objects.filter(pk=late_quote["id"]).exists()
        assert Award.objects.filter(pk=award["id"]).exists()

    def test_many_rows_created_later_are_undone_in_a_few_queries(self, da, world, django_assert_max_num_queries):
        # One delete per row held a big simulated programme's locks for minutes.
        made = [
            op(da, "tender_create", T1, data={"label": "Late", "delivery_point": {"city": "Kano"}})["id"]
            for _ in range(30)
        ]
        # Create and update, over and over, is how a stock issue is recorded.
        for n, tender_id in enumerate(made):
            op(da, "tender_update", T1, tender_id=tender_id, data={"label": f"Later {n}"})
            made.append(op(da, "tender_create", T1, data={"label": "Late", "delivery_point": {"city": "Kano"}})["id"])
            if len(made) == 60:
                break

        with django_assert_max_num_queries(60):
            rewound(BETWEEN_T0_T1, lambda: _assert_equal(Tender.objects.filter(pk__in=made).count(), 0))
        assert Tender.objects.filter(pk__in=made).count() == 60

    def test_stock_named_by_other_later_rows_is_undone_in_a_few_queries(
        self, da, world, django_assert_max_num_queries
    ):
        """What a campaign leaves: a handout naming its movement, then visits using
        the stock, then a visit's use put back. The movements are the
        newest rows, but the handout line made before them still names one."""

        rutf = Commodity.objects.get(slug="rutf")
        day = datetime.date(2026, 2, 1)
        moved = {"program_id": PROGRAM, "commodity": rutf, "quantity": Decimal("1"), "quantity_unit": "sachet"}
        with at(T0):
            store, worker = (
                SupplyPoint.objects.create(program_id=PROGRAM, slug=slug, name=slug, kind=kind, source="we_recorded")
                for slug, kind in (("store", "regional_store"), ("worker", "user_held"))
            )
        with at(T1):
            issued = Movement.objects.create(
                kind="distribution", occurred_on=day, from_supply_point=store, to_supply_point=worker, **moved
            )
            run = Distribution.objects.create(
                program_id=PROGRAM, opportunity_id=PROGRAM, supply_point=store, distributed_on=day, commodity=rutf
            )
            DistributionLine.objects.create(
                distribution=run, to_supply_point=worker, quantity=1, quantity_unit="sachet", movement=issued
            )
            used = [
                Movement.objects.create(
                    kind="consumption", occurred_on=day, from_supply_point=worker, visit_id=str(n), **moved
                )
                for n in range(40)
            ]
            Movement.objects.create(
                kind="consumption", occurred_on=day, to_supply_point=worker, visit_id="0", reverses=used[0], **moved
            )

        def gone():
            assert not Movement.objects.filter(program_id=PROGRAM).exists()
            assert not DistributionLine.objects.filter(distribution=run).exists()
            assert SupplyPoint.objects.filter(pk__in=[store.pk, worker.pk]).count() == 2

        with django_assert_max_num_queries(60):
            rewound(BETWEEN_T0_T1, gone)
        assert Movement.objects.filter(program_id=PROGRAM).count() == 42

    @pytest.fixture
    def visits(self, da, world):
        """Forty visits read at T0, each with the movement it posted."""
        rutf = Commodity.objects.get(slug="rutf")
        with at(T0):
            worker = SupplyPoint.objects.create(
                program_id=PROGRAM, slug="worker", name="worker", kind="user_held", source="we_recorded"
            )
            visits = [
                WorkerVisit.objects.create(
                    program_id=PROGRAM,
                    opportunity_id=PROGRAM,
                    visit_id=str(n),
                    supply_point=worker,
                    visit_date=T0.date(),
                    answers={"given": n},
                )
                for n in range(40)
            ]

        def post(quantity):
            return [
                Movement.objects.create(
                    program_id=PROGRAM,
                    kind="consumption",
                    occurred_on=T0.date(),
                    from_supply_point=worker,
                    visit_id=visit.visit_id,
                    commodity=rutf,
                    quantity=quantity,
                    quantity_unit="sachet",
                )
                for visit in visits
            ]

        with at(T0):
            post(1)
        return visits, post

    def _reread(self, visits, post, when, quantity):
        # What correcting a dispensing rule does: every visit's use goes, and is posted again.
        with at(when):
            Movement.objects.filter(program_id=PROGRAM).delete()
            for visit, _ in zip(visits, post(quantity)):
                visit.answers = {**visit.answers, "given": f"{visit.visit_id}/{quantity}"}
                visit.save()

    def test_visits_read_again_are_undone_in_a_few_queries(self, visits, django_assert_max_num_queries):
        visits, post = visits
        # Capture leaves the timestamps out; they come back from each row's own history.
        first = {(pk, 1, T0, T0) for pk in Movement.objects.values_list("pk", flat=True)}
        self._reread(visits, post, T1, 2)
        self._reread(visits, post, T2, 3)

        def as_first_read():
            assert set(Movement.objects.values_list("pk", "quantity", "created_at", "updated_at")) == first
            assert list(WorkerVisit.objects.order_by("pk").values_list("answers", flat=True)) == [
                {"given": n} for n in range(40)
            ]

        with django_assert_max_num_queries(30):
            assert rewound(BETWEEN_T0_T1, as_first_read) == 240
        assert set(Movement.objects.values_list("quantity", flat=True)) == {3}

    def test_a_row_put_back_takes_the_changes_undone_before_its_delete(self, da, world):
        quote_id = world["quote"]["id"]
        for when, notes in ((T1, "chased"), (T1, "chased again")):
            with at(when):
                quote = Quote.objects.get(pk=quote_id)
                quote.notes = notes
                quote.save()
        with at(T2):
            Quote.objects.get(pk=quote_id).delete()

        rewound(BETWEEN_T1_T2, lambda: _assert_equal(Quote.objects.get(pk=quote_id).notes, "chased again"))
        rewound(BETWEEN_T0_T1, lambda: _assert_equal(Quote.objects.get(pk=quote_id).notes, ""))

    def test_a_store_a_put_back_row_names_is_kept(self, da, world):
        # The handout is dated before the store it names was written down; both
        # were deleted since. As of that day the handout stood, so its store did.
        rutf = Commodity.objects.get(slug="rutf")
        with at(T2):
            store = SupplyPoint.objects.create(
                program_id=PROGRAM, slug="store", name="store", kind="regional_store", source="we_recorded"
            )
        with at(T1):
            handout = Movement.objects.create(
                program_id=PROGRAM,
                kind="distribution",
                occurred_on=T1.date(),
                to_supply_point=store,
                commodity=rutf,
                quantity=1,
                quantity_unit="sachet",
            )
        store_id, handout_id = store.pk, handout.pk
        with at(_at(4)):
            handout.delete()
            store.delete()

        def both_there():
            assert Movement.objects.get(pk=handout_id).to_supply_point == SupplyPoint.objects.get(pk=store_id)

        def neither_there():
            assert not Movement.objects.filter(pk=handout_id).exists()
            assert not SupplyPoint.objects.filter(pk=store_id).exists()

        rewound(BETWEEN_T1_T2, both_there)
        rewound(BETWEEN_T0_T1, neither_there)

    def test_a_row_changed_after_it_was_created_is_still_gone(self, da, world):
        later = op(da, "tender_create", T1, data={"label": "Tender late", "delivery_point": {"city": "Kano"}})
        op(da, "tender_update", T2, tender_id=later["id"], data={"label": "Tender later still"})
        undone = rewound(BETWEEN_T0_T1, lambda: _assert_equal(Tender.objects.filter(pk=later["id"]).count(), 0))
        assert undone >= 2
        assert Tender.objects.get(pk=later["id"]).label == "Tender later still"

    def test_a_row_deleted_after_the_instant_is_back_with_its_types(self, da, world):
        quote_id = world["quote"]["id"]
        before = Quote.objects.get(pk=quote_id)
        with at(T1):
            Quote.objects.get(pk=quote_id).delete()

        def back():
            quote = Quote.objects.get(pk=quote_id)
            assert quote.as_quoted_amount == Decimal("50.00") and isinstance(quote.as_quoted_amount, Decimal)
            assert quote.quantity_basis == Decimal("600") and isinstance(quote.quantity_basis, Decimal)
            assert quote.validity_until == datetime.date(2026, 6, 30)
            assert quote.received_on == datetime.date(2026, 1, 1)
            assert quote.stated_spec == {"energy_kcal_per_100g": 545, "notes": ["peanut based"]}
            assert (quote.tender_id, quote.supplier_id, quote.commodity_id) == (
                before.tender_id,
                before.supplier_id,
                before.commodity_id,
            )
            assert quote.superseded_by_id is None and quote.version == 1
            # Capture leaves the timestamps out; they come back from the row's own history.
            assert quote.created_at == T0 and quote.updated_at == T0

        rewound(BETWEEN_T0_T1, back)
        assert not Quote.objects.filter(pk=quote_id).exists()

    def test_a_superseded_quote_is_live_again(self, da, world):
        a_id = world["quote"]["id"]
        b = op(da, "quote_correct", T1, quote_id=a_id, data={"as_quoted_amount": "48.00"}, reason="typo")
        assert Quote.objects.get(pk=a_id).superseded_by_id == b["id"]

        def live_again():
            assert Quote.objects.get(pk=a_id).superseded_by_id is None
            assert not Quote.objects.filter(pk=b["id"]).exists()

        rewound(BETWEEN_T0_T1, live_again)
        assert Quote.objects.get(pk=a_id).superseded_by_id == b["id"]

    def test_a_cascaded_tender_delete_brings_back_the_tender_and_its_quotes(self, da, world):
        tender_id, quote_id = world["tender"]["id"], world["quote"]["id"]
        with at(T1):
            Tender.objects.get(pk=tender_id).delete()

        def back():
            tender = Tender.objects.get(pk=tender_id)
            assert tender.label == "Tender R1"
            assert tender.response_deadline == datetime.date(2026, 3, 31)
            assert tender.lines == [{"commodity_slug": "rutf", "quantity": "600", "quantity_unit": "carton"}]
            assert list(tender.quotes.values_list("pk", flat=True)) == [quote_id]

        rewound(BETWEEN_T0_T1, back)
        assert not Tender.objects.filter(pk=tender_id).exists()

    def test_rewinding_writes_no_revisions(self, da, world):
        op(da, "tender_update", T1, tender_id=world["tender"]["id"], data={"label": "Tender R2"})
        with at(T2):
            Tender.objects.get(pk=world["tender"]["id"]).delete()
        before = Revision.objects.count()

        rewound(BETWEEN_T0_T1, lambda: _assert_equal(Revision.objects.count(), before))

    def test_another_programs_rows_are_untouched(self, da, world):
        other = SupplyDataAccess(program_id=OTHER_PROGRAM, caller=SYSTEM)
        theirs = call_operation(
            "tender_create", other, {"data": {"label": "Theirs", "delivery_point": {"city": "Jos"}}}
        )
        call_operation("tender_update", other, {"tender_id": theirs["id"], "data": {"label": "Theirs v2"}})
        op(da, "tender_update", T1, tender_id=world["tender"]["id"], data={"label": "Tender R2"})

        def only_ours():
            assert Tender.objects.get(pk=theirs["id"]).label == "Theirs v2"
            assert Tender.objects.get(pk=world["tender"]["id"]).label == "Tender R1"

        assert rewound(BETWEEN_T0_T1, only_ours) == 1

    def test_a_revision_whose_model_or_row_is_gone_is_harmless(self, da, world):
        removed = ContentType.objects.create(app_label="supply_chain", model="retiredthing")
        Revision.objects.create(
            program_id=PROGRAM,
            content_type=removed,
            object_id="1",
            action="update",
            changes={"x": [1, 2]},
            recorded_at=T1,
        )
        Revision.objects.create(
            program_id=PROGRAM,
            content_type=ContentType.objects.get_for_model(Tender),
            object_id="987654",
            action="update",
            changes={"label": ["Old", "New"]},
            recorded_at=T1,
        )

        # The retired model is skipped; the update to a missing row touches nothing.
        assert rewound(BETWEEN_T0_T1, lambda: _assert_equal(Tender.objects.filter(pk=987654).exists(), False)) == 1

    def test_a_revision_naming_a_field_the_model_no_longer_has_is_tolerated(self, da, world):
        """A field removed or renamed after a revision was recorded must not
        break every as-of page before the change."""

        tender_id, quote_id = world["tender"]["id"], world["quote"]["id"]
        # Revisions are append-only, so the stale ones are written as a past
        # deploy would have left them: an update and a delete that each name
        # a field the model no longer has.
        with capture_suspended():
            Tender.objects.filter(pk=tender_id).update(label="Tender R2")
            quote = Quote.objects.get(pk=quote_id)
            snapshot = _snapshot(quote)
            quote.delete()
        for model, object_id, action, changes in (
            (Tender, tender_id, "update", {"label": ["Tender R1", "Tender R2"], "retired_field": ["old", "new"]}),
            (Quote, quote_id, "delete", {**snapshot, "retired_field": "gone"}),
        ):
            Revision.objects.create(
                program_id=PROGRAM,
                content_type=ContentType.objects.get_for_model(model),
                object_id=str(object_id),
                action=action,
                changes=changes,
                recorded_at=T1,
            )

        def rewound_anyway():
            assert Tender.objects.get(pk=tender_id).label == "Tender R1"
            assert Quote.objects.get(pk=quote_id).as_quoted_amount == Decimal("50.00")

        assert rewound(BETWEEN_T0_T1, rewound_anyway) == 2

    def test_a_restored_rows_timestamps_follow_recorded_order_not_id_order(self, da, world):
        """A seeder can write a revision after the delete but date it before
        it. `updated_at` comes from the last change before the delete in
        recorded order."""

        quote_id = world["quote"]["id"]
        with at(T2):
            Quote.objects.get(pk=quote_id).delete()
        Revision.objects.create(
            program_id=PROGRAM,
            content_type=ContentType.objects.get_for_model(Quote),
            object_id=str(quote_id),
            action="update",
            changes={"notes": ["", "chased by phone"]},
            recorded_at=T1,
        )

        def stamped():
            quote = Quote.objects.get(pk=quote_id)
            assert (quote.created_at, quote.updated_at) == (T0, T1)

        rewound(BETWEEN_T1_T2, stamped)

    def test_nothing_after_the_instant_undoes_nothing(self, da, world):
        assert rewound(T2, lambda: None) == 0


def test_stored_json_values_come_back_as_their_field_types():
    """The DB would coerce a string on write anyway; this pins the in-memory
    types, which is what a revision's value means to anything else reading it."""
    amount = _coerce(Quote, "as_quoted_amount", "50.0000")
    assert amount == Decimal("50.0000") and isinstance(amount, Decimal)
    assert _coerce(Quote, "validity_until", "2026-06-30") == datetime.date(2026, 6, 30)
    assert _coerce(Tender, "opened_at", "2026-02-01T09:00:00Z") == T1
    # A foreign key's attname resolves to the FK field, whose to_python is its target pk's.
    assert _coerce(Quote, "tender_id", "7") == 7
    # A JSONField value round-trips unchanged -- a JSON string is not parsed again.
    assert _coerce(Quote, "stated_spec", {"notes": ["a"]}) == {"notes": ["a"]}
    assert _coerce(Quote, "stated_spec", '{"not": "parsed"}') == '{"not": "parsed"}'
    assert _coerce(Quote, "superseded_by_id", None) is None


@pytest.mark.django_db(transaction=True)
def test_rewind_outside_a_transaction_is_refused():
    with pytest.raises(RuntimeError):
        rewind(PROGRAM, T0)


@pytest.mark.django_db
class TestRewindOfARowNamedEarlier:
    """A handout can be dated before the store it names was recorded."""

    @pytest.fixture
    def handouts(self, da):
        def handout(when, point):
            with at(when):
                return Movement.objects.create(
                    program_id=PROGRAM,
                    kind="distribution",
                    occurred_on=when.date(),
                    to_supply_point=point,
                    commodity=self.rutf,
                    quantity=1,
                    quantity_unit="sachet",
                )

        op(da, "commodity_upsert", T0, data={"slug": "rutf", "name": "RUTF", "base_unit": "sachet"})
        self.rutf = Commodity.objects.get(slug="rutf")
        with at(T2):
            self.store = self._point("store")
            self.worker = self._point("worker", parent=self.store)
            self.late = self._point("late", parent=self.store)
        return handout(T1, self.worker), handout(T2, self.late)

    def _point(self, slug, **fields):
        return SupplyPoint.objects.create(
            program_id=PROGRAM, slug=slug, name=slug, kind="user_held", source="we_recorded", **fields
        )

    def test_it_is_kept_with_what_it_names_and_nothing_else_is(self, handouts):
        early, _late = handouts

        def check():
            assert set(Movement.objects.values_list("pk", flat=True)) == {early.pk}
            assert set(SupplyPoint.objects.values_list("pk", flat=True)) == {self.worker.pk, self.store.pk}

        rewound(BETWEEN_T1_T2, check)
        assert SupplyPoint.objects.count() == 3

    def test_it_goes_once_the_row_naming_it_is_undone_too(self, handouts):
        # Putting back a unique value ends a batch, between the stores and the early handout.
        with at(BETWEEN_T1_T2):
            self.rutf.slug = "rutf-2"
            self.rutf.save()

        def check():
            assert not Movement.objects.exists()
            assert not SupplyPoint.objects.exists()

        rewound(BETWEEN_T0_T1, check)
        assert SupplyPoint.objects.count() == 3

    def test_it_goes_once_the_change_that_named_it_is_undone(self, da):
        with at(T0):
            child = self._point("child")
        op(da, "commodity_upsert", T0, data={"slug": "rutf", "name": "RUTF", "base_unit": "sachet"})
        with at(T2):
            parent = self._point("parent")
        with at(T1):
            child.parent = parent
            child.save()
        # Ends a batch between the parent and the change that names it.
        rutf = Commodity.objects.get(slug="rutf")
        with at(BETWEEN_T1_T2):
            rutf.slug = "rutf-2"
            rutf.save()

        rewound(
            BETWEEN_T0_T1,
            lambda: _assert_equal(list(SupplyPoint.objects.values_list("slug", "parent")), [("child", None)]),
        )


def _assert_equal(actual, expected):
    assert actual == expected


@pytest.mark.django_db
class TestRewindByEvidenceDay:
    """A synthetic program's history counts from its evidence day; a real one's from when it was recorded."""

    def _commodity(self, da, when, sent_on, slug="ors"):
        source = {"ref": f"test:{slug}:{sent_on}", "sent_on": sent_on, "excerpt": "Simulated."}
        with seed_overrides(PROGRAM, channel="command", recorded_at=when):
            return call_operation(
                "commodity_upsert", da, {"data": {"slug": slug, "name": slug.upper()}, "source": source}
            )

    def test_synthetic_write_recorded_later_shows_from_its_evidence_day(self, da):
        # Recorded at T2 (one sitting, after the fact), evidence dated in January.
        self._commodity(da, T2, "2026-01-05")
        from connect_labs.supply_chain.models import Commodity

        def present():
            assert Commodity.objects.filter(slug="ors").exists()

        def absent():
            assert not Commodity.objects.filter(slug="ors").exists()

        assert rewound(BETWEEN_T0_T1, present) == 0
        assert rewound(T0, absent) == 1

    def test_evidence_day_never_moves_a_write_later(self, da):
        # Evidence dated after the recording: the recording time stands.
        self._commodity(da, T0, "2026-03-20", slug="zinc")
        from connect_labs.supply_chain.models import Commodity

        def present():
            assert Commodity.objects.filter(slug="zinc").exists()

        assert rewound(BETWEEN_T0_T1, present) == 0

    def test_a_row_named_by_one_that_stays_is_kept(self, da):
        # The item is dated January by its evidence; the commodity it names was
        # written down in March with no evidence. As of January the item stays,
        # so its commodity must too, while an unnamed one from March goes.
        for slug in ("ors", "zinc"):
            op(da, "commodity_upsert", T2, data={"slug": slug, "name": slug.upper()})
        source = {"ref": "test:item", "sent_on": "2026-01-05", "excerpt": "Simulated."}
        op(
            da,
            "item_upsert",
            T2,
            data={"sku": "ORS-SACHET", "name": "ORS sachet", "commodity_slug": "ors"},
            source=source,
        )

        def named_kept():
            assert list(Commodity.objects.filter(scope_key=f"prog:{PROGRAM}").values_list("slug", flat=True)) == [
                "ors"
            ]

        rewound(BETWEEN_T0_T1, named_kept)
        assert Commodity.objects.filter(scope_key=f"prog:{PROGRAM}").count() == 2

    def test_real_program_rewinds_by_recording_time(self):
        real = SupplyDataAccess(program_id=OTHER_PROGRAM, caller=SYSTEM)
        call_operation(
            "commodity_upsert",
            real,
            {
                "data": {"slug": "ors", "name": "ORS"},
                "source": {"ref": "test:real:ors", "sent_on": "2026-01-05", "excerpt": "An email."},
            },
        )
        from connect_labs.supply_chain.models import Commodity

        yesterday = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=1)

        def absent():
            assert not Commodity.objects.filter(slug="ors").exists()

        assert rewound(yesterday, absent, program_id=OTHER_PROGRAM) == 1
