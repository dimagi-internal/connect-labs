"""Set, list or clear the country a person gave an opportunity whose visits carry no GPS (``PulseCountryOverride``).

    python manage.py pulse_set_country --list
    python manage.py pulse_set_country 732 ZM --note 'programme "Founders Pledge CHC Program | Zambia"' --by me@x.org
    python manage.py pulse_set_country 732 --clear

GPS always wins: the five-minute country refresh applies an override only to an opportunity none of whose visits has a
country, and it applies it on its next run (``ingest.refresh_opportunity_countries``), which this also runs now.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from connect_labs.pulse import ingest
from connect_labs.pulse.models import PulseCountryOverride, PulseOpportunity
from connect_labs.pulse.normalize import ISO3_TO_ISO2


class Command(BaseCommand):
    help = "Set, list or clear a hand-set country for an opportunity with no GPS on its visits."

    def add_arguments(self, parser):
        parser.add_argument("opportunity_id", nargs="?", type=int)
        parser.add_argument("country", nargs="?", help="ISO alpha-2, e.g. ZM")
        parser.add_argument("--note", default="", help="The evidence for the country (required to set one)")
        parser.add_argument("--by", default="", help="Who decided it")
        parser.add_argument("--clear", action="store_true")
        parser.add_argument("--list", action="store_true")

    def handle(self, *args, opportunity_id=None, country=None, note="", by="", clear=False, list=False, **options):
        if list:
            for o in PulseCountryOverride.objects.order_by("opportunity_id"):
                self.stdout.write(f"{o.opportunity_id}\t{o.country}\t{o.set_by}\t{o.note}")
            return
        if opportunity_id is None:
            raise CommandError("Give an opportunity id (or --list).")
        if clear:
            n = PulseCountryOverride.objects.filter(opportunity_id=opportunity_id).delete()[0]
            self.stdout.write(f"cleared {n}; the opportunity keeps its last country until GPS gives one")
            return
        code = (country or "").upper()
        if code not in set(ISO3_TO_ISO2.values()):
            raise CommandError(f"{country!r} is not an ISO alpha-2 country code.")
        if not note.strip():
            raise CommandError("Say why with --note: the evidence for the country.")
        if not PulseOpportunity.objects.filter(opportunity_id=opportunity_id).exists():
            raise CommandError(f"Labs knows no opportunity {opportunity_id}.")
        PulseCountryOverride.objects.update_or_create(
            opportunity_id=opportunity_id, defaults={"country": code, "note": note.strip(), "set_by": by.strip()}
        )
        ingest.refresh_opportunity_countries()
        now = PulseOpportunity.objects.get(opportunity_id=opportunity_id).country
        self.stdout.write(
            f"{opportunity_id} -> {code}; the opportunity now reads {now or '(none)'}"
            + ("" if now == code else " (its visits' GPS says otherwise, and GPS wins)")
        )
