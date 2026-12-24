"""Two runs of the pipeline that are answers, and were reported as failures (2026-12-23).

An opportunity with no visits, read with a filter: nothing is cached for zero visits, so reading the
rows back found nothing and the run failed. And two runs building one result at once: the slower was
refused by the unique key and failed, with the result it wanted already stored by the other.

The backend is a stand-in, so nothing here touches a database.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from connect_labs.labs.analysis import pipeline as pipeline_module
from connect_labs.labs.analysis.backends.sql.cache import CacheConcurrencyError, DuplicateSourceVisitsError
from connect_labs.labs.analysis.config import AnalysisPipelineConfig, CacheStage, FieldComputation
from connect_labs.labs.analysis.pipeline import AnalysisPipeline, AnalysisPipelineError

OPP = 2344
VISITS = "labs_computed_visit_cache"


def _result(rows=()):
    return SimpleNamespace(rows=list(rows), metadata={})


def _config(filters=None, stage=CacheStage.VISIT_LEVEL):
    return AnalysisPipelineConfig(
        grouping_key="username",
        fields=[FieldComputation(name="status_text", path="status")],
        filters=filters or {},
        terminal_stage=stage,
        pipeline_id=7,
    )


@pytest.fixture
def run(monkeypatch):
    """Run the pipeline over a stand-in backend: `visits` downloaded, `cached` what each cache read finds."""
    monkeypatch.setattr(pipeline_module.sentry_sdk, "capture_exception", MagicMock())

    def go(config, *, visits, cached, processed=None, error=None, force_refresh=False):
        pipeline = AnalysisPipeline(access_token="t")
        backend = MagicMock()
        reads = MagicMock(side_effect=cached)
        backend.get_cached_visit_result = backend.get_cached_entity_result = backend.get_cached_flw_result = reads
        backend.process_and_cache.side_effect = error
        backend.process_and_cache.return_value = processed or _result()

        def download(*args, **kwargs):
            pipeline._visit_count, pipeline._raw_data_already_stored = visits, True
            return iter(())

        monkeypatch.setattr(pipeline, "_check_drive_access", lambda *a: None)
        monkeypatch.setattr(pipeline, "_select_backend", lambda *a: None)
        monkeypatch.setattr(pipeline, "_expected_count_for_cache", lambda *a: 0)
        monkeypatch.setattr(pipeline, "_record_gdrive_result", lambda *a: None)
        monkeypatch.setattr(pipeline, "_consume_raw_visits_stream", download)
        pipeline.backend, pipeline.backend_name = backend, "sql"
        return pipeline.stream_analysis_ignore_events(config, OPP, force_refresh=force_refresh)

    return go


@pytest.mark.parametrize("force_refresh, cached", [(False, [None, None]), (True, [None])])
def test_a_filter_over_no_visits_is_an_empty_result(run, force_refresh, cached):
    result = run(_config({"status": ["approved"]}), visits=0, cached=cached, force_refresh=force_refresh)
    assert result.rows == []


def test_visits_that_cannot_be_read_back_are_still_a_failure(run):
    with pytest.raises(RuntimeError, match="Failed to read filtered data"):
        run(_config({"status": ["approved"]}), visits=9, cached=[None, None], processed=_result([1]))


def _collision(table=VISITS):
    return CacheConcurrencyError("Concurrent write", table=table, opportunity_id=OPP)


def test_a_run_beaten_to_the_same_result_serves_it(run, caplog):
    stored = _result(["row"])
    assert run(_config(), visits=9, cached=[None, stored], error=_collision()) is stored
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


def test_a_forced_refresh_never_serves_rows_it_may_have_been_asked_to_replace(run):
    with pytest.raises(RuntimeError, match="Concurrent write"):
        run(_config(), visits=9, cached=[_result(["old"])], error=_collision(), force_refresh=True)


@pytest.mark.parametrize(
    "error",
    [
        _collision("labs_raw_visit_cache"),  # the visits themselves: this stage was not built by anyone
        DuplicateSourceVisitsError(opportunity_id=OPP, duplicate_ids=["1"], total_rows=2),
    ],
    ids=["another table", "the source repeats an id"],
)
def test_any_other_collision_is_still_a_failure(run, error):
    with pytest.raises(RuntimeError, match="Analysis pipeline failed"):
        run(_config(), visits=9, cached=[None, _result(["row"])], error=error)


NOT_CONNECTED = "CommCare OAuth not configured or expired. Please authorize it at /labs/commcare/initiate/"


@pytest.mark.parametrize("error, level", [(ValueError(NOT_CONNECTED), "WARNING"), (ValueError("boom"), "ERROR")])
def test_a_viewer_who_has_not_connected_commcare_is_not_a_labs_error(run, caplog, error, level):
    with pytest.raises(AnalysisPipelineError, match="Analysis pipeline failed") as raised:
        run(_config(), visits=9, cached=[None], error=error)
    assert raised.value.__cause__ is error
    assert [r.levelname for r in caplog.records if str(error) in r.getMessage()] == [level]


@pytest.mark.parametrize(
    "error, errors_logged", [(AnalysisPipelineError("Analysis pipeline failed: boom"), 0), (KeyError("x"), 1)]
)
def test_execute_pipeline_logs_a_failure_the_run_already_logged_only_as_a_warning(
    monkeypatch, caplog, error, errors_logged
):
    from connect_labs.workflow.data_access import PipelineDataAccess

    access = PipelineDataAccess.__new__(PipelineDataAccess)
    failing = MagicMock()
    failing.stream_analysis_ignore_events.side_effect = error
    monkeypatch.setattr(access, "get_definition", lambda _id: SimpleNamespace(schema={"fields": []}, name="p"))
    monkeypatch.setattr(access, "_analysis_pipeline", lambda *a, **k: failing)

    answer = access.execute_pipeline(7, OPP, config=_config())

    assert answer == {"rows": [], "metadata": {"error": str(error)}}
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) == errors_logged
