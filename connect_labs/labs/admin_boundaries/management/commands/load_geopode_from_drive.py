"""Load GeoPoDe admin boundaries from the canonical Drive folder (manifest-driven).

A thin wrapper over ``admin_boundaries.loads.load_geopode_from_drive``, which the
``data_load_run`` MCP tool also runs. The ZIPs live in a shared Drive folder; the checked-in
manifest (``admin_boundaries/fixtures/geopode_sources.json``) names each country's file and
its canonical ISO-3 (the ``GeoPoDe_DRC_...`` file lands under ``COD``). Idempotent: each load
clears that country's GeoPoDe rows first, then re-inserts.

Usage:
    python manage.py load_geopode_from_drive --iso NGA
    python manage.py load_geopode_from_drive --iso NGA,KEN
    python manage.py load_geopode_from_drive --all
    python manage.py load_geopode_from_drive --all --dry-run

Requires ``LABS_SYNTHETIC_GDRIVE_SA_KEY`` (the labs Drive service account), which the
deployed labs container has.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from connect_labs.labs.admin_boundaries import loads
from connect_labs.labs.data_loads import DataLoadError
from connect_labs.labs.data_loads.registry import recording


class Command(BaseCommand):
    help = "Load GeoPoDe admin boundaries from the canonical Drive folder (manifest-driven)."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--iso", type=str, help="ISO-3 code(s), comma-separated (e.g. NGA or NGA,KEN)")
        group.add_argument("--all", action="store_true", help="Load every country in the manifest")
        parser.add_argument("--manifest", type=str, default=str(loads.GEOPODE_MANIFEST), help="The sources manifest")
        parser.add_argument("--no-clear", action="store_true", help="Append instead of replacing the country's rows")
        parser.add_argument("--dry-run", action="store_true", help="List what would load without downloading")

    def handle(self, *args, **opts):
        params = {
            "iso_codes": [s.strip().upper() for s in (opts["iso"] or "").split(",") if s.strip()] or None,
            "all_countries": bool(opts["all"]),
            "clear": not opts["no_clear"],
            "dry_run": opts["dry_run"],
        }
        try:
            with recording("load_geopode_from_drive", params):
                loads.load_geopode_from_drive(**params, manifest_path=opts["manifest"], log=self.stdout.write)
        except DataLoadError as e:
            raise CommandError(str(e)) from e
