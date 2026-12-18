"""The caller's address, as the load balancer in front of labs saw it.

The ALB APPENDS the address it saw to X-Forwarded-For, so the entry it added is the
RIGHTMOST one; everything left of that is whatever the caller sent and is trivially
forged. Reading the leftmost entry lets a caller put any address it likes in a rate-limit
key or an audit row.
"""

from __future__ import annotations

#: Proxies that append to X-Forwarded-For between a client and this app: the load balancer.
TRUSTED_PROXY_HOPS = 1


def client_ip(request, default: str = "") -> str:
    """The address the trusted proxy saw, else REMOTE_ADDR, else ``default``."""
    forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
    if len(forwarded) >= TRUSTED_PROXY_HOPS:
        return forwarded[-TRUSTED_PROXY_HOPS]
    return request.META.get("REMOTE_ADDR", "") or default
