"""The data-load registry: only named loads run, only with parameters their schema allows; each run is audited."""

from __future__ import annotations

import pytest

from connect_labs.audit_trail.context import audit_context
from connect_labs.audit_trail.models import AuditEvent
from connect_labs.labs.data_loads import DataLoadError, InvalidParams, registry

# --- the names ----------------------------------------------------------------------------


def test_the_registered_loads_are_the_reference_data_commands():
    assert set(registry.loads()) == {
        "load_boundaries",
        "load_geopode_from_drive",
        "load_grid3",
        "load_ward_populations",
        "load_hdx_cod",
        "load_africa_boundaries",
        "load_indicators",
    }


def test_every_registered_load_resolves_to_a_function_that_takes_its_parameters_and_a_log():
    import inspect

    for entry in registry.loads().values():
        params = inspect.signature(entry.function()).parameters
        assert "log" in params, entry.name
        missing = set(entry.properties) - set(params)
        assert not missing, f"{entry.name}'s schema names {missing}, which its function does not take"


@pytest.mark.parametrize("name", ["shell", "dumpdata", "load_boundaries KEN", "", None, "flush"])
def test_an_unknown_name_is_refused(name):
    with pytest.raises(registry.UnknownLoad):
        registry.validate(name, {})


# --- the parameters -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "name,params,says",
    [
        ("load_boundaries", {}, "iso_codes"),
        ("load_boundaries", {"iso_codes": ["KEN"], "extra": 1}, "extra"),
        ("load_boundaries", {"iso_codes": ["ken"]}, "does not match"),
        ("load_boundaries", {"iso_codes": ["KEN; rm -rf /"]}, "does not match"),
        ("load_boundaries", {"iso_codes": ["KEN"], "levels": [9]}, "is not one of"),
        ("load_boundaries", {"iso_codes": "KEN"}, "not of type"),
        ("load_hdx_cod", {"iso_code": "NER"}, "dataset"),
        ("load_hdx_cod", {"iso_code": "NER", "dataset": "../etc/passwd"}, "does not match"),
        ("load_hdx_cod", {"iso_code": "NER", "dataset": "cod-ab-ner", "supersede_source": "hdx"}, "is not one of"),
        ("load_geopode_from_drive", {"iso_codes": ["XXX"]}, "is not one of"),
        ("load_geopode_from_drive", {}, "not both and not neither"),
        ("load_geopode_from_drive", {"iso_codes": ["NGA"], "all_countries": True}, "not both"),
        ("load_grid3", {"datasets": ["nga-everything"]}, "is not one of"),
        ("load_grid3", {}, "not neither"),
        ("load_ward_populations", {"path": "/etc/passwd"}, "path"),
        ("load_geopode_from_drive", {"all_countries": True, "manifest_path": "/tmp/x.json"}, "manifest_path"),
        ("load_indicators", {"stage": "everything"}, "is not one of"),
        ("load_indicators", {"workers": 500}, "maximum"),
        ("load_indicators", {"iso_codes": ["USA"]}, "is not one of"),
        ("load_africa_boundaries", {"clear": "yes"}, "not of type"),
    ],
)
def test_bad_parameters_are_refused_before_anything_runs(name, params, says):
    with pytest.raises(InvalidParams, match=says):
        registry.validate(name, params)


def test_params_must_be_an_object():
    with pytest.raises(InvalidParams):
        registry.validate("load_ward_populations", ["--dry-run"])


def test_good_parameters_pass_unchanged():
    params = {"iso_code": "UGA", "dataset": "cod-ab-uga", "only_levels": [3, 4], "supersede_source": "geoboundaries"}
    assert registry.validate("load_hdx_cod", params) == params
    assert registry.validate("load_ward_populations", None) == {}
    assert registry.validate("load_indicators", {"stage": "births", "iso_codes": ["RWA"]})


# --- running and recording ----------------------------------------------------------------


@pytest.fixture
def fake_ward_populations(monkeypatch):
    from connect_labs.labs.admin_boundaries import loads

    calls = []

    def fake(dry_run=False, path=None, log=None):
        calls.append({"dry_run": dry_run, "path": path})
        log("matched 3 wards")
        return {"matched": 3, "dry_run": dry_run}

    monkeypatch.setattr(loads, "load_ward_populations", fake)
    return calls


@pytest.mark.django_db
def test_run_calls_the_function_with_the_validated_params_and_records_the_run(fake_ward_populations):
    from connect_labs.users.models import User

    user = User.objects.create(username="loader", email="loader@dimagi.com")
    lines = []
    with audit_context(user=user, source="mcp", request_id="mcp-job:1234"):
        out = registry.run("load_ward_populations", {"dry_run": True}, log=lines.append)

    assert out == {"matched": 3, "dry_run": True}
    assert fake_ward_populations == [{"dry_run": True, "path": None}]
    assert lines == ["matched 3 wards"]
    event = AuditEvent.objects.get(resource_type="data_load")
    assert event.resource_id == "load_ward_populations"
    assert event.username == "loader" and event.source == "mcp" and event.outcome == "success"
    assert event.metadata["params"] == {"dry_run": True}
    assert event.metadata["job_id"] == "1234"
    assert event.metadata["summary"] == {"matched": 3, "dry_run": True}


@pytest.mark.django_db
def test_a_failed_run_is_recorded_as_a_failure_and_raises(monkeypatch):
    from connect_labs.labs.admin_boundaries import loads

    def broken(dry_run=False, path=None, log=None):
        raise DataLoadError("the fixture is missing")

    monkeypatch.setattr(loads, "load_ward_populations", broken)
    with pytest.raises(DataLoadError, match="fixture is missing"):
        registry.run("load_ward_populations", {})
    event = AuditEvent.objects.get(resource_type="data_load")
    assert event.outcome == "failure"
    assert "fixture is missing" in event.metadata["error"]


@pytest.mark.django_db
def test_a_refusal_the_load_reports_is_a_failure(monkeypatch):
    from connect_labs.labs.indicators import loads

    monkeypatch.setattr(loads, "load_indicators", lambda log=None, **kw: {"refused": "no ADM1 boundaries"})
    with pytest.raises(DataLoadError, match="no ADM1 boundaries"):
        registry.run("load_indicators", {"stage": "births"})


@pytest.mark.django_db
def test_an_invalid_run_runs_nothing_and_records_nothing(fake_ward_populations):
    with pytest.raises(InvalidParams):
        registry.run("load_ward_populations", {"dry_run": "please"})
    assert fake_ward_populations == []
    assert not AuditEvent.objects.filter(resource_type="data_load").exists()


@pytest.mark.django_db
def test_last_runs_reads_the_latest_event_per_load(fake_ward_populations):
    registry.run("load_ward_populations", {"dry_run": True})
    registry.run("load_ward_populations", {})
    last = registry.last_runs()
    assert set(last) == {"load_ward_populations"}
    assert last["load_ward_populations"]["params"] == {}
    assert last["load_ward_populations"]["outcome"] == "success"
