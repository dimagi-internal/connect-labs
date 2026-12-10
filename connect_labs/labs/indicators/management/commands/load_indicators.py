"""Ingest indicators from their sources.

A thin wrapper over ``indicators.loads.load_indicators`` (the stages live on
``loads.IndicatorLoad``; their order and reasons in ``stages.py``), which the
``data_load_run`` MCP tool also runs.

Order matters: mortality before population before births, because births are
derived from the two. Running a single stage is fine — the derive stage simply
finds fewer inputs and says so.

    python manage.py load_indicators                    # everything, all of Africa
    python manage.py load_indicators --stage mortality
    python manage.py load_indicators --iso NGA,KEN
    python manage.py load_indicators --stage population --iso NGA
    python manage.py load_indicators --stage mortality --measure nmr   # one series only
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from connect_labs.labs.data_loads import DataLoadError
from connect_labs.labs.data_loads.registry import recording
from connect_labs.labs.indicators import loads
from connect_labs.labs.indicators.models import IngestRun
from connect_labs.labs.indicators.sources import worldpop

STAGES = loads.STAGES  # the order and the reasons live in labs/indicators/stages.py


class Command(BaseCommand):
    help = "Load targeting indicators from DHS, UN IGME, WorldPop, and derivations"

    def add_arguments(self, parser):
        parser.add_argument(
            "--iso",
            help="Comma-separated ISO-3 codes; default is all of Africa (name IND,PAK for the countries beyond it)",
        )
        parser.add_argument(
            "--stage",
            choices=STAGES,
            help="Run one stage only; default runs every stage in dependency order",
        )
        parser.add_argument(
            "--workers",
            type=int,
            default=worldpop.MAX_WORKERS,
            help="Concurrent WorldPop requests; more is not faster (see worldpop.MAX_WORKERS)",
        )
        parser.add_argument("--limit", type=int, help="Cap boundaries in the population stage (for a quick trial run)")
        parser.add_argument(
            "--missing-only",
            action="store_true",
            help="Population stage: fetch only boundaries that have no population yet",
        )
        parser.add_argument(
            "--levels",
            help=(
                "Comma-separated admin levels. WorldPop defaults to 1; MAP, which has no "
                "quota to husband, defaults to every level. "
                "Level 2 is 1,518 more boundaries against a daily quota, so it is opt-in"
            ),
        )
        parser.add_argument(
            "--source",
            choices=("hapi", "worldpop"),
            help="Population stage: run just one source; default runs HAPI then WorldPop",
        )
        parser.add_argument(
            "--measure",
            choices=("u5mr", "imr", "nmr"),
            help=(
                "Mortality stage: load just this measure's NATIONAL series (DHS and "
                "IGME), so adding one does not re-fetch every other mortality source. "
                "Skips IGME's small-area model, which only runs on a full stage"
            ),
        )

    def handle(self, *args, **opts):
        try:
            levels = [int(x) for x in str(opts.get("levels") or "").split(",") if x.strip()] or None
        except ValueError as e:
            raise CommandError(f"--levels takes comma-separated integers, got {opts['levels']!r}") from e
        params = {
            "iso_codes": [c.strip().upper() for c in (opts.get("iso") or "").split(",") if c.strip()] or None,
            "stage": opts.get("stage"),
            "workers": opts.get("workers"),
            "limit": opts.get("limit"),
            "missing_only": bool(opts.get("missing_only")),
            "levels": levels,
            "source": opts.get("source"),
            "measure": opts.get("measure"),
        }
        try:
            with recording("load_indicators", params):
                out = loads.load_indicators(**params, log=self.stdout.write)
        except DataLoadError as e:
            raise CommandError(str(e)) from e
        if out.get("refused"):
            self.stdout.write(self.style.ERROR(out["refused"]))
            return
        self.stdout.write(self.style.SUCCESS("Done. Recent runs:"))
        for run in IngestRun.objects.all()[:6]:
            self.stdout.write(f"  {run}")
