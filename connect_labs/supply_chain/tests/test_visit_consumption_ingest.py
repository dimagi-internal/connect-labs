"""visit_consumption_ingest end to end: through the synthetic export client, as one recorded call.

THIS REPOSITORY IS PUBLIC. Every id and answer here is invented.
"""

from datetime import date
from unittest.mock import patch

import pytest
from django.core.management import call_command

from connect_labs.labs.access.scopes import SYSTEM
from connect_labs.labs.synthetic import registry
from connect_labs.labs.synthetic.models import SyntheticOpportunity
from connect_labs.supply_chain.data_access import SupplyDataAccess
from connect_labs.supply_chain.history.models import OperationCall, Revision
from connect_labs.supply_chain.models import Commodity, DispensingRule, Item, Movement, SupplyPoint, WorkerVisit
from connect_labs.supply_chain.operations import call_operation
from connect_labs.supply_chain.stock.services import visit_reader
from connect_labs.supply_chain.stock.services.dispensing import validate_lines

pytestmark = pytest.mark.django_db

OPP = 20871  # the programme is the opportunity's own
PATH = "form.rutf_dispensing.rutf_sachets_dispensed"
FETCH = "connect_labs.supply_chain.stock.services.visit_source.fetch_visits"


def export_record(vid, sachets, status="pending"):
    """One row as Connect's user_visits export (and a synthetic fixture) holds it."""
    return {
        "id": vid,
        "opportunity_id": OPP,
        "username": "worker-acacia",
        "user_id": "uuid-acacia",
        "visit_date": "2026-09-20",
        "status": status,
        "flag_reason": {},
        "status_modified_date": "2026-09-20T12:00:00",
        "form_json": {
            "id": f"xf-{vid}",
            "form": {"@name": "Visit Form", "rutf_dispensing": {"rutf_sachets_dispensed": str(sachets)}},
        },
        "images": [],
    }


@pytest.fixture
def synthetic():
    SyntheticOpportunity.objects.create(
        opportunity_id=OPP, labs_only=True, enabled=True, label="reader tests", gdrive_folder_id="folder-test"
    )
    registry.invalidate_cache()
    yield
    registry.invalidate_cache()


@pytest.fixture
def da(synthetic):
    return SupplyDataAccess(program_id=OPP, opportunity_id=OPP, caller=SYSTEM)


@pytest.fixture
def rule(da):
    commodity = Commodity.objects.create(
        scope_key=f"prog:{OPP}", slug="rutf", name="RUTF", base_unit="sachet", pack_unit="carton", base_per_pack=150
    )
    item = Item.objects.create(
        scope_key=f"prog:{OPP}",
        sku="rutf",
        name="RUTF",
        commodity=commodity,
        base_unit="sachet",
        pack_unit="carton",
        base_per_pack=150,
    )
    store = SupplyPoint.objects.create(
        program_id=OPP, slug="partner-store", name="Partner store", kind="regional_store", source="we_recorded"
    )
    return DispensingRule.objects.create(
        program_id=OPP,
        opportunity_id=OPP,
        item=item,
        resupply_point=store,
        active_from=date(2026, 8, 1),
        lines=validate_lines([{"kind": "stated", "paths": [PATH], "unit": "sachet"}], item),
    )


class FakeStore:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def load_endpoint(self, opp_id, endpoint_key):
        self.calls.append((opp_id, endpoint_key))
        return self.rows if endpoint_key == "user_visits" else []


def test_the_reader_reads_through_the_synthetic_export_client(da, rule):
    store = FakeStore([export_record(9001, 14)])
    with patch("connect_labs.labs.integrations.connect.factory._get_fixture_store", return_value=store):
        report = call_operation("visit_consumption_ingest", da, {"opportunity_id": OPP})

    assert report["posted"] == 1
    assert (OPP, "user_visits") in store.calls
    assert Movement.objects.get(kind="consumption").visit_id == "9001"


def test_the_run_is_one_recorded_call_and_its_rows_carry_revisions(da, rule):
    with patch(FETCH, return_value=[export_record(9001, 14)]):
        call_operation("visit_consumption_ingest", da, {"opportunity_id": OPP})

    call = OperationCall.objects.get(operation="visit_consumption_ingest")
    movement = Movement.objects.get(kind="consumption")
    worker = SupplyPoint.objects.get(kind="user_held")
    remembered = WorkerVisit.objects.get(visit_id="9001")
    for row in (movement, worker, remembered):
        assert Revision.objects.filter(call=call, object_id=str(row.pk), action="create").exists()


def test_until_and_refresh_reach_the_reader_and_the_source(da, rule):
    with patch(FETCH, return_value=[export_record(9001, 14)]) as fetch:
        report = call_operation(
            "visit_consumption_ingest", da, {"opportunity_id": OPP, "until": "2026-09-19", "refresh": True}
        )

    assert fetch.call_args.kwargs == {"force_refresh": True}
    assert (report["posted"], report["after_until"]) == (0, 1)


def test_a_real_programme_is_refused(rule):
    real = SupplyDataAccess(program_id=263, opportunity_id=2230, caller=SYSTEM)
    with patch(FETCH) as fetch, pytest.raises(ValueError, match="refusing"):
        call_operation("visit_consumption_ingest", real, {"opportunity_id": 2230})
    fetch.assert_not_called()


def test_the_command_dry_run_keeps_nothing(da, rule, capsys):
    with patch(FETCH, return_value=[export_record(9001, 14)]):
        call_command("supply_ingest_visit_consumption", "--program", str(OPP), "--opportunity", str(OPP), "--dry-run")

    assert "would post 1" in capsys.readouterr().out
    assert not Movement.objects.filter(kind="consumption").exists()
    assert not WorkerVisit.objects.exists()
    assert not OperationCall.objects.filter(operation="visit_consumption_ingest").exists()


def test_the_command_posts(da, rule, capsys):
    with patch(FETCH, return_value=[export_record(9001, 14)]):
        call_command("supply_ingest_visit_consumption", "--program", str(OPP), "--opportunity", str(OPP))
    assert "posted 1" in capsys.readouterr().out
    assert Movement.objects.filter(kind="consumption").count() == 1


def test_the_scheduled_run_reads_synthetic_programmes_and_skips_real_ones(da, rule):
    real_store = SupplyPoint.objects.create(
        program_id=263, slug="real-store", name="Real store", kind="regional_store", source="we_recorded"
    )
    DispensingRule.objects.create(
        program_id=263,
        opportunity_id=2230,
        item=rule.item,
        resupply_point=real_store,
        active_from=date(2026, 8, 1),
        lines=rule.lines,
    )

    with patch(FETCH, return_value=[export_record(9001, 14)]) as fetch:
        results = visit_reader.run_scheduled()

    assert results[str(OPP)]["posted"] == 1
    assert results["2230"] == {"skipped": "not a synthetic program"}
    assert [c.args[0] for c in fetch.call_args_list] == [OPP]


def test_one_failing_opportunity_does_not_stop_the_scheduled_run(da, rule):
    with patch(FETCH, side_effect=RuntimeError("export unavailable")):
        results = visit_reader.run_scheduled()
    assert results[str(OPP)] == {"error": "export unavailable"}


def test_an_opportunity_turned_off_is_skipped_by_the_scheduled_run_without_an_error(da, rule, caplog):
    SyntheticOpportunity.objects.filter(opportunity_id=OPP).update(enabled=False)
    registry.invalidate_cache()
    results = visit_reader.run_scheduled()
    assert "turned off" in results[str(OPP)]["skipped"]
    assert [r for r in caplog.records if r.levelname == "ERROR"] == []
    assert not OperationCall.objects.filter(operation="visit_consumption_ingest").exists()


def test_the_beat_task_runs_the_scheduled_reader():
    from connect_labs.supply_chain.tasks import ingest_visit_consumption

    with patch.object(visit_reader, "run_scheduled", return_value={"ok": True}) as run:
        assert ingest_visit_consumption() == {"ok": True}
    run.assert_called_once_with()


@pytest.mark.parametrize("bad", ["2026/09/19", "yesterday", "2026-9-19", "20260919", "", "2026-09-19T00:00"])
def test_a_bad_until_is_refused_before_anything_is_read(da, rule, bad):
    with patch(FETCH) as fetch, pytest.raises(ValueError, match="is not a YYYY-MM-DD day"):
        call_operation("visit_consumption_ingest", da, {"opportunity_id": OPP, "until": bad})
    fetch.assert_not_called()
    assert not OperationCall.objects.filter(operation="visit_consumption_ingest").exists()


def test_the_command_refuses_a_bad_until(da, rule):
    from django.core.management.base import CommandError

    with patch(FETCH) as fetch, pytest.raises(CommandError, match="is not a YYYY-MM-DD day"):
        call_command(
            "supply_ingest_visit_consumption",
            "--program",
            str(OPP),
            "--opportunity",
            str(OPP),
            "--until",
            "21/09/2026",
        )
    fetch.assert_not_called()


def test_the_scheduled_run_reverses_under_a_rule_since_switched_off(da, rule):
    with patch(FETCH, return_value=[export_record(9001, 14)]):
        visit_reader.run_scheduled()
    DispensingRule.objects.filter(pk=rule.pk).update(status="inactive")

    with patch(FETCH, return_value=[export_record(9001, 14, status="rejected")]):
        results = visit_reader.run_scheduled()

    assert results[str(OPP)]["reversed"] == 1
    assert Movement.objects.filter(visit_id="9001", reverses__isnull=False).count() == 1


def _rule_on(rule, opportunity_id):
    """A rule written straight to the database, past every save-time check."""
    return DispensingRule.objects.create(
        program_id=OPP,
        opportunity_id=opportunity_id,
        item=rule.item,
        resupply_point=rule.resupply_point,
        active_from=date(2026, 8, 1),
        lines=rule.lines,
    )


def test_ingest_refuses_a_real_opportunity_under_a_synthetic_programme_and_fetches_nothing(da, rule):
    _rule_on(rule, 2230)
    with patch(FETCH) as fetch, pytest.raises(ValueError, match="not a registered labs-only opportunity"):
        call_operation("visit_consumption_ingest", da, {"opportunity_id": 2230})
    fetch.assert_not_called()
    assert not Movement.objects.filter(kind="consumption").exists()


def test_ingest_refuses_another_programmes_labs_only_opportunity(da, rule):
    SyntheticOpportunity.objects.create(
        opportunity_id=20999, labs_only=True, enabled=True, label="someone else's", gdrive_folder_id="f"
    )
    with patch(FETCH) as fetch, pytest.raises(ValueError, match="belongs to program 20999"):
        call_operation("visit_consumption_ingest", da, {"opportunity_id": 20999})
    fetch.assert_not_called()


def test_the_scheduled_run_skips_a_rule_on_a_real_opportunity_without_fetching_it(da, rule):
    _rule_on(rule, 2230)
    with patch(FETCH, return_value=[export_record(9001, 14)]) as fetch:
        results = visit_reader.run_scheduled()

    assert "not a registered labs-only opportunity" in results["2230"]["skipped"]
    assert results[str(OPP)]["posted"] == 1
    assert [c.args[0] for c in fetch.call_args_list] == [OPP]


REREAD_TASK = "connect_labs.supply_chain.tasks.ingest_visit_consumption.delay"


def _half_the_answer(rule):
    """Correct the rule: every answer now means one sachet, whatever it says."""
    lines = [{"kind": "protocol", "given_paths": [PATH], "quantity": "1", "unit": "sachet"}]
    DispensingRule.objects.filter(pk=rule.pk).update(lines=validate_lines(lines, rule.item))


def test_a_corrected_rule_reaches_visits_already_read_only_when_they_are_read_again(
    da, rule, django_capture_on_commit_callbacks
):
    rows = [export_record(9001, 14), export_record(9002, 6)]
    with patch(FETCH, return_value=rows):
        visit_reader.run_scheduled()
        rows[1] = export_record(9002, 6, status="rejected")
        visit_reader.run_scheduled()
        _half_the_answer(rule)
        visit_reader.run_scheduled()
        assert Movement.objects.get(visit_id="9001").quantity == 14

        with patch(REREAD_TASK) as start, django_capture_on_commit_callbacks(execute=True):
            done = call_operation("visit_consumption_reread", da, {"opportunity_id": OPP, "item_ids": [rule.item_id]})
        start.assert_called_once_with()
        assert done["cleared"] == 2
        assert not Movement.objects.filter(kind="consumption").exists()

        visit_reader.run_scheduled()
    # The rejected visit is not posted at all this time, so there is nothing to put back.
    (movement,) = Movement.objects.filter(kind="consumption")
    assert (movement.visit_id, movement.quantity) == ("9001", 1)


def test_reading_again_keeps_what_somebody_removed_and_what_nothing_would_post(da, rule):
    with patch(FETCH, return_value=[export_record(v, 14) for v in (9001, 9002, 9003)]):
        visit_reader.run_scheduled()
    removed = Movement.objects.get(visit_id="9001")
    call_operation("movement_remove", da, {"movement_id": removed.pk, "reason": "Never happened"})
    # 9003 is no longer in the export.
    with patch(FETCH, return_value=[export_record(v, 14) for v in (9001, 9002)]), patch(REREAD_TASK):
        done = call_operation("visit_consumption_reread", da, {"opportunity_id": OPP, "item_ids": [rule.item_id]})
    assert done["cleared"] == 1
    left = Movement.objects.filter(kind="consumption", reverses__isnull=True).values_list("visit_id", flat=True)
    assert sorted(left) == ["9001", "9003"]


def test_reading_again_is_refused_where_nothing_would_post_the_stock_back(da, rule):
    with patch(FETCH, return_value=[export_record(9001, 14)]):
        visit_reader.run_scheduled()
        DispensingRule.objects.filter(pk=rule.pk).update(status="inactive")
        with pytest.raises(ValueError, match="no active dispensing rule"):
            call_operation("visit_consumption_reread", da, {"opportunity_id": OPP, "item_ids": [rule.item_id]})
    assert Movement.objects.filter(kind="consumption").count() == 1


def test_a_real_programmes_visits_are_never_read_again(rule):
    real = SupplyDataAccess(program_id=263, opportunity_id=2230, caller=SYSTEM)
    with patch(FETCH) as fetch, pytest.raises(ValueError, match="only labs-only programs"):
        call_operation("visit_consumption_reread", real, {"opportunity_id": 2230, "item_ids": [rule.item_id]})
    fetch.assert_not_called()
