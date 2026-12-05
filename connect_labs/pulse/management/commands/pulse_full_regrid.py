"""Request, inspect or run a full regrid (pulse/regrid.py).

python manage.py pulse_full_regrid --request            # at the next 00:30 UTC run
python manage.py pulse_full_regrid --status
python manage.py pulse_full_regrid --coverage           # read-only check
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Request (or inspect) a rebuild of the Pulse grid from every visit row."

    def add_arguments(self, parser):
        parser.add_argument("--request", action="store_true", help="Run at the next nightly slot (00:30 UTC)")
        parser.add_argument("--by", default="", help="Who asked, recorded on the request")
        parser.add_argument("--status", action="store_true", help="Print the current request/run state")
        parser.add_argument("--cancel", action="store_true", help="Withdraw a request; the nightly fold resumes")
        parser.add_argument("--coverage", action="store_true", help="How much of the grid the visit rows cover")
        parser.add_argument(
            "--rebuild-now",
            action="store_true",
            help="Rebuild the grid now, without walking (cursors must be complete)",
        )

    def handle(self, *args, **opts):
        from connect_labs.pulse import regrid

        if opts["request"]:
            self.stdout.write(json.dumps(regrid.request(by=opts["by"]), default=str))
        if opts["cancel"]:
            self.stdout.write(json.dumps(regrid.cancel(by=opts["by"]), default=str))
        if opts["coverage"]:
            self.stdout.write(json.dumps(regrid.coverage()))
        if opts["rebuild_now"]:
            self.stdout.write(json.dumps(regrid.rebuild_now(), default=str))
        if opts["status"] or not (opts["request"] or opts["coverage"] or opts["rebuild_now"] or opts["cancel"]):
            self.stdout.write(json.dumps(regrid.status(), default=str))
