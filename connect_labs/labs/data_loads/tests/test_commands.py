"""The management commands still work, as thin wrappers over the same functions the registry runs."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from connect_labs.audit_trail.models import AuditEvent

pytestmark = pytest.mark.django_db


def _run(*args) -> str:
    out = StringIO()
    call_command(*args, stdout=out)
    return out.getvalue()


def test_load_ward_populations_dry_run_reads_the_fixture_and_records_the_run():
    text = _run("load_ward_populations", "--dry-run")
    assert "ward populations" in text and "dry run" in text
    event = AuditEvent.objects.get(resource_type="data_load", resource_id="load_ward_populations")
    assert event.metadata["params"] == {"dry_run": True}


def test_load_boundaries_dry_run_counts_without_fetching(monkeypatch):
    from connect_labs.labs.admin_boundaries import services

    monkeypatch.setattr(services.GeoBoundariesLoader, "load_country", lambda *a, **k: pytest.fail("fetched"))
    text = _run("load_boundaries", "ken", "--levels", "0", "1", "--dry-run")
    assert "[KEN] would replace" in text
    assert "COMPLETE" in text


def test_load_boundaries_hands_the_loader_its_arguments(monkeypatch):
    from connect_labs.labs.admin_boundaries import services

    seen = []

    def fake(self, iso_code, levels=None, clear=False, on_progress=None):
        seen.append((iso_code, levels, clear))
        return services.CountryLoadResult(iso_code=iso_code, total_loaded=2)

    monkeypatch.setattr(services.GeoBoundariesLoader, "load_country", fake)
    _run("load_boundaries", "KEN", "UGA", "--levels", "1", "--clear")
    assert seen == [("KEN", [1], True), ("UGA", [1], True)]


def test_load_geopode_from_drive_dry_run_lists_the_manifest_entry():
    text = _run("load_geopode_from_drive", "--iso", "NGA", "--dry-run")
    assert "[dry-run] NGA <- drive" in text


def test_load_geopode_from_drive_refuses_a_country_not_in_the_manifest():
    with pytest.raises(CommandError, match="Not in the GeoPoDe manifest: XXX"):
        _run("load_geopode_from_drive", "--iso", "XXX", "--dry-run")


def test_load_grid3_lists_and_refuses_an_unknown_dataset():
    assert "nga-wards: NGA level 3" in _run("load_grid3", "--list")
    with pytest.raises(CommandError, match="unknown"):
        _run("load_grid3", "nga-everything")


def test_load_grid3_hands_grid3_the_dataset(monkeypatch):
    from connect_labs.labs.admin_boundaries import grid3

    seen = []
    monkeypatch.setattr(grid3, "load", lambda ds, dry_run=False: seen.append((ds.key, dry_run)) or {"rows": 0})
    _run("load_grid3", "nga-wards", "--dry-run")
    assert seen == [("nga-wards", True)]


def test_load_africa_boundaries_loads_adm2_only_where_igme_publishes_it(monkeypatch):
    from connect_labs.labs.admin_boundaries import services

    seen = []

    def fake(self, iso_code, levels=None, clear=False, on_progress=None):
        seen.append((iso_code, levels))
        return services.CountryLoadResult(iso_code=iso_code, total_loaded=1)

    monkeypatch.setattr(services.GeoBoundariesLoader, "load_country", fake)
    text = _run("load_africa_boundaries", "--iso", "UGA,KEN", "--adm2")
    assert seen == [("UGA", [0, 1, 2]), ("KEN", [0, 1])]
    assert "Africa now holds" in text


def test_load_indicators_with_no_boundaries_says_so_and_does_not_fail():
    text = _run("load_indicators", "--stage", "births", "--iso", "RWA")
    assert "No ADM1 boundaries" in text
