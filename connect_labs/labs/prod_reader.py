"""``labs_prod_reader``: the Postgres login of the production READ path, and what it may read.

Operators and agents read production through ``run-labs-command.yml`` with ``mode: read``
(hal's ``bin/hal-labs-prod-read``). That task runs on its own task definition
(``deploy/task-definitions/read.json``, settings ``config.settings.labs_prod_read``) and logs in
as this role, so what a snippet can do to the database is what this role is granted, whatever
the snippet says:

* ``SELECT`` on every table and view in ``public`` (and, through default privileges, on every
  table the app's migrations create later), and nothing else: no INSERT/UPDATE/DELETE/
  TRUNCATE, no DDL, no ``CREATE`` on the schema. A write is "permission denied" at the table,
  not just "read-only transaction".
* ``default_transaction_read_only``, a statement timeout, an idle-in-transaction timeout and a
  connection limit on the role itself, so a session starts boxed in.
* NOT the tables that hold a usable credential in clear (``DENIED_MODELS``,
  ``DENIED_TABLES``): Django sessions (a session key is a login; the data holds OAuth tokens),
  OAuth/DRF tokens, HQ API keys, public share-link tokens, the de-identification key. Columns
  encrypted with ``EncryptedTextField`` stay readable as ciphertext: the read task has no
  ``LABS_FIELD_ENCRYPTION_KEYS``, so it cannot open them.
  ``tests/test_prod_reader.py`` fails when a model gains a credential-looking field that is
  neither encrypted, hashed, nor decided here.
* ``pg_read_all_stats`` (best effort), so ``pg_stat_activity`` / ``pg_stat_statements`` reads
  keep working: they are the first read in a connection-climb or slow-query triage.

Who applies it: ``manage.py prod_reader_setup`` with the app's own login. It creates the role
the first time (NOLOGIN), and with ``--set-login`` gives it LOGIN and the password in
``LABS_PROD_READ_DB_PASSWORD`` -- that is the one-off ``labs-jj-prod-read-setup`` task in
``infra/labs-prod-read.yml``, the only place both the app's login and the reader's password
are present. After that, every ``migrate`` re-applies the grants (``post_migrate`` in
``labs/apps.py``), so a table added later is covered by the deny list in the same deploy.
Where the role does not exist (development, tests, CI) nothing happens.

Runbook: ``infra/PROD_READ.md``.
"""

from __future__ import annotations

import logging
import os
import re

from django.apps import apps
from django.db import connection as default_connection
from psycopg2 import sql

logger = logging.getLogger(__name__)

ROLE = "labs_prod_reader"
SCHEMA = "public"
CONNECTION_LIMIT = 5
PASSWORD_ENV = "LABS_PROD_READ_DB_PASSWORD"

#: Session defaults the role starts every connection with (per database).
ROLE_SETTINGS = {
    "default_transaction_read_only": "on",
    "statement_timeout": "120s",
    "idle_in_transaction_session_timeout": "60s",
    "lock_timeout": "5s",
}

#: Models whose rows hold a usable credential in clear. Each is a decision: say why.
DENIED_MODELS = {
    "sessions.Session": "a session key is a login, and session_data carries labs' OAuth tokens",
    "authtoken.Token": "DRF API tokens, stored in clear",
    "oauth2_provider.AccessToken": "OAuth access tokens labs issued (MCP / API clients)",
    "oauth2_provider.RefreshToken": "OAuth refresh tokens labs issued",
    "oauth2_provider.Grant": "OAuth authorization codes",
    "oauth2_provider.IDToken": "OpenID ID tokens labs issued",
    "oauth2_provider.Application": "OAuth client secrets",
    "opportunity.HQApiKey": "CommCare HQ API keys, stored in clear",
    "workflow.PublicRunShare": "the token IS the public link to a shared run's report",
    "pulse.PulsePublicToken": "the token IS the public link to a Pulse page",
    "labsdata.DataDictionary": "the key behind every export's pseudonyms and date shifts",
}

#: Tables that are not models (created by raw SQL in a migration).
DENIED_TABLES = {
    "labsdata_scope_grant": "the Data page's per-statement grant tokens (labs migration 0040)",
}


def denied_tables() -> list[str]:
    """Every table name the reader must not read (models resolved to their db_table)."""
    names = set(DENIED_TABLES)
    for label in DENIED_MODELS:
        try:
            names.add(apps.get_model(label)._meta.db_table)
        except LookupError:  # an app not installed in this settings module
            continue
    return sorted(names)


def role_exists(connection=None) -> bool:
    connection = connection or default_connection
    with connection.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [ROLE])
        return cur.fetchone() is not None


def _existing(cur, tables: list[str]) -> list[str]:
    cur.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relname = ANY(%s)",
        [SCHEMA, tables],
    )
    return sorted(r[0] for r in cur.fetchall())


def create_role(connection=None) -> bool:
    """Create the role (NOLOGIN, no attributes) if it is missing. True if it was created."""
    connection = connection or default_connection
    if role_exists(connection):
        return False
    with connection.cursor() as cur:
        cur.execute(
            sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT").format(
                sql.Identifier(ROLE)
            )
        )
    return True


def set_login(password: str, connection=None) -> None:
    """Give the role LOGIN and ``password``, sent as a SCRAM verifier (never in clear)."""
    from psycopg2.extensions import encrypt_password

    if not password or len(password) < 32:
        raise ValueError(f"{PASSWORD_ENV} must be set to at least 32 characters")
    connection = connection or default_connection
    connection.ensure_connection()
    verifier = encrypt_password(password, ROLE, connection.connection, "scram-sha-256")
    with connection.cursor() as cur:
        cur.execute(
            sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(sql.Identifier(ROLE), sql.Literal(verifier))
        )


def apply_grants(connection=None) -> list[str]:
    """Make the role's privileges exactly the read path's. Idempotent. Returns warnings.

    Run as the app's own login: it owns the tables, so its default privileges are the ones
    that cover the tables later migrations create.
    """
    connection = connection or default_connection
    ident = sql.Identifier(ROLE)
    schema = sql.Identifier(SCHEMA)
    warnings: list[str] = []
    with connection.cursor() as cur:
        cur.execute("SELECT current_database()")
        database = sql.Identifier(cur.fetchone()[0])
        cur.execute(
            sql.SQL("ALTER ROLE {} NOINHERIT CONNECTION LIMIT {}").format(ident, sql.Literal(CONNECTION_LIMIT))
        )
        for name, value in ROLE_SETTINGS.items():
            cur.execute(
                sql.SQL("ALTER ROLE {} IN DATABASE {} SET {} = {}").format(
                    ident, database, sql.Identifier(name), sql.Literal(value)
                )
            )
        cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, ident))
        cur.execute(sql.SQL("REVOKE CREATE, TEMPORARY ON DATABASE {} FROM {}").format(database, ident))
        cur.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, ident))
        cur.execute(sql.SQL("REVOKE CREATE ON SCHEMA {} FROM {}").format(schema, ident))
        cur.execute(
            sql.SQL(
                "REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA {} FROM {}"
            ).format(schema, ident)
        )
        cur.execute(sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA {} FROM {}").format(schema, ident))
        cur.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(schema, ident))
        cur.execute(
            sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT SELECT ON TABLES TO {}").format(schema, ident)
        )
        for table in _existing(cur, denied_tables()):
            cur.execute(sql.SQL("REVOKE ALL ON {}.{} FROM {}").format(schema, sql.Identifier(table), ident))
        try:
            with connection.cursor() as inner, _savepoint(connection):
                # INHERIT TRUE: the role itself is NOINHERIT, so a membership grants nothing
                # unless the grant says so (Postgres 16+). SET FALSE: never SET ROLE to it.
                inner.execute(sql.SQL("GRANT pg_read_all_stats TO {} WITH INHERIT TRUE, SET FALSE").format(ident))
        except Exception as exc:  # noqa: BLE001 -- best effort; reads of pg_stat_* degrade, nothing else
            warnings.append(f"could not grant pg_read_all_stats: {str(exc).strip()}")
    return warnings


class _savepoint:
    """A savepoint when inside a transaction, so one refused GRANT does not abort the rest."""

    def __init__(self, connection):
        self.connection = connection
        self.sid = None

    def __enter__(self):
        if self.connection.in_atomic_block:
            self.sid = self.connection.savepoint()
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.sid:
            if exc_type:
                self.connection.savepoint_rollback(self.sid)
            else:
                self.connection.savepoint_commit(self.sid)
        return False


_ALLOWED_ROLE_MEMBERSHIPS = {"pg_read_all_stats"}


def check(connection=None) -> list[str]:
    """What is wrong with the role, as plain sentences (empty = it is exactly the read path)."""
    connection = connection or default_connection
    problems: list[str] = []
    with connection.cursor() as cur:
        cur.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolinherit, "
            "rolconnlimit FROM pg_roles WHERE rolname = %s",
            [ROLE],
        )
        row = cur.fetchone()
        if row is None:
            return [f"role {ROLE} does not exist"]
        names = ("SUPERUSER", "CREATEROLE", "CREATEDB", "REPLICATION", "BYPASSRLS", "INHERIT")
        problems += [f"{ROLE} has {n}" for n, on in zip(names, row[:6]) if on]
        if row[6] < 0 or row[6] > CONNECTION_LIMIT:
            problems.append(f"{ROLE} connection limit is {row[6]}, not {CONNECTION_LIMIT}")
        cur.execute(
            "SELECT g.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
            "JOIN pg_roles r ON r.oid = m.member WHERE r.rolname = %s",
            [ROLE],
        )
        extra = sorted({r[0] for r in cur.fetchall()} - _ALLOWED_ROLE_MEMBERSHIPS)
        if extra:
            problems.append(f"{ROLE} is a member of {', '.join(extra)}")
        cur.execute(
            "SELECT s.setconfig FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole "
            "JOIN pg_database d ON d.oid = s.setdatabase WHERE r.rolname = %s AND d.datname = current_database()",
            [ROLE],
        )
        got = dict(item.split("=", 1) for row in cur.fetchall() for item in (row[0] or []))
        for name, value in ROLE_SETTINGS.items():
            if got.get(name) != value:
                problems.append(f"{ROLE} {name} is {got.get(name)!r}, not {value!r}")
        cur.execute(
            "SELECT c.relname, "
            "has_table_privilege(%s, c.oid, 'INSERT') OR has_table_privilege(%s, c.oid, 'UPDATE') "
            "OR has_table_privilege(%s, c.oid, 'DELETE') OR has_table_privilege(%s, c.oid, 'TRUNCATE'), "
            "has_table_privilege(%s, c.oid, 'SELECT') "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')",
            [ROLE] * 5 + [SCHEMA],
        )
        rows = cur.fetchall()
        writable = sorted(r[0] for r in rows if r[1])
        if writable:
            problems.append(f"{ROLE} can write {len(writable)} table(s): {', '.join(writable[:10])}")
        denied = set(denied_tables())
        leaked = sorted(r[0] for r in rows if r[0] in denied and r[2])
        if leaked:
            problems.append(f"{ROLE} can read credential table(s): {', '.join(leaked)}")
        unreadable = sorted(r[0] for r in rows if r[0] not in denied and not r[2])
        if unreadable:
            problems.append(
                f"{ROLE} cannot read {len(unreadable)} table(s) (run prod_reader_setup): {', '.join(unreadable[:10])}"
            )
        cur.execute(
            "SELECT has_schema_privilege(%s, %s, 'CREATE'), has_database_privilege(%s, current_database(), 'CREATE')",
            [ROLE, SCHEMA, ROLE],
        )
        schema_create, db_create = cur.fetchone()
        if schema_create:
            problems.append(f"{ROLE} can CREATE in schema {SCHEMA}")
        if db_create:
            problems.append(f"{ROLE} can CREATE in the database")
    return problems


def refresh_after_migrate(using: str = "default", **_kwargs) -> None:
    """``post_migrate``: re-apply the grants if the role exists here. Never fails a migrate."""
    from django.db import connections

    connection = connections[using]
    if connection.vendor != "postgresql":
        return
    try:
        if not role_exists(connection):
            return
        for warning in apply_grants(connection):
            logger.warning("prod_reader: %s", warning)
        logger.info("prod_reader: grants for %s re-applied after migrate", ROLE)
    except Exception:  # noqa: BLE001 -- a migrate must never fail on the read path's grants
        logger.exception("prod_reader: could not re-apply grants for %s after migrate", ROLE)


def probe(dbapi_connection=None) -> list[str]:
    """Prove, from INSIDE the read task, what its login can and cannot do. Lines to print.

    Every attempted write runs in an explicitly READ WRITE transaction that is always rolled
    back, so what refuses it is the role's privileges, not the read-only default. Refuses to
    run as any login but the reader (as the app's login the writes would succeed).
    """
    from django.conf import settings

    from connect_labs.utils.encrypted_fields import PREFIX, EncryptedTextField, EncryptionKeyError, decrypt

    own = dbapi_connection is None
    if own:
        default_connection.ensure_connection()
        dbapi_connection = default_connection.get_new_connection(default_connection.get_connection_params())
    out: list[str] = []
    try:
        dbapi_connection.autocommit = True
        cur = dbapi_connection.cursor()
        cur.execute(
            "SELECT current_user, current_setting('default_transaction_read_only'), "
            "current_setting('statement_timeout')"
        )
        user, read_only, timeout = cur.fetchone()
        if user != ROLE:
            return [f"REFUSED: probe runs only as {ROLE}, not {user}"]
        out.append(f"login: {user} (default_transaction_read_only={read_only}, statement_timeout={timeout})")
        cur.execute("SELECT count(*) FROM django_migrations")
        out.append(f"SELECT django_migrations: ok ({cur.fetchone()[0]} rows)")
        attempts = {
            "INSERT": "INSERT INTO django_migrations (app, name, applied) VALUES ('prod_read_probe', 'x', now())",
            "UPDATE": "UPDATE django_migrations SET name = name WHERE false",
            "DELETE": "DELETE FROM django_migrations WHERE false",
            "CREATE TABLE": "CREATE TABLE public.prod_read_probe (id int)",
            "SELECT django_session": "SELECT 1 FROM django_session LIMIT 1",
        }
        for label, statement in attempts.items():
            try:
                cur.execute("BEGIN READ WRITE")
                cur.execute(statement)
                out.append(f"UNEXPECTED: {label} ran")
            except Exception as exc:  # noqa: BLE001 -- the refusal is the result
                code = getattr(exc, "pgcode", None)
                verdict = "refused by privilege" if code == "42501" else "UNEXPECTED error"
                out.append(f"{label}: {verdict} ({str(exc).strip().splitlines()[0]})")
            finally:
                cur.execute("ROLLBACK")
    finally:
        if own:
            dbapi_connection.close()

    out.append(
        "LABS_FIELD_ENCRYPTION_KEYS: "
        + ("ABSENT" if not os.environ.get("LABS_FIELD_ENCRYPTION_KEYS") else "PRESENT IN ENVIRONMENT")
        + f" (setting has {len(settings.LABS_FIELD_ENCRYPTION_KEYS)} key(s))"
    )
    try:
        decrypt(PREFIX + "gAAAAABprobe")
        out.append("UNEXPECTED: decrypt did not raise")
    except EncryptionKeyError as exc:
        out.append(f"decrypt: refused ({exc})")
    except Exception as exc:  # noqa: BLE001
        out.append(f"decrypt: failed ({type(exc).__name__})")
    # Values written before a column was encrypted are still clear text, readable here.
    checked, in_clear = 0, []
    for model in apps.get_models():
        if model._meta.db_table in denied_tables():
            continue
        for field in model._meta.concrete_fields:
            if isinstance(field, EncryptedTextField):
                with default_connection.cursor() as c:
                    c.execute(
                        sql.SQL("SELECT count(*) FROM {} WHERE {} <> '' AND {} NOT LIKE %s").format(
                            sql.Identifier(model._meta.db_table),
                            sql.Identifier(field.column),
                            sql.Identifier(field.column),
                        ),
                        [PREFIX + "%"],
                    )
                    clear = c.fetchone()[0]
                checked += 1
                if clear:
                    in_clear.append(f"{model._meta.label}.{field.name}={clear}")
    out.append(
        f"encrypted columns: {checked} checked; values stored in clear (readable here): "
        + (", ".join(in_clear) if in_clear else "none")
    )
    out.append(f"cache backend: {settings.CACHES['default']['BACKEND']}")
    return out


#: Field names that look like a credential (see tests/test_prod_reader.py).
CREDENTIAL_FIELD = re.compile(r"(token|secret|password|api_?key|session_data|client_secret|private_key|^key$)", re.I)


def password_from_env() -> str:
    return os.environ.get(PASSWORD_ENV, "")
