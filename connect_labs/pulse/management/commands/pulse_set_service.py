"""Set, list or clear a delivery type a person gave an opportunity where Connect's is wrong (``PulseServiceOverride``).

    python manage.py pulse_set_service --list
    python manage.py pulse_set_service 263 chc --note "a Child Health Campaign recorded as non-managed" --by me@x.org
    python manage.py pulse_set_service 263 --clear

It wins over Connect's programme type on every refresh, and applies now (``ingest.reclassify_opportunities`` then
``resync_service_slugs``, which copies the type onto the opportunity's visits and works).
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from connect_labs.pulse import ingest
from connect_labs.pulse.models import PulseOpportunity, PulseServiceOverride


class Command(BaseCommand):
    help = "Set, list or clear a hand-set delivery type for an opportunity."

    def add_arguments(self, parser):
        parser.add_argument("opportunity_id", nargs="?", type=int)
        parser.add_argument("service", nargs="?", help="A Pulse delivery type, e.g. chc, mbw, kmc")
        parser.add_argument("--note", default="", help="The evidence for the type (required to set one)")
        parser.add_argument("--by", default="", help="Who decided it")
        parser.add_argument("--clear", action="store_true")
        parser.add_argument("--list", action="store_true")

    def handle(self, *args, opportunity_id=None, service=None, note="", by="", clear=False, list=False, **options):
        if list:
            for o in PulseServiceOverride.objects.order_by("opportunity_id"):
                self.stdout.write(f"{o.opportunity_id}\t{o.service_slug}\t{o.set_by}\t{o.note}")
            return
        if opportunity_id is None:
            raise CommandError("Give an opportunity id (or --list).")
        if clear:
            n = PulseServiceOverride.objects.filter(opportunity_id=opportunity_id).delete()[0]
            ingest.reclassify_opportunities()
            ingest.resync_service_slugs()
            self.stdout.write(f"cleared {n}; the opportunity takes Connect's type again on the next refresh")
            return
        slug = (service or "").strip().lower()
        known = set(PulseOpportunity.objects.exclude(service_slug="").values_list("service_slug", flat=True))
        if slug not in known:
            raise CommandError(f"{service!r} is not a delivery type Labs uses (known: {', '.join(sorted(known))}).")
        if not note.strip():
            raise CommandError("Say why with --note: the evidence for the type.")
        if not PulseOpportunity.objects.filter(opportunity_id=opportunity_id).exists():
            raise CommandError(f"Labs knows no opportunity {opportunity_id}.")
        PulseServiceOverride.objects.update_or_create(
            opportunity_id=opportunity_id, defaults={"service_slug": slug, "note": note.strip(), "set_by": by.strip()}
        )
        ingest.reclassify_opportunities()
        ingest.resync_service_slugs()
        now = PulseOpportunity.objects.get(opportunity_id=opportunity_id).service_slug
        self.stdout.write(f"{opportunity_id} -> {now}")
