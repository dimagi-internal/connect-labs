"""`person_name_key` / `person_phone_key`: match one person across forms, never reveal who."""

import pytest
from django.db import connection

from connect_labs.labs.analysis.backends.sql.query_builder import (
    _transform_to_sql,
    build_visit_extraction_query,
    generate_sql_preview,
)
from connect_labs.labs.analysis.person_keys import HIDDEN_SALT, KEY_LENGTH, _salt, person_name_key, person_phone_key

NAMES = ["Jane Doe", " jane doe ", "JANE DOE.", "Jane  Doe", "John", "", " ", "none", "NaN", "123", None]
PHONES = ["+256 700 000001", "0700000001", "700000001", "0700000002", "12", "", "none", None]


def _config(stage="visit_level", aggregation="first"):
    from connect_labs.workflow.data_access import PipelineDataAccess

    access = type("_Fake", (PipelineDataAccess,), {"__init__": lambda self: None})()
    return access._schema_to_config(
        {
            "data_source": {"type": "connect_csv"},
            "grouping_key": "username",
            "terminal_stage": stage,
            "fields": [
                {"name": "n", "path": "form.n", "aggregation": aggregation, "transform": "person_name_key"},
                {"name": "p", "path": "form.p", "aggregation": aggregation, "transform": "person_phone_key"},
            ],
        },
        definition_id=99002,
    )


def test_same_person_same_key():
    assert person_name_key("Jane Doe") == person_name_key(" JANE doe. ")
    assert person_phone_key("+256 700 000001") == person_phone_key("0700000001") == person_phone_key(700000001)


def test_different_people_and_kinds_differ():
    assert person_name_key("Jane Doe") != person_name_key("John")
    assert person_phone_key("0700000001") != person_phone_key("0700000002")


@pytest.mark.parametrize("value", ["", " ", "none", "NaN", "123", None])
def test_no_name_has_no_key(value):
    assert person_name_key(value) is None


@pytest.mark.parametrize("value", ["", "none", None])
def test_no_phone_has_no_key(value):
    assert person_phone_key(value) is None


def test_key_depends_on_the_secret(settings):
    before = person_phone_key("0700000001")
    settings.SECRET_KEY = "another secret"
    assert person_phone_key("0700000001") != before


@pytest.mark.django_db
@pytest.mark.parametrize("index, values, python", [(0, NAMES, person_name_key), (1, PHONES, person_phone_key)])
def test_sql_gives_the_same_key_as_python(index, values, python):
    sql = _transform_to_sql(_config().fields[index], "v")
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT v, {sql} FROM unnest(%s::text[]) AS t(v)", [values])
        rows = cursor.fetchall()
    assert len(rows) == len(values)
    for value, key in rows:
        assert key == python(value), value
        assert key is None or len(key) == KEY_LENGTH


@pytest.mark.django_db
def test_extraction_returns_keys_and_never_the_values():
    from datetime import timedelta

    from django.utils import timezone

    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

    config = _config()
    RawVisitCache.objects.create(
        opportunity_id=99002,
        pipeline_id=config.raw_slot_id,
        visit_count=1,
        expires_at=timezone.now() + timedelta(hours=1),
        visit_id=1,
        username="w",
        form_json={"form": {"n": "Jane Doe", "p": "0700000001"}},
    )
    with connection.cursor() as cursor:
        sql, _ = build_visit_extraction_query(config, 99002)
        cursor.execute(sql)
        row = dict(zip([c[0] for c in cursor.description], cursor.fetchone()))
    assert row["n"] == person_name_key("Jane Doe")
    assert row["p"] == person_phone_key("0700000001")
    assert "Jane" not in str(row) and "0700000001" not in str(row)


@pytest.mark.parametrize("stage", ["visit_level", "aggregated"])
def test_preview_never_shows_the_salt(stage):
    config = _config(stage)
    assert _salt() in build_visit_extraction_query(config, 99002)[0]
    preview = str(generate_sql_preview(config, 99002))
    assert HIDDEN_SALT in preview and _salt() not in preview
