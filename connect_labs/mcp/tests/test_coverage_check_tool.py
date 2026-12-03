"""``microplans_coverage_check``: the tool reads households through the Data query path and never returns one."""

from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from connect_labs.labsdata import service
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools import coverage_check as tool
from connect_labs.microplans.coverage import read

SETTINGS = {"facilities": [{"id": "C1", "lon": 8.0, "lat": 13.5}], "catchment_k": 3, "max_dist_m": 30}
BUILDINGS = pd.DataFrame({"lon": [8.0, 8.0001, 8.0002, 8.5], "lat": [13.5, 13.5, 13.5, 13.9], "area_m2": [50.0] * 4})


class Query:
    """Answers the count, then each shard, the way the Data query path does."""

    def __init__(self, count, shards, truncated=False):
        self.count, self.shards, self.truncated, self.sqls = count, list(shards), truncated, []

    def __call__(self, caller, space, sql, max_rows=None, *, for_agent=False, shaped=True):
        self.sqls.append(sql)
        if sql.startswith("SELECT count("):
            return {"rows": [[self.count]], "truncated": False}
        return {"rows": self.shards.pop(0) if self.shards else [], "truncated": self.truncated}


@pytest.fixture
def wired():
    with (
        patch.object(tool, "_caller", lambda user: object()),
        patch.object(tool, "_space", lambda *a, **k: object()),
        patch.object(tool, "_from_canopy", lambda: False),
        patch.object(tool.read, "not_loaded", lambda space: []),
        patch.object(tool.check, "default_fetch", lambda filters: lambda lon, lat, r: BUILDINGS),
    ):
        yield


def test_it_reads_the_households_in_shards_and_returns_counts_only(wired):
    rows = [["C1", "hh1", "13.50005 8.00005 0.0 5.0", "contact_1"], ["C1", "hh2", None, "contact_1"]]
    query = Query(2, [rows])
    with patch.object(service, "query", query):
        out = tool.microplans_coverage_check(None, SETTINGS, opportunity_ids=[1])
    assert query.sqls[0].startswith("SELECT count(") and "BETWEEN '00' AND 'ff'" in query.sqls[1]
    (area,) = out["areas"]
    assert area["households"] == 2 and area["data_quality"]["no_point"] == 1
    assert area["cycles"][1]["households_visited"] == 2 and area["cycles"][1]["buildings_reached"] >= 1
    assert out["total"]["buildings"] == 3
    assert "hh1" not in str(out) and "13.50005" not in str(out)


def test_a_cut_read_is_an_error_not_a_smaller_answer(wired):
    with patch.object(service, "query", Query(5000, [[["C1", "hh", None, "c1"]]], truncated=True)):
        with pytest.raises(MCPToolError) as err:
            tool.microplans_coverage_check(None, SETTINGS, opportunity_ids=[1])
    assert err.value.code == "CAPACITY"


def test_an_empty_cache_is_an_error_not_a_campaign_with_no_households(wired):
    with patch.object(service, "query", Query(0, [])), patch.object(tool.read, "not_loaded", lambda space: [1]):
        with pytest.raises(MCPToolError) as err:
            tool.microplans_coverage_check(None, SETTINGS, opportunity_ids=[1])
    assert err.value.code == "FAILED_PRECONDITION"
    assert err.value.details == {"reason": "not_loaded", "opportunity_ids": [1]}
    assert "load_missing" in err.value.message


def test_a_partly_loaded_campaign_names_what_it_left_out(wired):
    rows = [["C1", "hh1", "13.50005 8.00005 0.0 5.0", "contact_1"]]
    with patch.object(service, "query", Query(1, [rows])), patch.object(tool.read, "not_loaded", lambda space: [2]):
        out = tool.microplans_coverage_check(None, SETTINGS, opportunity_ids=[1, 2])
    assert out["total"]["buildings"] == 3 and out["not_loaded"]["opportunity_ids"] == [2]


def test_a_loaded_campaign_with_no_households_is_an_answer(wired):
    with patch.object(service, "query", Query(0, [])):
        out = tool.microplans_coverage_check(None, SETTINGS, opportunity_ids=[1])
    assert "not_loaded" not in out


def test_not_loaded_is_every_opportunity_empty_or_short_in_the_cache():
    status = [
        {"opportunity_id": 1, "cached_visits": 5, "complete": True},
        {"opportunity_id": 2, "cached_visits": 0, "complete": True},
        {"opportunity_id": 3, "cached_visits": 4, "complete": False},
    ]
    space = SimpleNamespace(selection=SimpleNamespace(opportunities=[]))
    with patch.object(read.fields, "cache_status", lambda opps: status):
        assert read.not_loaded(space) == [2, 3]


def test_bad_settings_are_an_invalid_schema_error(wired):
    with pytest.raises(MCPToolError) as err:
        tool.microplans_coverage_check(None, {"facilities": []}, opportunity_ids=[1])
    assert err.value.code == "INVALID_SCHEMA"


def test_an_agent_labs_has_not_cleared_gets_nothing_for_production_rows(wired):
    def refuse(*a, **k):
        raise service.SensitiveDataRefused()

    with patch.object(service, "query", refuse):
        out = tool.microplans_coverage_check(None, SETTINGS, opportunity_ids=[1])
    assert out["withheld"] is True and "areas" not in out
