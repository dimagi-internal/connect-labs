"""Attach multi-source per-ward populations to Nigeria's AdminBoundary rows (#6).

A thin wrapper over ``admin_boundaries.loads.load_ward_populations`` (what it matches on and
why is there), which the ``data_load_run`` MCP tool also runs.

Usage:
    python manage.py load_ward_populations            # ingest the bundled fixture
    python manage.py load_ward_populations --dry-run  # report match counts only
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from connect_labs.labs.admin_boundaries import loads
from connect_labs.labs.data_loads import DataLoadError
from connect_labs.labs.data_loads.registry import recording


class Command(BaseCommand):
    help = "Attach multi-source per-ward populations (extra.populations) to AdminBoundary rows."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report match counts only; no writes.")
        parser.add_argument(
            "--path", type=str, default=str(loads.WARD_POPULATIONS), help="CSV path (default: bundled fixture)."
        )

    def handle(self, *args, **opts):
        params = {"dry_run": opts["dry_run"]}
        try:
            with recording("load_ward_populations", params):
                loads.load_ward_populations(**params, path=opts["path"], log=self.stdout.write)
        except DataLoadError as e:
            raise CommandError(str(e)) from e
