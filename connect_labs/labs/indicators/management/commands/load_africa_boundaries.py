"""Load ADM0 + ADM1 boundaries for every African country from geoBoundaries.

A thin wrapper over ``indicators.loads.load_africa_boundaries`` (why ADM1, and where ADM2),
which the ``data_load_run`` MCP tool also runs.

    python manage.py load_africa_boundaries
    python manage.py load_africa_boundaries --iso NGA,KEN --clear
    python manage.py load_africa_boundaries --missing-only
    python manage.py load_africa_boundaries --iso IND,PAK   # the countries beyond Africa (africa.BEYOND_AFRICA)

With no ``--iso`` it loads Africa only. The countries beyond it are loaded the
same way, from the same source, only when named.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from connect_labs.labs.data_loads import DataLoadError
from connect_labs.labs.data_loads.registry import recording
from connect_labs.labs.indicators import loads


class Command(BaseCommand):
    help = "Load ADM0 and ADM1 boundaries for African countries from geoBoundaries (CC BY 4.0)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--iso",
            help="Comma-separated ISO-3 codes; default is all of Africa (name IND,PAK for the countries beyond it)",
        )
        parser.add_argument("--clear", action="store_true", help="Delete existing rows for each country first")
        parser.add_argument(
            "--adm2",
            action="store_true",
            help="Load ADM2 as well, for the countries with ADM2-level mortality estimates",
        )
        parser.add_argument(
            "--missing-only",
            action="store_true",
            help="Skip countries that already have ADM1 boundaries loaded",
        )

    def handle(self, *args, **opts):
        params = {
            "iso_codes": [c.strip().upper() for c in (opts.get("iso") or "").split(",") if c.strip()] or None,
            "clear": bool(opts["clear"]),
            "adm2": bool(opts.get("adm2")),
            "missing_only": bool(opts["missing_only"]),
        }
        try:
            with recording("load_africa_boundaries", params):
                loads.load_africa_boundaries(**params, log=self.stdout.write)
        except DataLoadError as e:
            raise CommandError(str(e)) from e
