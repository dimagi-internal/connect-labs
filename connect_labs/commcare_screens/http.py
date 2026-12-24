"""The one way this package calls CommCare HQ: a pooled client, bounded reads, and HQ's failures as `HQError`."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator

import httpx

from .errors import HQError

#: Tests set an ``httpx.MockTransport`` here.
TRANSPORT: httpx.BaseTransport | None = None

CONNECT_TIMEOUT = 3.0
LIMITS = httpx.Limits(max_connections=50, max_keepalive_connections=20, keepalive_expiry=30.0)

_held: tuple[object, httpx.Client] | None = None
_lock = threading.Lock()


def client() -> httpx.Client:
    """The process's client (rebuilt when a test swaps `TRANSPORT`). Follows no redirect: a token goes only
    to the address it was meant for."""
    global _held
    with _lock:
        if _held is None or _held[0] is not TRANSPORT:
            _held = (TRANSPORT, httpx.Client(limits=LIMITS, transport=TRANSPORT, follow_redirects=False))
        return _held[1]


def timeout(seconds: float) -> httpx.Timeout:
    return httpx.Timeout(seconds, connect=CONNECT_TIMEOUT)


@contextlib.contextmanager
def answer(method: str, url: str, *, seconds: float, what: str, **kwargs) -> Iterator[httpx.Response]:
    """The answer to one request, its body still to be read. ``what`` names it in an error."""
    try:
        with client().stream(method, url, timeout=timeout(seconds), **kwargs) as response:
            yield response
    except httpx.TimeoutException:
        raise HQError(f"CommCare HQ took too long to send {what}.") from None
    except httpx.HTTPError as exc:
        raise HQError(f"CommCare HQ could not be reached ({type(exc).__name__}).") from None


def read(response: httpx.Response, limit: int, what: str) -> bytes:
    """The body, refused past ``limit`` bytes without reading the rest."""
    chunks, size = [], 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > limit:
            raise HQError(f"{what[:1].upper()}{what[1:]} from CommCare HQ is too large to read here.", status=413)
        chunks.append(chunk)
    return b"".join(chunks)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
