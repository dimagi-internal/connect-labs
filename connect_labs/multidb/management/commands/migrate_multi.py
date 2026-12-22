import sys
import traceback

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Call 'migrate' for each configured database"

    def add_arguments(self, parser):
        parser.add_argument("app_label", nargs="?", help="App label of an application to synchronize the state.")
        parser.add_argument(
            "migration_name",
            nargs="?",
            help=(
                "Database state will be brought to the state after that "
                'migration. Use the name "zero" to unapply all migrations.'
            ),
        )
        parser.add_argument(
            "--noinput",
            action="store_false",
            dest="interactive",
            default=True,
            help="Tells Django to NOT prompt the user for input of any kind.",
        )
        parser.add_argument(
            "--fake",
            action="store_true",
            dest="fake",
            default=False,
            help="Mark migrations as run without actually running them.",
        )

    def handle(self, app_label, migration_name, **options):
        args = []
        if app_label is not None:
            args.append(app_label)
        if migration_name is not None:
            args.append(migration_name)

        dbs_to_migrate = list(settings.DATABASES)
        print("\nThe following databases will be migrated:\n * {}\n".format("\n * ".join(dbs_to_migrate)))

        # One at a time, in order. A failure on one database does not stop the
        # others: every database is tried, and the exit code reports any failure.
        failed = False
        for db_alias in dbs_to_migrate:
            try:
                call_command("migrate", *args, **{**options, "database": db_alias})
            except Exception:
                print(f"\n======================= Error During Migration: {db_alias} =======================")
                print(traceback.format_exc())
                failed = True

        if failed:
            sys.exit(1)
