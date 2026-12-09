"""Report boundary layers with a newer release than Labs holds (normally monthly on beat).

    python manage.py boundary_releases
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Check GRID3 and COD-AB for newer boundary releases than Labs holds."

    def handle(self, *args, **opts):
        from connect_labs.pulse.tasks import boundary_releases

        self.stdout.write(json.dumps(boundary_releases(), default=str))
