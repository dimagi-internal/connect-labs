"""The Redis URL with its AUTH token, so the token never has to live inside a URL secret.

The TLS ElastiCache (infra/redis-tls-migration.md) wants ``rediss://`` and an AUTH token.
The task definition keeps the URL in plain ``environment`` (``rediss://<host>:6379/0``) and
takes the token from Secrets Manager as ``REDIS_AUTH_TOKEN``; this puts it in the URL's
password. A URL that already carries a password, or no token, is returned unchanged, so the
same code runs against the old ``redis://`` node and the new one.
"""

from __future__ import annotations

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
