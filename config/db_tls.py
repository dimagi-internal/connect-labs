"""TLS to Postgres: verified against the RDS CA bundle, behind one setting.

The shared labs RDS (``labs-jj-postgres``, CA ``rds-ca-rsa2048-g1``, parameter group
``default.postgres18`` so ``rds.force_ssl=1``) already refuses unencrypted connections, but
libpq's default ``sslmode=prefer`` never checks the server certificate: anyone who can answer
on the database's address can present any certificate and read every query. ``verify-full``
checks the chain against the RDS CA bundle shipped in ``config/certs/`` and the host name
against ``DATABASE_URL``'s host.

The rollout is staged because a wrong CA or a host name the certificate does not name
(a CNAME, an IP) takes the site down at its first query:

1. ``DB_SSLMODE`` unset (the default): nothing changes.
2. ``manage.py db_tls_check`` opens one extra connection per database with ``verify-full``
   and prints ``DB_TLS_PROBE alias=... ok=...``. ``docker/start`` runs it at every boot without
   failing the boot, so a deploy reports, in CloudWatch, whether verification would work.
3. Set ``DB_SSLMODE=verify-full`` once the probe says ``ok=true``. Rollback is the same one
   setting: unset it (or ``require``) and redeploy.

``DB_SSLROOTCERT`` overrides the bundle path. A verifying mode with no bundle on disk refuses
to start rather than failing every query.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

RDS_CA_BUNDLE = Path(__file__).resolve().parent / "certs" / "rds-global-bundle.pem"
VERIFYING_MODES = frozenset({"verify-ca", "verify-full"})
KNOWN_MODES = frozenset({"disable", "allow", "prefer", "require"}) | VERIFYING_MODES


def apply_tls(databases: dict, sslmode: str, rootcert: str | Path | None = None) -> dict:
    """Put ``sslmode`` (and, when it verifies, ``sslrootcert``) on every Postgres database.

    An empty ``sslmode`` leaves ``databases`` exactly as it was, so the setting can ship off.
    The setting wins over an ``sslmode`` already in a ``DATABASE_URL`` query: it is the one
    documented switch, and rolling back must not depend on what a secret happens to hold.
    """
    sslmode = (sslmode or "").strip()
    if not sslmode:
        return databases
    if sslmode not in KNOWN_MODES:
        raise ImproperlyConfigured(f"DB_SSLMODE={sslmode!r} is not a libpq sslmode")
    rootcert = Path(rootcert or RDS_CA_BUNDLE)
    if sslmode in VERIFYING_MODES and not rootcert.is_file():
        raise ImproperlyConfigured(f"DB_SSLMODE={sslmode} needs the CA bundle at {rootcert}, which is missing")
    for db in databases.values():
        if "postgres" not in db.get("ENGINE", "") and "postgis" not in db.get("ENGINE", ""):
            continue
        options = db.setdefault("OPTIONS", {})
        options["sslmode"] = sslmode
        if sslmode in VERIFYING_MODES:
            options["sslrootcert"] = str(rootcert)
        else:
            options.pop("sslrootcert", None)
    return databases


@dataclass(frozen=True)
class ProbeResult:
    alias: str
    ok: bool
    detail: str
    configured_sslmode: str

    def line(self) -> str:
        return (
            f"DB_TLS_PROBE alias={self.alias} ok={'true' if self.ok else 'false'} "
            f"configured_sslmode={self.configured_sslmode or 'unset'} detail={self.detail}"
        )


def probe(alias: str = "default", sslmode: str = "verify-full", rootcert: str | Path | None = None) -> ProbeResult:
    """Open ONE fresh connection to ``alias`` with ``sslmode`` and report what was negotiated.

    Uses the alias's own backend class and settings (driver-agnostic: psycopg2 or psycopg 3),
    without its pool, so it never touches the process's real connections. Never raises.
    """
    from django.db import connections  # noqa: PLC0415 — settings must be loaded first

    base = connections[alias]
    configured = str(base.settings_dict.get("OPTIONS", {}).get("sslmode", ""))
    settings_dict = copy.deepcopy(base.settings_dict)
    options = {k: v for k, v in settings_dict.get("OPTIONS", {}).items() if k != "pool"}
    options["sslmode"] = sslmode
    options["sslrootcert"] = str(rootcert or RDS_CA_BUNDLE)
    options.setdefault("connect_timeout", 5)
    settings_dict["OPTIONS"] = options
    settings_dict["CONN_MAX_AGE"] = 0
    wrapper = base.__class__(settings_dict, alias)
    try:
        with wrapper.cursor() as cursor:
            cursor.execute("SELECT version, cipher FROM pg_stat_ssl WHERE pid = pg_backend_pid()")
            row = cursor.fetchone()
        detail = f"{row[0]}/{row[1]}" if row else "connected (no pg_stat_ssl row)"
        return ProbeResult(alias, True, detail, configured)
    except Exception as exc:  # noqa: BLE001 — a probe reports every failure, it never raises
        first_line = (str(exc).strip().splitlines() or [""])[0]
        return ProbeResult(alias, False, f"{type(exc).__name__}: {first_line}", configured)
    finally:
        try:
            wrapper.close()
        except Exception:  # noqa: BLE001, S110
            pass
