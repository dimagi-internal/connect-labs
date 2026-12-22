"""`pipeline-rows` reads one worker's rows from the cache, not the whole opportunity's.

A page that walks an opportunity's workers asks once per worker. Building every visit of
a large opportunity for each of them cost 10-15 s of web CPU and over a gigabyte a time.
These run against real cache rows: what is read, and that the answer is the same.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.test import RequestFactory
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql import backend as sql_backend
from connect_labs.labs.analysis.backends.sql.models import ComputedEntityCache, ComputedFLWCache, ComputedVisitCache
from connect_labs.labs.analysis.config import AnalysisPipelineConfig, CacheStage, FieldComputation
from connect_labs.labs.analysis.pipeline import AnalysisPipeline
from connect_labs.labs.analysis.utils import get_config_hash
from connect_labs.workflow import views
from connect_labs.workflow.data_access import PipelineDataAccess

pytestmark = pytest.mark.django_db

DEF_ID = 31613
OPP = 76501
PIPELINE_ID = 26664
WORKERS = ["flw_1", "flw_2", "flw_1", "flw_3", "flw_1"]


def _config(stage=CacheStage.VISIT_LEVEL, fields=("n", "case")):
    return AnalysisPipelineConfig(
        grouping_key="username",
        fields=[FieldComputation(name=name, path=f"form.{name}") for name in fields],
        terminal_stage=stage,
        pipeline_id=PIPELINE_ID,
    )


def _slot(config):
    return {
        "opportunity_id": OPP,
        "pipeline_id": PIPELINE_ID,
        "config_hash": get_config_hash(config),
        "visit_count": len(WORKERS),
        "expires_at": timezone.now() + timedelta(hours=1),
    }


def _seed_visits(config, computed=lambda i: {"n": i, "case": f"case_{i}"}):
    ComputedVisitCache.objects.bulk_create(
        ComputedVisitCache(**_slot(config), visit_id=f"v{i}", username=worker, computed_fields=computed(i))
        for i, worker in enumerate(WORKERS)
    )


class _Access(PipelineDataAccess):
    """The real cached read, over a pipeline record and config given to it."""

    def __init__(self, config):
        self._config = config

    def get_definition(self, _definition_id):
        definition = MagicMock(schema={"terminal_stage": "visit_level"})
        definition.name = "visits"
        return definition

    def use_sources(self, _sources):
        pass

    def close(self):
        pass

    def _schema_to_config(self, _schema, _definition_id):
        return self._config

    def _analysis_pipeline(self, _cls):
        return AnalysisPipeline(access_token="t")


@pytest.fixture
def built(monkeypatch):
    """How many cached rows were turned into row objects."""
    seen = []
    real = sql_backend.visit_row_from_cache
    monkeypatch.setattr(sql_backend, "visit_row_from_cache", lambda row: seen.append(row.visit_id) or real(row))
    return seen


def _rows(config, **params):
    request = RequestFactory().get(
        f"/labs/workflow/api/{DEF_ID}/pipeline-rows/", {"alias": "visits", "opportunity_id": OPP, **params}
    )
    request.user = MagicMock(is_authenticated=True)
    request.session = {"labs_oauth": {"access_token": "t"}}
    request.labs_context = {"opportunity_id": OPP}
    definition = MagicMock(opportunity_ids=[OPP], program_id=None)
    definition.pipeline_sources = [{"pipeline_id": PIPELINE_ID, "alias": "visits"}]
    wda = MagicMock()
    wda.get_definition.return_value = definition
    with (
        patch.object(views, "WorkflowDataAccess", return_value=wda),
        patch.object(views, "PipelineDataAccess", return_value=_Access(config)),
    ):
        response = views.pipeline_rows_api(request, DEF_ID)
    body = json.loads(response.content)
    assert response.status_code == 200, body
    return body


def test_one_workers_drill_builds_only_that_workers_rows(built):
    config = _config()
    _seed_visits(config)
    body = _rows(config, username="flw_1")
    assert sorted(r["id"] for r in body["rows"]) == ["v0", "v2", "v4"]
    assert sorted(built) == ["v0", "v2", "v4"]


def test_a_worker_with_no_rows_is_an_answer_not_a_cold_cache():
    config = _config()
    _seed_visits(config)
    body = _rows(config, username="nobody")
    assert body["rows"] == [] and body["metadata"]["from_cache"] is True


def test_an_unfiltered_read_builds_no_more_than_the_limit(built):
    config = _config()
    _seed_visits(config)
    body = _rows(config, limit=2)
    assert len(body["rows"]) == 2 and body["metadata"]["truncated"] is True
    assert len(built) == 2


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_below_one_reads_one_row(limit, built):
    config = _config()
    _seed_visits(config)
    assert len(_rows(config, limit=limit)["rows"]) == 1
    assert len(built) == 1


def test_the_limit_does_not_cut_before_cases_are_matched():
    config = _config()
    _seed_visits(config)
    body = _rows(config, limit=1, case_key="case", case_ids="case_4")
    assert [r["id"] for r in body["rows"]] == ["v4"]


def test_a_pipeline_with_its_own_username_field_is_filtered_by_that_field():
    # The declared field replaces the column in the row, so the column cannot decide.
    config = _config(fields=("n", "username"))
    _seed_visits(config, computed=lambda i: {"n": i, "username": "field_a" if i == 3 else "field_b"})
    assert [r["id"] for r in _rows(config, username="field_a", limit=1)["rows"]] == ["v3"]
    assert _rows(config, username="flw_1")["rows"] == []


@pytest.mark.parametrize(
    ("stage", "model", "extra"),
    [
        (CacheStage.ENTITY, ComputedEntityCache, lambda i: {"entity_id": f"e{i}"}),
        (CacheStage.AGGREGATED, ComputedFLWCache, lambda i: {}),
    ],
)
def test_the_grouped_stages_narrow_too(stage, model, extra):
    config = _config(stage=stage)
    for i, worker in enumerate(["flw_1", "flw_2"]):
        model.objects.create(**_slot(config), username=worker, aggregated_fields={"n": i}, **extra(i))
    result = AnalysisPipeline(access_token="t").get_cached_result_only(config, OPP, username="flw_2")
    assert [r.username for r in result.rows] == ["flw_2"]
