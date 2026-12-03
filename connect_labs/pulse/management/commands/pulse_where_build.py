"""Rebuild the where-we-work payload now (normally nightly on beat).

python manage.py pulse_where_build
"""

from __future__ import annotations

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Place Pulse delivery in admin areas and store the where-we-work payload."

    def handle(self, *args, **options):
        from connect_labs.pulse import where

        summary = where.build()
        self.stdout.write(self.style.SUCCESS(f"where-we-work built: {summary}"))
