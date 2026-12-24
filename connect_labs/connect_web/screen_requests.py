"""Which screen a request comes from, and what it may ask for.

A custom screen is a labs workflow or page (``connect_labs/workflow``): its code runs in the page sandbox and
reaches labs only through the page around it, which stamps each request with the definition it draws
(``workflow/declared_reads.py``). This module reads that definition's code on the server and gives what it
names (``workspace_core/screen.py``). `api._DirectView` holds the request to it.
"""

from __future__ import annotations

from django.core.cache import cache

from connect_labs.workflow import declared_reads
from connect_labs.workspace_core import screen as screens
from connect_labs.workspace_core.errors import NOT_DECLARED

from .errors import InvalidInput

#: How long what a screen names is kept, for one person: a saved change counts within this.
KEPT_FOR = 30


def screen_of(request) -> screens.Screen | None:
    """What the screen that makes this request names, or None when it is labs' own page that does. A
    screen that names nothing, or whose code can't be read, may ask for nothing."""
    reader = declared_reads.reader(request)
    if reader is None:
        return None
    key = f"connect_web:screen:{request.user.pk}:{reader}:{request.headers.get(declared_reads.SCOPE_HEADER, '')}"
    found = cache.get(key) if reader else None
    if found is None:
        try:
            found = screens.parse(declared_reads.reader_render_code(request) or "")
        except screens.BlockError as exc:
            raise InvalidInput(
                f"This screen's labs-screen block isn't right: {exc.message}.", error_code=NOT_DECLARED
            ) from None
        if found is None:
            raise InvalidInput(
                "This screen doesn't say what it uses of CommCare HQ (a labs-screen block at the top of its code).",
                error_code=NOT_DECLARED,
            )
        cache.set(key, found, KEPT_FOR)
    return found
