"""Load an OCHA COD-AB dataset from HDX as the ``hdx`` boundary source.

A thin wrapper over ``admin_boundaries.loads.load_hdx_cod`` (what COD-AB is, how a release
replaces the last, and the countries loaded so far are there), which the ``data_load_run``
MCP tool also runs.

Usage:
    python manage.py load_hdx_cod NER cod-ab-ner
    python manage.py load_hdx_cod NER cod-ab-ner --dry-run
    python manage.py load_hdx_cod UGA cod-ab-uga --only-level 3 4 --supersede-source geoboundaries
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from connect_labs.labs.admin_boundaries import loads
from connect_labs.labs.data_loads import DataLoadError
from connect_labs.labs.data_loads.registry import recording


class Command(BaseCommand):
    help = "Load an OCHA COD-AB dataset from HDX as the 'hdx' admin-boundary source."

    def add_arguments(self, parser):
        parser.add_argument("iso_code", help="ISO 3166-1 alpha-3 code, e.g. NER")
        parser.add_argument("dataset", help="HDX dataset id, e.g. cod-ab-ner")
        parser.add_argument("--dry-run", action="store_true", help="Report what would be loaded; write nothing")
        parser.add_argument(
            "--only-level",
            type=int,
            nargs="+",
            choices=loads.HDX_LEVELS,
            help="Load just these levels (the shallowest unlinked: run link_level3_parents)",
        )
        parser.add_argument(
            "--supersede-source",
            help="Retire this source's current layer at the loaded levels (kept as history), e.g. geoboundaries",
        )

    def handle(self, *args, **opts):
        params = {
            "iso_code": opts["iso_code"].upper(),
            "dataset": opts["dataset"],
            "dry_run": opts["dry_run"],
            "only_levels": opts.get("only_level"),
            "supersede_source": opts.get("supersede_source"),
        }
        try:
            with recording("load_hdx_cod", params):
                loads.load_hdx_cod(**params, log=self.stdout.write)
        except DataLoadError as e:
            raise CommandError(str(e)) from e
