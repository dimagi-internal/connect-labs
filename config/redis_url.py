"""The Redis URL with its AUTH token, so the token never has to live inside a URL secret.

The TLS ElastiCache (infra/redis-tls-migration.md) wants ``rediss://`` and an AUTH token.
The task definition keeps the URL in plain ``environment`` (``rediss://<host>:6379/0``) and
takes the token from Secrets Manager as ``REDIS_AUTH_TOKEN``; this puts it in the URL's
password. A URL that already carries a password, or no token, is returned unchanged, so the
same code runs against the old ``redis://`` node and the new one.
"""

from __future__ import annotations

import os
from urllib.parse import quote, urlsplit, urlunsplit


def with_auth(url: str, token: str | None) -> str:
    if not url or not token:
        return url
    parts = urlsplit(url)
    if parts.password:
        return url
    user = quote(parts.username, safe="") if parts.username else ""
    host = parts.hostname or ""
    netloc = f"{user}:{quote(token, safe='')}@{host}" + (f":{parts.port}" if parts.port else "")
    return urlunsplit(parts._replace(netloc=netloc))


def pin_celery_broker_url(url: str) -> str:
    """Make ``url`` the broker Celery actually uses, and return it.

    Celery's ``conf.broker_url`` returns the ``CELERY_BROKER_URL`` *environment variable*
    ahead of the ``CELERY_BROKER_URL`` setting (``celery/app/utils.py``). The task
    definition sets that variable to the plain ``rediss://`` URL, so the setting with the
    token spliced in was silently ignored: on 2026-12-16 every broker connection sent
    ``HELLO`` with no password and the worker, beat and every ``.delay()`` failed. Writing
    the authed URL back into the variable makes both sources agree. The token is already
    in this process's environment as ``REDIS_AUTH_TOKEN``, so nothing new is exposed.
    ``result_backend`` has the same precedence, but no ``CELERY_RESULT_BACKEND`` variable
    is set, so the setting wins there.
    """
    if url:
        os.environ["CELERY_BROKER_URL"] = url
    return url
