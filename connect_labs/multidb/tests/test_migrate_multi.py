"""`migrate_multi` runs the deploy's migrations: every database, in order, and a non-zero exit if any fails."""

from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.management import call_command

from connect_labs.multidb.management.commands import migrate_multi


@pytest.fixture
def migrate(monkeypatch):
    databases = {"default": {}, "secondary": {}, "third": {}}
    monkeypatch.setattr(migrate_multi, "settings", SimpleNamespace(DATABASES=databases))
    migrate = mock.Mock()
    monkeypatch.setattr(migrate_multi, "call_command", migrate)
    return migrate


def migrated(migrate):
    return [call.kwargs["database"] for call in migrate.call_args_list]


def test_migrates_every_database_in_order(migrate):
    call_command("migrate_multi", "--noinput")

    assert migrated(migrate) == ["default", "secondary", "third"]
    assert all(call.args == ("migrate",) for call in migrate.call_args_list)
    assert all(call.kwargs["interactive"] is False for call in migrate.call_args_list)


def test_passes_the_app_and_migration_name_through(migrate):
    call_command("migrate_multi", "opportunity", "0092", "--fake")

    assert all(call.args == ("migrate", "opportunity", "0092") for call in migrate.call_args_list)
    assert all(call.kwargs["fake"] is True for call in migrate.call_args_list)


def test_one_failure_does_not_stop_the_others_and_exits_1(migrate, capsys):
    def fail_on_default(*args, database, **options):
        if database == "default":
            raise RuntimeError("relation already exists")

    migrate.side_effect = fail_on_default

    with pytest.raises(SystemExit) as exit_info:
        call_command("migrate_multi", "--noinput")

    assert exit_info.value.code == 1
    assert migrated(migrate) == ["default", "secondary", "third"]
    out = capsys.readouterr().out
    assert "Error During Migration: default" in out
    assert "relation already exists" in out
