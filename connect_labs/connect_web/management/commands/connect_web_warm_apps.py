"""Pre-install app builds in Formplayer's shared build cache (formplayer/README.md, patch 0010).

    manage.py connect_web_warm_apps                         # every app workers' lists showed lately
    manage.py connect_web_warm_apps --domain D --app-id A   # one app (Connect's cc_app_id): its released build
    manage.py connect_web_warm_apps --domain D --build-id B # one exact build
    [--hq https://eu.commcarehq.org]                        # the app's HQ server (default CONNECT_WEB_DEFAULT_HQ_URL)

Run it where the web tier runs (run-labs-command.yml): it calls CONNECT_WEB_FORMPLAYER_URL. It
prints one line per app: the build, Formplayer's answer (``built`` = installed now, ``exists`` =
already there) and how long Formplayer took. A Formplayer without the endpoint says ``unsupported``.
"""

from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from connect_labs.connect_web import cache as lcache
from connect_labs.connect_web import formplayer, hq, tasks
from connect_labs.connect_web.errors import ConnectWebError


class Command(BaseCommand):
    help = "Ask Formplayer to install app builds into its shared build cache before workers open them."

    def add_arguments(self, parser):
        parser.add_argument("--domain")
        parser.add_argument("--app-id", help="Connect's cc_app_id (the master app); its released build is warmed")
        parser.add_argument("--build-id", help="An exact build id")
        parser.add_argument("--hq", dest="hq_url", help="The app's HQ server, e.g. https://eu.commcarehq.org")
        parser.add_argument("--limit", type=int, default=tasks.MAX_BEAT_APPS)

    def handle(self, *args, domain=None, app_id=None, build_id=None, hq_url=None, limit=None, **options):
        if not formplayer.is_configured():
            raise CommandError("CONNECT_WEB_FORMPLAYER_URL / CONNECT_WEB_FORMPLAYER_KEY are not set")
        try:
            hq_base = hq.hq_base_for(hq_url or settings.CONNECT_WEB_DEFAULT_HQ_URL)
        except ConnectWebError as exc:
            raise CommandError(str(exc)) from None
        if build_id:
            if not domain:
                raise CommandError("--build-id needs --domain")
            result = formplayer.warm_app(hq_base, domain, build_id)
            rows = [{"hq_base": hq_base, "domain": domain, "cc_app_id": "-", "build_id": build_id}]
            rows[0].update(
                status=result.status if result.supported else "unsupported", template=result.template, ms=result.ms
            )
        elif app_id:
            if not domain:
                raise CommandError("--app-id needs --domain")
            rows = tasks.warm_apps([(hq_base, domain, app_id)], limit=1)
        else:
            apps = lcache.seen_apps()
            if not apps:
                self.stdout.write("No apps seen yet (workers' opportunity lists record them as they load).")
                return
            rows = tasks.warm_apps(apps, limit=limit)
        for row in rows:
            took = f" {row['ms']}ms" if row.get("ms") is not None else ""
            self.stdout.write(
                f"{row['hq_base']} {row['domain']} app={row['cc_app_id']} build={row.get('build_id') or '-'}: "
                f"{row.get('status')}{' ' + row['template'] if row.get('template') else ''}{took}"
            )
