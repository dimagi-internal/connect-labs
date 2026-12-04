"""Label a round's "how did you choose your areas" answers with the AI.

    make manage CMD="marketplace_area_choice chp-rfi-2026"
    make manage CMD="marketplace_area_choice chp-rfi-2026 --dry-run"
    make manage CMD="marketplace_area_choice chp-rfi-2026 --queue"

Reads only answers that are new or changed since they were labelled
(`marketplace.area_choice`). Runs here by default; `--queue` hands it to Celery,
as the MCP tool `marketplace_round_area_choice_classify` does.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from connect_labs.marketplace import area_choice
from connect_labs.solicitations.local_models import Solicitation


class Command(BaseCommand):
    help = 'Label a round\'s "how did you choose your areas" answers as data / need / other'

    def add_arguments(self, parser):
        parser.add_argument("slug", help="The round's slug")
        parser.add_argument("--dry-run", action="store_true", help="Say how many are waiting, label nothing")
        parser.add_argument("--queue", action="store_true", help="Run it on the Celery worker instead of here")
        parser.add_argument("--limit", type=int, default=None, help="Label at most this many")

    def handle(self, slug, dry_run=False, queue=False, limit=None, **options):
        round_ = Solicitation.objects.filter(slug=slug).first()
        if round_ is None:
            raise CommandError(f"No round with slug {slug!r}")
        if not (round_.goals or {}).get("area_choice_questions"):
            raise CommandError("This round's goals name no area_choice_questions")
        waiting = len(area_choice.stale(round_))
        self.stdout.write(f"{len(area_choice.answers(round_))} answers, {waiting} waiting for a label")
        if dry_run or not waiting:
            return
        if queue:
            area_choice.queue(round_)
            self.stdout.write(self.style.SUCCESS("Queued"))
            return
        result = area_choice.classify_round(round_, limit=limit)
        self.stdout.write(
            self.style.SUCCESS(
                f"{result['classified']} labelled, {result['failed']} failed, {result['remaining']} still waiting"
            )
        )
