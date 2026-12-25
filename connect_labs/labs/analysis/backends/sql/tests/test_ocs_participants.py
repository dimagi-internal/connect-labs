"""Open Chat Studio participant data, read live as the person who authorized the pipeline
(backends/sql/ocs_participants.py).

Every identifier, bot id and token here is made up.
"""

import json
import logging
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from canopy_sdk.testing.built_once import built_once
from django.contrib.auth import get_user_model
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql import gdrive_fetcher as gf
from connect_labs.labs.analysis.backends.sql import ocs_participants as op
from connect_labs.labs.analysis.config import AnalysisPipelineConfig, CacheStage, DataSourceConfig, FieldComputation
from connect_labs.labs.analysis.pipeline import AnalysisPipeline
from connect_labs.labs.models import UserOCSToken

BOT = "11111111-2222-4333-8444-555555555555"
OTHER_BOT = "99999999-8888-4777-8666-555555555555"
PROGRAM = 4242
PIPELINE = 77
TOKEN = "tok-made-up-AAAA"
FRESH_TOKEN = "tok-made-up-BBBB"
OCS = "https://ocs.test"

OWNER_TREE = {
    "organizations": [{"id": 1, "slug": "owner-org"}],
    "programs": [{"id": PROGRAM, "organization": "owner-org"}],
    "opportunities": [],
}
PARTNER_TREE = {"organizations": [{"id": 2, "slug": "partner"}], "programs": [], "opportunities": []}


@pytest.fixture(autouse=True)
def ocs_settings(settings):
    settings.OCS_URL = OCS
    settings.OCS_OAUTH_CLIENT_ID = "cid"
    settings.OCS_OAUTH_CLIENT_SECRET = "sec"


@built_once
def staff(db):
    user = get_user_model().objects.create_user(username="analyst", email="analyst@dimagi.com", password="p")
    UserOCSToken.objects.create(
        user=user, access_token=TOKEN, refresh_token="r-made-up", expires_at=timezone.now() + timedelta(hours=1)
    )
    return user


@pytest.fixture
def tree(monkeypatch):
    current = {"tree": OWNER_TREE}
    monkeypatch.setattr(gf, "_caller_org_tree", lambda request, token: current["tree"])
    return lambda value: current.update(tree=value)


def _participant(identifier, entries):
    return {"identifier": identifier, "data": entries}


def _entry(bot, **answers):
    return {"chatbot_id": bot, "data": answers}


class FakeOCS:
    """httpx.Client stand-in: serves pages in order, records every call."""

    def __init__(self, pages, status=200):
        self.pages = list(pages)
        self.status = status
        self.calls = []
        self.headers = None

    def __call__(self, headers=None, timeout=None):
        self.headers = headers
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, params=None):
        self.calls.append((url, params))
        response = MagicMock(status_code=self.status)
        response.json.return_value = self.pages.pop(0) if self.pages else {"results": [], "next": None}
        return response


def _stamped(user, pipeline_id=PIPELINE, bot=BOT):
    return DataSourceConfig(
        **op.authorize_ocs_participants_source(
            {"type": "ocs_participants", "experiment_id": bot}, user, pipeline_id, program_id=PROGRAM
        )
    )


# --------------------------------------------------------------------------- the read


@pytest.mark.django_db
def test_two_pages_follow_the_cursor_verbatim_and_return_rows_from_both(staff):
    nxt = f"{OCS}/api/participants?chatbot={BOT}&cursor=cD0yMDI2"
    fake = FakeOCS(
        [
            {"results": [_participant("p-001", [_entry(BOT, q1=9)])], "next": nxt},
            {"results": [_participant("p-002", [_entry(BOT, q1=4)])], "next": None},
        ]
    )
    with patch("httpx.Client", fake):
        rows = op.fetch_ocs_participants_as_visit_dicts(_stamped(staff), pipeline_id=PIPELINE)
    assert fake.calls == [(f"{OCS}/api/participants", {"chatbot": BOT}), (nxt, None)]
    assert fake.headers == {"Authorization": f"Bearer {TOKEN}"}
    assert [r["username"] for r in rows] == ["p-001", "p-002"]


@pytest.mark.django_db
def test_only_this_bots_entry_is_used_when_a_participant_talked_to_several(staff):
    fake = FakeOCS([{"results": [_participant("p-001", [_entry(OTHER_BOT, q1=0), _entry(BOT, q1=10)])], "next": None}])
    with patch("httpx.Client", fake):
        rows = op.fetch_ocs_participants_as_visit_dicts(_stamped(staff), pipeline_id=PIPELINE)
    assert rows[0]["form_json"]["row"] == {"identifier": "p-001", "data.q1": 10}


def test_keys_are_flattened_like_the_export_and_a_participant_without_this_bot_is_skipped():
    results = [
        _participant("p-001", [_entry(BOT, q1=9, q2="Helpful", interview_status="interview_complete")]),
        _participant("p-002", [_entry(OTHER_BOT, q1=3)]),
        _participant("p-003", []),
    ]
    rows = op.participants_to_visit_dicts(results, BOT, "2026-12-08T00:00:00+00:00")
    assert len(rows) == 1
    assert rows[0]["form_json"]["row"] == {
        "identifier": "p-001",
        "data.q1": 9,
        "data.q2": "Helpful",
        "data.interview_status": "interview_complete",
    }
    assert rows[0]["form_json"]["file"] == {
        "id": "ocs-live",
        "name": "ocs-participants-live",
        "modified": "2026-12-08T00:00:00+00:00",
    }
    assert rows[0]["username"] == "p-001"


# --------------------------------------------------------------------------- the stamp


@pytest.mark.django_db
def test_an_unstamped_copied_rescoped_or_retargeted_source_is_refused(staff):
    unstamped = DataSourceConfig(type="ocs_participants", experiment_id=BOT)
    with pytest.raises(op.OCSParticipantsSourceError, match="not been authorized"):
        op.fetch_ocs_participants_as_visit_dicts(unstamped, pipeline_id=PIPELINE)

    src = _stamped(staff)
    with pytest.raises(op.OCSParticipantsSourceError, match="this pipeline"):  # copied to another pipeline
        op.verify_ocs_participants_authorization(src, PIPELINE + 1, program_id=PROGRAM)
    with pytest.raises(op.OCSParticipantsSourceError, match="program 4243"):  # another scope
        op.verify_ocs_participants_authorization(src, PIPELINE, program_id=PROGRAM + 1)
    relabelled = DataSourceConfig(
        type="ocs_participants",
        experiment_id=BOT,
        authorization={**src.authorization, "program_id": PROGRAM + 1},
    )
    with pytest.raises(op.OCSParticipantsSourceError):  # the stamp's own program edited
        op.verify_ocs_participants_authorization(relabelled, PIPELINE, program_id=PROGRAM + 1)
    retargeted = DataSourceConfig(type="ocs_participants", experiment_id=OTHER_BOT, authorization=src.authorization)
    with pytest.raises(op.OCSParticipantsSourceError, match="changed after"):  # another chatbot
        op.verify_ocs_participants_authorization(retargeted, PIPELINE, program_id=PROGRAM)
    swapped = DataSourceConfig(
        type="ocs_participants",
        experiment_id=BOT,
        authorization={**src.authorization, "authorized_user_id": staff.pk + 1},
    )
    with pytest.raises(op.OCSParticipantsSourceError, match="changed after"):  # another person's login
        op.verify_ocs_participants_authorization(swapped, PIPELINE, program_id=PROGRAM)


@pytest.mark.django_db
def test_saving_needs_dimagi_staff_with_a_connected_ocs_login_on_a_program_pipeline(staff):
    source = {"type": "ocs_participants", "experiment_id": BOT}
    partner = get_user_model().objects.create_user(username="partner", email="someone@partner.org", password="p")
    with pytest.raises(op.OCSParticipantsSourceError, match="only Dimagi staff"):
        op.authorize_ocs_participants_source(source, partner, PIPELINE, program_id=PROGRAM)

    unconnected = get_user_model().objects.create_user(username="nologin", email="nologin@dimagi.com", password="p")
    with pytest.raises(op.OCSParticipantsSourceError, match="/labs/ocs/initiate/"):
        op.authorize_ocs_participants_source(source, unconnected, PIPELINE, program_id=PROGRAM)

    with pytest.raises(op.OCSParticipantsSourceError, match="program-owned"):
        gf.authorize_schema_drive_source({"data_source": source}, 2154, staff, pipeline_id=PIPELINE)


@pytest.mark.django_db
def test_a_resave_keeps_the_stamp_and_another_person_cannot_move_it(staff):
    schema = gf.authorize_schema_drive_source(
        {"data_source": {"type": "ocs_participants", "experiment_id": BOT}},
        None,
        staff,
        pipeline_id=PIPELINE,
        program_id=PROGRAM,
    )
    stamp = schema["data_source"]["authorization"]
    assert stamp["authorized_user_id"] == staff.pk
    other = get_user_model().objects.create_user(username="other", email="other@dimagi.com", password="p")
    UserOCSToken.objects.create(user=other, access_token="x", expires_at=timezone.now() + timedelta(hours=1))
    unstamped = {"data_source": {"type": "ocs_participants", "experiment_id": BOT}}
    again = gf.authorize_schema_drive_source(
        unstamped, None, other, previous_schema=schema, pipeline_id=PIPELINE, program_id=PROGRAM
    )
    assert again["data_source"]["authorization"] == stamp


# --------------------------------------------------------------------------- the login


@pytest.mark.django_db
def test_an_expired_token_is_refreshed_and_a_refused_refresh_says_who_must_reconnect(staff, caplog):
    src = _stamped(staff)
    UserOCSToken.objects.filter(user=staff).update(expires_at=timezone.now() - timedelta(minutes=5))
    refreshed = MagicMock(status_code=200)
    refreshed.json.return_value = {"access_token": FRESH_TOKEN, "refresh_token": "r2", "expires_in": 3600}
    fake = FakeOCS([{"results": [_participant("p-001", [_entry(BOT, q1=9)])], "next": None}])
    with patch("httpx.post", return_value=refreshed), patch("httpx.Client", fake):
        rows = op.fetch_ocs_participants_as_visit_dicts(src, pipeline_id=PIPELINE)
    assert fake.headers == {"Authorization": f"Bearer {FRESH_TOKEN}"} and len(rows) == 1

    UserOCSToken.objects.filter(user=staff).update(expires_at=timezone.now() - timedelta(minutes=5))
    caplog.set_level(logging.DEBUG)
    with patch("httpx.post", return_value=MagicMock(status_code=400, text="invalid_grant")):
        with pytest.raises(op.OCSParticipantsSourceError) as raised:
            op.fetch_ocs_participants_as_visit_dicts(src, pipeline_id=PIPELINE)
    message = str(raised.value)
    assert "analyst@dimagi.com must reconnect Open Chat Studio" in message and "/labs/ocs/initiate/" in message
    for secret in (TOKEN, FRESH_TOKEN, "r2", "r-made-up"):
        assert secret not in message
        assert secret not in caplog.text


@pytest.mark.django_db
def test_the_token_is_never_in_an_error_or_a_log_line(staff, caplog):
    caplog.set_level(logging.DEBUG)
    src = _stamped(staff)
    for status in (401, 403, 500):
        with patch("httpx.Client", FakeOCS([], status=status)):
            with pytest.raises(op.OCSParticipantsSourceError) as raised:
                op.fetch_ocs_participants_as_visit_dicts(src, pipeline_id=PIPELINE)
        assert TOKEN not in str(raised.value)
    endless = FakeOCS([{"results": [], "next": f"{OCS}/api/participants?cursor=x"}] * (op.MAX_PAGES + 1))
    with patch("httpx.Client", endless):
        with pytest.raises(op.OCSParticipantsSourceError, match="more than 50 pages") as raised:
            op.fetch_ocs_participants_as_visit_dicts(src, pipeline_id=PIPELINE)
    assert TOKEN not in str(raised.value)
    assert TOKEN not in caplog.text


# --------------------------------------------------------------------------- saving and reading


def test_a_schema_with_type_ocs_participants_passes_validation():
    DataSourceConfig(type="ocs_participants", experiment_id=BOT)
    AnalysisPipelineConfig(
        grouping_key="username",
        fields=[FieldComputation(name="row", path="row", aggregation="first")],
        data_source=DataSourceConfig(type="ocs_participants", experiment_id=BOT),
    )
    with pytest.raises(ValueError, match="experiment_id"):
        DataSourceConfig(type="ocs_participants")
    with pytest.raises(ValueError, match="takes no key"):
        DataSourceConfig(type="ocs_participants", experiment_id=BOT, api_key="k")
    with pytest.raises(ValueError, match="remove folder_id"):
        DataSourceConfig(type="ocs_participants", experiment_id=BOT, folder_id="abc")


@pytest.mark.django_db
def test_a_stored_schema_loads_even_where_the_server_has_an_ocs_key(staff, settings):
    """The schema loader gives ocs_sessions the server's key; this source must never get one."""
    from connect_labs.workflow.data_access import PipelineDataAccess

    settings.OCS_API_KEY = "server-key-made-up"
    stored = {
        "grouping_key": "username",
        "terminal_stage": "visit_level",
        "fields": [{"name": "row", "path": "row", "aggregation": "first"}],
        "data_source": op.authorize_ocs_participants_source(
            {"type": "ocs_participants", "experiment_id": BOT}, staff, PIPELINE, program_id=PROGRAM
        ),
    }
    config = PipelineDataAccess._schema_to_config(SimpleNamespace(), stored, PIPELINE)
    assert config.data_source.type == "ocs_participants" and config.data_source.api_key == ""
    op.verify_ocs_participants_authorization(config.data_source, PIPELINE, program_id=PROGRAM)


@pytest.mark.django_db
def test_mcp_pipeline_create_stamps_the_new_pipeline_for_its_program(staff, monkeypatch):
    from connect_labs.mcp.tools import pipelines as tools

    saved = {}

    class FakePDA:
        def __init__(self, **kw):
            saved["scope"] = kw

        def create_definition(self, name, description, schema):
            saved["created"] = schema
            return SimpleNamespace(id=PIPELINE, version=1)

        def update_definition(self, definition_id, schema):
            saved["updated"] = schema
            return SimpleNamespace(version=2)

    monkeypatch.setattr(tools, "PipelineDataAccess", FakePDA)
    monkeypatch.setattr(tools, "require_connect_token", lambda user: "connect-tok")
    schema = {
        "name": "responses_live",
        "grouping_key": "username",
        "terminal_stage": "visit_level",
        "fields": [{"name": "row", "path": "row", "aggregation": "first"}],
        "data_source": {"type": "ocs_participants", "experiment_id": BOT},
    }
    result = tools.pipeline_create(staff, name="responses_live", schema=schema, program_id=PROGRAM)
    assert result == {"pipeline_id": PIPELINE, "version": 2}
    assert "authorization" not in saved["created"]["data_source"]
    stamp = saved["updated"]["data_source"]["authorization"]
    assert (stamp["program_id"], stamp["pipeline_id"], stamp["authorized_user_id"]) == (PROGRAM, PIPELINE, staff.pk)


def _config(user, stage=CacheStage.VISIT_LEVEL):
    return AnalysisPipelineConfig(
        grouping_key="username",
        fields=[FieldComputation(name="row", path="row", aggregation="first")],
        terminal_stage=stage,
        data_source=_stamped(user),
        pipeline_id=PIPELINE,
    )


@pytest.mark.django_db
def test_read_once_for_the_program_and_a_warm_cache_is_no_permission(staff, tree):
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.workflow.data_access import program_drive_scope

    config = _config(staff)
    assert program_drive_scope(config) == PROGRAM
    assert AnalysisPipeline.data_scope(config, 2154) == -PROGRAM
    fake = FakeOCS([{"results": [_participant("p-001", [_entry(BOT, q1=9)])], "next": None}])
    with patch("httpx.Client", fake):
        events = list(AnalysisPipeline(access_token="connect-tok").stream_analysis(config, None))
    assert events[-1][0] == "result", events[-1]
    (row,) = (r.computed["row"] for r in events[-1][1].rows)
    row = json.loads(row) if isinstance(row, str) else row
    assert row == {"identifier": "p-001", "data.q1": 9}
    assert set(RawVisitCache.objects.values_list("opportunity_id", flat=True)) == {-PROGRAM}

    tree(PARTNER_TREE)
    events = list(AnalysisPipeline(access_token="connect-tok").stream_analysis(config, None))
    assert events[-1][0] == "error" and "manages program 4242" in events[-1][1]["message"]


@pytest.mark.django_db
def test_a_bot_with_no_participants_yet_is_an_answer_the_cache_only_read_finds(staff, tree):
    config = _config(staff)
    fake = FakeOCS([{"results": [], "next": None}])
    with patch("httpx.Client", fake):
        first = AnalysisPipeline(access_token="connect-tok").stream_analysis_ignore_events(config, None)
        AnalysisPipeline(access_token="connect-tok").stream_analysis_ignore_events(config, None)
    assert first.rows == [] and len(fake.calls) == 1, "an empty read was fetched again"
    cached = AnalysisPipeline(access_token="connect-tok").get_cached_result_only(config, None)
    assert cached is not None and cached.rows == []


def test_a_program_owned_participants_pipeline_has_no_opportunity_slot_in_preview_build():
    from connect_labs.workflow.preview_build import _slot_of

    record = {"schema": {"data_source": {"type": "ocs_participants", "experiment_id": BOT}}}
    assert _slot_of(PIPELINE, record) is None
