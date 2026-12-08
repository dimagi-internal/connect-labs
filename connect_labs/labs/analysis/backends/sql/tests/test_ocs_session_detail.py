"""An ocs_sessions pipeline can read a bot on another OCS team (its key from deploy
configuration, never from the schema) and, with session_detail, each session's
participant data -- where a bot that saves answers with update-user-data keeps them."""

import copy

import httpx
import pytest
from django.test import override_settings

from connect_labs.labs.analysis.backends.sql import ocs_fetcher
from connect_labs.labs.analysis.config import DataSourceConfig


def _config(schema):
    from connect_labs.workflow.data_access import PipelineDataAccess

    access = type("_Fake", (PipelineDataAccess,), {"__init__": lambda self: None})()
    return access._schema_to_config(schema, definition_id=20001)


def _schema(**source):
    return {"data_source": {"type": "ocs_sessions", "experiment_id": "bot-1", **source}, "fields": []}


# --- which key a pipeline reads with -------------------------------------------------


@override_settings(OCS_API_KEY="DEFAULT-TEAM-KEY", OCS_TEAM_API_KEYS={"survey-team": "SURVEY-TEAM-KEY"})
def test_a_named_team_reads_with_that_teams_configured_key():
    source = _config(_schema(ocs_team="survey-team")).data_source
    assert source.api_key == "SURVEY-TEAM-KEY"
    assert source.ocs_team == "survey-team"


@override_settings(OCS_API_KEY="DEFAULT-TEAM-KEY", OCS_TEAM_API_KEYS={})
def test_a_team_with_no_key_is_an_error_not_a_read_of_the_default_team():
    with pytest.raises(ValueError) as e:
        _config(_schema(ocs_team="survey-team"))
    assert "survey-team" in str(e.value)
    assert "OCS_TEAM_API_KEYS" in str(e.value)


@override_settings(OCS_API_KEY="DEFAULT-TEAM-KEY", OCS_TEAM_API_KEYS={"survey-team": "SURVEY-TEAM-KEY"})
def test_no_team_keeps_the_default_key():
    assert _config(_schema()).data_source.api_key == "DEFAULT-TEAM-KEY"


def test_an_mcp_caller_never_gets_a_team_key():
    assert ocs_fetcher.ocs_api_key_for({"ocs_team": "survey-team"}, mcp_caller=object()) == ""


@pytest.mark.parametrize(
    "source",
    [
        {"type": "connect_csv", "ocs_team": "survey-team"},
        {"type": "connect_csv", "session_detail": True},
        {"type": "ocs_sessions", "experiment_id": "bot-1", "ocs_team": "../other"},
        {"type": "ocs_sessions", "experiment_id": "bot-1", "session_detail": "yes"},
    ],
)
def test_bad_source_keys_are_refused(source):
    with pytest.raises(ValueError):
        DataSourceConfig(**source)


def test_a_labs_audits_source_is_not_disturbed_by_the_new_defaults():
    DataSourceConfig(type="labs_audits")


# --- what session_detail adds --------------------------------------------------------

LIST_PAGE = {
    "results": [
        {"id": "s-1", "participant": {"identifier": "worker-a"}, "created_at": "2026-12-01T10:00:00Z", "state": {}},
        {"id": "s-2", "participant": {"identifier": "worker-b"}, "created_at": "2026-12-02T10:00:00Z", "state": {}},
    ],
    "next": None,
}
DETAILS = {
    "s-1": {"participant_data": {"q1": "9", "interview_status": "interview_complete"}, "messages": [{}, {}, {}]},
    "s-2": {"participant_data": None, "messages": []},
}


def _fake_client(calls):
    class _Response:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    class _Client:
        def __init__(self, headers=None, timeout=None):
            pass

        def get(self, url, params=None):
            calls.append(url)
            if url.endswith("/api/sessions/"):
                return _Response(copy.deepcopy(LIST_PAGE))
            return _Response(copy.deepcopy(DETAILS[url.rstrip("/").rsplit("/", 1)[-1]]))

        def close(self):
            pass

    return _Client


@override_settings(OCS_URL="https://ocs.example")
def test_session_detail_adds_participant_data_and_message_count(monkeypatch):
    calls = []
    monkeypatch.setattr(httpx, "Client", _fake_client(calls))
    source = DataSourceConfig(type="ocs_sessions", experiment_id="bot-1", api_key="K", session_detail=True)

    rows = ocs_fetcher.fetch_ocs_sessions_as_visit_dicts(None, source)

    assert calls == [
        "https://ocs.example/api/sessions/",
        "https://ocs.example/api/sessions/s-1/",
        "https://ocs.example/api/sessions/s-2/",
    ]
    first, second = (row["form_json"]["session"] for row in rows)
    assert first["participant_data"] == {"q1": "9", "interview_status": "interview_complete"}
    assert first["message_count"] == 3
    assert second["participant_data"] == {}
    assert second["message_count"] == 0
    assert [row["username"] for row in rows] == ["worker-a", "worker-b"]


@override_settings(OCS_URL="https://ocs.example")
def test_without_session_detail_only_the_list_is_read(monkeypatch):
    calls = []
    monkeypatch.setattr(httpx, "Client", _fake_client(calls))
    source = DataSourceConfig(type="ocs_sessions", experiment_id="bot-1", api_key="K")

    rows = ocs_fetcher.fetch_ocs_sessions_as_visit_dicts(None, source)

    assert calls == ["https://ocs.example/api/sessions/"]
    assert "participant_data" not in rows[0]["form_json"]["session"]


@override_settings(OCS_API_KEY="DEFAULT-TEAM-KEY")
def test_turning_on_session_detail_does_not_reuse_a_list_only_cache():
    from connect_labs.labs.analysis.utils import get_config_hash

    plain = get_config_hash(_config(_schema()))
    assert get_config_hash(_config(_schema(session_detail=True))) != plain
    # Off is the same as never set, so existing OCS caches keep their key.
    assert get_config_hash(_config(_schema(session_detail=False))) == plain
