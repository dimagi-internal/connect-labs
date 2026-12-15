"""Would ``sslmode=verify-full`` work against each configured database? (config/db_tls.py)

Prints one ``DB_TLS_PROBE alias=... ok=...`` line per database: grep CloudWatch for it.
Exits 1 when any probe fails, unless ``--no-fail`` (what ``docker/start`` passes, so a failed
probe reports and never stops the boot).
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from config.db_tls import probe


class Command(BaseCommand):
    help = "Probe every Postgres database with sslmode=verify-full and the RDS CA bundle."

    def add_arguments(self, parser):
        parser.add_argument("--no-fail", action="store_true", help="Always exit 0 (boot-time use).")
        parser.add_argument("--sslmode", default="verify-full")

    def handle(self, *args, no_fail=False, sslmode="verify-full", **options):
        failed = False
        for alias, db in settings.DATABASES.items():
            engine = db.get("ENGINE", "")
            if "postgres" not in engine and "postgis" not in engine:
                continue
            result = probe(alias, sslmode=sslmode)
            self.stdout.write(result.line())
            failed = failed or not result.ok
        if failed and not no_fail:
            raise SystemExit(1)
