"""Drive the Connect Web worker journey on the server and fail unless every step passes.

    manage.py connect_web_journey_check                       # "ACE Test 4", nothing submitted
    manage.py connect_web_journey_check --worker "ACE Test 4" --opportunity <uuid or id> --json
    manage.py connect_web_journey_check --submit              # only on CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY

Signs the pool worker in, lists its opportunities, reads one's progress, opens the learn and (once
claimed) the deliver app in Formplayer, walks to a form and answers a question -- through the same
service and form-engine code the pages use (`connect_web/journey.py`). Without ``--submit`` nothing
reaches HQ or Connect. Prints a step table (or ``--json``); exits non-zero unless the run passed
(a run skipped because someone else holds the worker exits 2). Never prints a token.
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from connect_labs.connect_web import journey
from connect_labs.connect_web.errors import ConnectWebError


class Command(BaseCommand):
    help = "Drive the Connect Web worker journey (sign in, list, open the player, answer); fail on any step."

    def add_arguments(self, parser):
        parser.add_argument("--worker", help="Pool worker name or id (default: CONNECT_WEB_JOURNEY_WORKER)")
        parser.add_argument("--opportunity", help="Connect opportunity uuid or id (default: the first claimed one)")
        parser.add_argument(
            "--submit",
            action="store_true",
            help="Also submit a form and wait for Connect's progress (only on CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY)",
        )
        parser.add_argument(
            "--take-over",
            action="store_true",
            help="Take the worker over from an idle holder (their checkout is restored afterwards)",
        )
        parser.add_argument("--record", action="store_true", help="Record the run (shown on the worker picker)")
        parser.add_argument("--json", action="store_true", help="Print the result as JSON")

    def handle(self, *args, **options):
        try:
            result = journey.run(
                worker=options.get("worker"),
                opportunity=options.get("opportunity"),
                submit=bool(options.get("submit")),
                take_over=bool(options.get("take_over")),
            )
        except ConnectWebError as exc:
            raise CommandError(str(exc)) from None
        if options.get("record"):
            journey.record(result, trigger="command")
        if options.get("json"):
            self.stdout.write(json.dumps(result.to_dict(), indent=2))
        else:
            self.stdout.write(journey.format_table(result))
        if result.status == "skipped":
            raise CommandError(f"journey check skipped: {result.summary}", returncode=2)
        if not result.ok:
            raise CommandError(f"journey check failed: {result.summary}")
