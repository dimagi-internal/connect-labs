"""Reconcile the core's visits with Connect now (normally nightly on beat).

python manage.py warehouse_reconcile --max-seconds 600          # oldest-reconciled first
python manage.py warehouse_reconcile --opp 765 --opp 411        # named opportunities
python manage.py warehouse_reconcile --status                   # last run's result
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Apply Connect's status changes and deletions to the core's visits (connect_labs/warehouse/reconcile.py)."

    def add_arguments(self, parser):
        parser.add_argument("--opp", type=int, action="append", dest="opps", help="Opportunity id (repeatable)")
        parser.add_argument("--max-seconds", type=int, default=None)
        parser.add_argument("--page-pause", type=float, default=0.0)
        parser.add_argument("--status", action="store_true", help="Print the last run's result")

    def handle(self, *args, **opts):
        from connect_labs.pulse.client import get_client
        from connect_labs.pulse.models import PulseScalar
        from connect_labs.warehouse import reconcile

        if opts["status"]:
            row = PulseScalar.objects.filter(key=reconcile.STATUS_KEY).first()
            self.stdout.write(json.dumps(row.value if row else {}, default=str))
            return
        with get_client(timeout=300.0) as client:
            result = reconcile.run(
                client,
                max_seconds=opts["max_seconds"],
                opportunity_ids=opts["opps"],
                page_pause=opts["page_pause"],
            )
        self.stdout.write(json.dumps(result, default=str))
