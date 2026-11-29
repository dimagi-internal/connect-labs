"""``labs_prod_reader``: what the production read path's own login can do, pinned at the database.

The DB test logs in AS the role over a real connection and tries what a careless or hostile
snippet would: a write (even after asking for a read-write transaction), DDL, a credential
table. Each must be refused by Postgres with "permission denied" -- not merely by a read-only
transaction, which the session could switch off.

The password is a fixed test value, not a secret (the role is cluster-wide).
"""

import psycopg2
import pytest
from django.apps import apps
from django.db import connection
from psycopg2 import errors, sql

from connect_labs.labs import prod_reader
from connect_labs.utils.encrypted_fields import EncryptedTextField

TEST_PASSWORD = "labs-prod-reader-test-only-0123456789abcdef"


# ── the deny list keeps up with the models ────────────────────────────────

#: Fields whose names look like a credential but whose value is not one, each with why.
NOT_A_CREDENTIAL = {
    "users.User.password": "a Django password HASH (labs users sign in with OAuth)",
    "users.UserCredential.credential_type": "a label, not a credential",
    "mcp.AgentTokenRequest.sealed_token": "sealed to the requesting runner's key; useless to anyone else",
    "oauth2_provider.Application.hash_client_secret": "a flag",
    "connect_web.PoolWorker.access_token_expires_at": "a timestamp",
    "marketplace.OrgInvite.token_hint": "the last characters of a hashed token, for display",
    "supply_chain.UpdateLink.token_hint": "the last characters of a hashed token, for display",
    "canopy_host.SeenJti.key": "the id of a JWT already used (replay protection), not the JWT",
    "labsdata.DictionaryEntry.key": "a form path",
    "pulse.PulseScalar.key": "the name of a figure",
    "workers.WorkerSnapshot.key": "the id of a synced row",
}


def _is_safe_by_kind(field) -> bool:
    name = field.name.lower()
    return (
        isinstance(field, EncryptedTextField)
        or name.endswith(("_hash", "_checksum"))
        or field.is_relation  # a foreign key TO a credential row; that row's table decides
        or field.get_internal_type() in ("BooleanField", "DateTimeField", "DateField", "UUIDField")
    )


def test_every_credential_looking_field_is_decided():
    """A new model field named like a credential must be encrypted, hashed, denied to the reader,
    or listed in NOT_A_CREDENTIAL with a reason. Otherwise the reader would SELECT it in clear."""
    denied = set(prod_reader.DENIED_MODELS)
    undecided = []
    for model in apps.get_models():
        label = model._meta.label
        concrete = model._meta.concrete_model._meta.label
        if label in denied or concrete in denied:
            continue
        for field in model._meta.concrete_fields:
            if not prod_reader.CREDENTIAL_FIELD.search(field.name):
                continue
            if _is_safe_by_kind(field) or f"{label}.{field.name}" in NOT_A_CREDENTIAL:
                continue
            undecided.append(f"{label}.{field.name} ({type(field).__name__}, table {model._meta.db_table})")
    assert not undecided, (
        "These fields look like credentials and labs_prod_reader could read them in clear. "
        "Encrypt them (EncryptedTextField), store a hash, add the model to "
        "prod_reader.DENIED_MODELS, or add the field to NOT_A_CREDENTIAL with why:\n  " + "\n  ".join(undecided)
    )


def test_denied_models_all_exist():
    for label in prod_reader.DENIED_MODELS:
        apps.get_model(label)  # LookupError names a stale entry


def test_denied_tables_include_sessions_and_tokens():
    tables = prod_reader.denied_tables()
    for t in ("django_session", "authtoken_token", "oauth2_provider_accesstoken", "opportunity_hqapikey"):
        assert t in tables


# ── what the login can do, at the database ────────────────────────────────


def _reader():
    params = connection.get_connection_params()
    return psycopg2.connect(
        dbname=params.get("database") or params.get("dbname"),
        host=params.get("host") or None,
        port=params.get("port") or None,
        user=prod_reader.ROLE,
        password=TEST_PASSWORD,
    )


def settings_has_keys() -> bool:
    from django.conf import settings

    return bool(settings.LABS_FIELD_ENCRYPTION_KEYS)


def _drop_role():
    with connection.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [prod_reader.ROLE])
        if cur.fetchone() is None:
            return
        cur.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(prod_reader.ROLE)))
        try:
            cur.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(prod_reader.ROLE)))
        except psycopg2.Error:  # still granted in another test database; harmless there
            pass


@pytest.mark.django_db(transaction=True)
def test_reader_can_select_and_nothing_else():
    try:
        prod_reader.create_role()
        prod_reader.set_login(TEST_PASSWORD)
        assert prod_reader.apply_grants() == []
        assert prod_reader.check() == []

        reader = _reader()
        try:
            reader.autocommit = True
            with reader.cursor() as cur:
                cur.execute("SELECT current_user, current_setting('default_transaction_read_only')")
                assert cur.fetchone() == (prod_reader.ROLE, "on")
                cur.execute("SELECT current_setting('statement_timeout')")
                assert cur.fetchone()[0] == "2min"

                # Reads work, on any app table.
                cur.execute("SELECT count(*) FROM users_user")
                assert cur.fetchone()[0] >= 0

                # A write is refused by PRIVILEGE, even in a read-write transaction.
                cur.execute("SET default_transaction_read_only = off")
                for statement in (
                    "INSERT INTO django_migrations (app, name, applied) VALUES ('x', 'y', now())",
                    "UPDATE django_migrations SET name = name",
                    "DELETE FROM django_migrations",
                    "TRUNCATE django_migrations",
                ):
                    with pytest.raises(errors.InsufficientPrivilege):
                        cur.execute(statement)

                # No DDL.
                with pytest.raises(errors.InsufficientPrivilege):
                    cur.execute("CREATE TABLE public.prod_reader_was_here (id int)")
                with pytest.raises(errors.InsufficientPrivilege):
                    cur.execute("ALTER TABLE django_migrations ADD COLUMN x int")

                # Credential tables are not readable at all.
                for table in ("django_session", "authtoken_token", "oauth2_provider_accesstoken"):
                    with pytest.raises(errors.InsufficientPrivilege):
                        cur.execute(sql.SQL("SELECT * FROM {} LIMIT 1").format(sql.Identifier(table)))

                # It cannot become another role.
                with pytest.raises(psycopg2.Error):
                    cur.execute("SET ROLE postgres")

            # The runbook's verification, as the read task runs it.
            lines = prod_reader.probe(reader)
            assert lines[0].startswith(f"login: {prod_reader.ROLE} (")  # read-only was switched off above
            for label in ("INSERT", "UPDATE", "DELETE", "CREATE TABLE", "SELECT django_session"):
                assert any(ln.startswith(f"{label}: refused by privilege") for ln in lines), lines
            assert not any("UNEXPECTED" in ln for ln in lines), lines
            assert any(ln.startswith("decrypt: refused") for ln in lines) or settings_has_keys()
        finally:
            reader.close()

        # As any other login it refuses to try the writes at all.
        assert prod_reader.probe(connection.get_new_connection(connection.get_connection_params()))[0].startswith(
            "REFUSED"
        )

        # A table a later migration creates is readable through the default privileges.
        with connection.cursor() as cur:
            cur.execute("CREATE TABLE prod_reader_future (id int)")
        try:
            reader = _reader()
            try:
                with reader.cursor() as cur:
                    cur.execute("SELECT count(*) FROM prod_reader_future")
                    assert cur.fetchone() == (0,)
            finally:
                reader.close()
        finally:
            with connection.cursor() as cur:
                cur.execute("DROP TABLE prod_reader_future")

        # check() names a stray grant, and re-applying (what every migrate does) removes it.
        # In this same test, not its own: the role is cluster-wide and xdist workers run tests
        # of one file at the same time.
        with connection.cursor() as cur:
            cur.execute(sql.SQL("GRANT INSERT ON django_migrations TO {}").format(sql.Identifier(prod_reader.ROLE)))
            cur.execute(sql.SQL("GRANT SELECT ON django_session TO {}").format(sql.Identifier(prod_reader.ROLE)))
        problems = prod_reader.check()
        assert any("can write" in p and "django_migrations" in p for p in problems)
        assert any("credential" in p and "django_session" in p for p in problems)
        prod_reader.refresh_after_migrate(using="default")
        assert prod_reader.check() == []
    finally:
        _drop_role()


@pytest.mark.django_db
def test_post_migrate_refresh_is_a_noop_without_the_role(monkeypatch, caplog):
    # A name no test creates, so this never races the role the test above makes.
    monkeypatch.setattr(prod_reader, "ROLE", "labs_prod_reader_absent")
    prod_reader.refresh_after_migrate(using="default")
    assert "re-applied" not in caplog.text and "could not" not in caplog.text
