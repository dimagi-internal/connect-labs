"""Create or refresh ``labs_prod_reader``, the production read path's own Postgres login.

    python manage.py prod_reader_setup --set-login   # one-off task labs-jj-prod-read-setup
    python manage.py prod_reader_setup               # grants only (also run after every migrate)
    python manage.py prod_reader_setup --check       # report only; exit 1 if anything is off

Runs with the app's own login (it owns the tables). ``--set-login`` also gives the role LOGIN
and the password in ``LABS_PROD_READ_DB_PASSWORD``; only the setup task in
``infra/labs-prod-read.yml`` has both. Prints no secret. See ``connect_labs/labs/prod_reader.py``
and ``infra/PROD_READ.md``.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from connect_labs.labs import prod_reader


class Command(BaseCommand):
    help = "Create/refresh the labs_prod_reader role (the production read path's login)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--set-login",
            action="store_true",
            help=f"also set LOGIN and the password from ${prod_reader.PASSWORD_ENV}",
        )
        parser.add_argument("--check", action="store_true", help="only report; change nothing")

    def handle(self, *args, set_login=False, check=False, **options):
        if check:
            return self._report()
        created = prod_reader.create_role()
        self.stdout.write(f"{prod_reader.ROLE}: {'created' if created else 'exists'}")
        if set_login:
            try:
                prod_reader.set_login(prod_reader.password_from_env())
            except ValueError as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(f"{prod_reader.ROLE}: LOGIN and password set (from ${prod_reader.PASSWORD_ENV})")
        for warning in prod_reader.apply_grants():
            self.stderr.write(f"warning: {warning}")
        self.stdout.write(f"{prod_reader.ROLE}: grants applied; {len(prod_reader.denied_tables())} tables denied")
        self._report()

    def _report(self):
        problems = prod_reader.check()
        if problems:
            for p in problems:
                self.stderr.write(f"PROBLEM: {p}")
            raise CommandError(f"{prod_reader.ROLE} is not exactly the read path ({len(problems)} problem(s))")
        self.stdout.write(f"{prod_reader.ROLE}: OK (SELECT only, credential tables denied, read-only defaults)")
