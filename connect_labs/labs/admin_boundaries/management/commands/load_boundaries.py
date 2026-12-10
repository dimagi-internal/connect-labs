"""Load admin boundaries from the geoBoundaries API (CC BY 4.0).

A thin wrapper over ``admin_boundaries.loads.load_geoboundaries``, which the
``data_load_run`` MCP tool also runs (as ``load_boundaries``).

Usage:
    python manage.py load_boundaries KEN
    python manage.py load_boundaries KEN NGA UGA
    python manage.py load_boundaries KEN --levels 0 1 2
    python manage.py load_boundaries KEN --dry-run
    python manage.py load_boundaries KEN --clear
"""

from django.core.management.base import BaseCommand, CommandError

from connect_labs.labs.admin_boundaries import loads
from connect_labs.labs.data_loads import DataLoadError
from connect_labs.labs.data_loads.registry import recording


class Command(BaseCommand):
    help = "Load admin boundaries from geoBoundaries API (CC BY 4.0 license)"

    def add_arguments(self, parser):
        parser.add_argument("iso_codes", nargs="+", type=str, help="ISO 3166-1 alpha-3 country codes (e.g., KEN NGA)")
        parser.add_argument(
            "--levels",
            nargs="*",
            type=int,
            default=None,
            help=f"Admin levels to load (default: {loads.GEOBOUNDARIES_DEFAULT_LEVELS})",
        )
        parser.add_argument("--clear", action="store_true", help="Retire the countries' geoBoundaries rows first")
        parser.add_argument("--dry-run", action="store_true", help="Show what would be loaded without loading")

    def handle(self, *args, **options):
        params = {
            "iso_codes": [c.upper() for c in options["iso_codes"]],
            "levels": options["levels"],
            "clear": options["clear"],
            "dry_run": options["dry_run"],
        }
        try:
            with recording("load_boundaries", params):
                out = loads.load_geoboundaries(**params, log=self.stdout.write)
        except DataLoadError as e:
            raise CommandError(str(e)) from e
        self.stdout.write(self.style.SUCCESS(f"COMPLETE - loaded {out['total_loaded']} boundaries"))
