"""Send canopy chosen weeks of labs' area usage now, rather than waiting for Monday's run."""

from __future__ import annotations

import json
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError

from connect_labs.audit_trail.context import audit_context
from connect_labs.audit_trail.models import Source
from connect_labs.ops import area_usage, canopy_report


class Command(BaseCommand):
    help = (
        "Send canopy the area manifest and one or more complete weeks of area usage "
        "(default: the last complete week). Sending a week again replaces all of it."
    )

    def add_arguments(self, parser):
        which = parser.add_mutually_exclusive_group()
        which.add_argument(
            "--week", action="append", metavar="YYYY-MM-DD", help="A week's Monday (UTC). May be given more than once."
        )
        which.add_argument("--since", metavar="YYYY-MM-DD", help="Every complete week from this Monday on.")
        parser.add_argument(
            "--dry-run", action="store_true", help="Print the counts that would be sent, and send nothing."
        )

    def handle(self, *args, week=None, since=None, dry_run=False, **options):
        weeks = self._weeks(week, since)
        if dry_run:
            for monday in weeks:
                try:
                    report = canopy_report.week_report(monday)
                except canopy_report.ViewsUnavailable as e:
                    raise CommandError(
                        f"{monday.isoformat()} would not be sent: its page views could not be read from Umami."
                    ) from e
                self.stdout.write(json.dumps(report, indent=2, default=str))
            return
        with audit_context(source=Source.SCRIPT, request_id=f"script:{uuid4().hex}", path="send_area_usage"):
            results = canopy_report.send(weeks)
        if results is None:
            raise CommandError("Nothing was sent: labs is not configured as a canopy site here.")
        for r in results:
            self.stdout.write(f"{r.what}: {'sent' if r.ok else 'NOT SENT'} ({r.detail})")
        failed = sum(not r.ok for r in results)
        if failed:
            raise CommandError(f"{failed} of {len(results)} sends failed.")

    def _weeks(self, week, since):
        last = area_usage.last_complete_week()
        try:
            chosen = [area_usage.parse_week(w) for w in week or [since]]
        except ValueError as e:
            raise CommandError(str(e)) from e
        if max(chosen) > last:
            raise CommandError(f"Only a complete week can be sent; the last one began {last.isoformat()}.")
        if since:
            return canopy_report.recent_weeks((last - chosen[0]).days // 7 + 1)
        return chosen
