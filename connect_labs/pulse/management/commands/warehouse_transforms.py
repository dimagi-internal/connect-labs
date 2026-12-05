"""Rebuild warehouse transforms from the synced core now (normally nightly on beat).

python manage.py warehouse_transforms              # all, in order
python manage.py warehouse_transforms grid         # one
python manage.py warehouse_transforms --status     # last result of each
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Rebuild the warehouse transforms (connect_labs/warehouse/transforms.py) from the core."

    def add_arguments(self, parser):
        parser.add_argument("names", nargs="*", help="Transforms to build (default: all, in order)")
        parser.add_argument("--status", action="store_true", help="Print each transform's last result")
        parser.add_argument("--list", action="store_true", help="List the registered transforms and what they read")

    def handle(self, *args, **opts):
        from connect_labs.warehouse import transforms

        if opts["list"]:
            for t in sorted(transforms.REGISTRY.values(), key=lambda t: (t.order, t.name)):
                self.stdout.write(f"{t.name}: reads {', '.join(t.reads)}")
            return
        if opts["status"]:
            self.stdout.write(json.dumps(transforms.status(), default=str))
            return
        result = {n: transforms.run(n) for n in opts["names"]} if opts["names"] else transforms.run_all()
        self.stdout.write(json.dumps(result, default=str))
