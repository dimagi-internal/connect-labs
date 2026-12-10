"""Load GRID3's boundary layers at their latest release; earlier releases are kept as history.

A thin wrapper over ``admin_boundaries.loads.load_grid3``, which the ``data_load_run`` MCP
tool also runs. The layers and why each is (or is not) here:
``connect_labs/labs/admin_boundaries/grid3.py``. After loading a level 3, run
``link_level3_parents --iso <ISO>`` so the picker can drill into it.

Usage:
    python manage.py load_grid3 --list
    python manage.py load_grid3 --all
    python manage.py load_grid3 nga-wards cod-health-areas
    python manage.py load_grid3 nga-wards --dry-run
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from connect_labs.labs.admin_boundaries import grid3, loads
from connect_labs.labs.data_loads import DataLoadError
from connect_labs.labs.data_loads.registry import recording


class Command(BaseCommand):
    help = "Load GRID3 boundary layers at their latest release (earlier releases kept as history)."

    def add_arguments(self, parser):
        parser.add_argument("datasets", nargs="*", help=f"Any of: {', '.join(grid3.DATASETS)}")
        parser.add_argument("--all", action="store_true", help="Every GRID3 boundary layer")
        parser.add_argument("--list", action="store_true", help="List the layers and exit")
        parser.add_argument("--dry-run", action="store_true", help="Fetch and count; write nothing")

    def handle(self, *args, **opts):
        if opts["list"]:
            for ds in grid3.DATASETS.values():
                self.stdout.write(f"{ds.key}: {ds.iso} level {ds.level}, {ds.service} {ds.version or '(dated)'}")
            return
        params = {"datasets": list(opts["datasets"]) or None, "all_datasets": opts["all"], "dry_run": opts["dry_run"]}
        try:
            with recording("load_grid3", params):
                loads.load_grid3(**params, log=self.stdout.write)
        except DataLoadError as e:
            raise CommandError(str(e)) from e
