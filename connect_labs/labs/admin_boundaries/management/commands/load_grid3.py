"""Load GRID3's boundary layers at their latest release; earlier releases are kept as history.

The layers and why each is (or is not) here: ``connect_labs/labs/admin_boundaries/grid3.py``.
After loading a level 3, run ``link_level3_parents --iso <ISO>`` so the picker can drill into it.

Usage:
    python manage.py load_grid3 --list
    python manage.py load_grid3 --all
    python manage.py load_grid3 nga-wards cod-health-areas
    python manage.py load_grid3 nga-wards --dry-run
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from connect_labs.labs.admin_boundaries import grid3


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
        keys = list(grid3.DATASETS) if opts["all"] else opts["datasets"]
        unknown = [k for k in keys if k not in grid3.DATASETS]
        if unknown or not keys:
            raise CommandError(f"name datasets or --all; unknown: {unknown}")
        for key in keys:
            self.stdout.write(json.dumps(grid3.load(grid3.DATASETS[key], dry_run=opts["dry_run"])))
