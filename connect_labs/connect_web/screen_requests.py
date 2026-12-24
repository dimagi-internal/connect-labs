"""Which screen a request comes from, and what it may ask for.

A custom screen is a labs workflow or page (``connect_labs/workflow``): its code runs in the page sandbox and
reaches labs only through the page around it, which stamps each request with the definition it draws
(``workflow/declared_reads.py``). This module reads that definition's code on the server and gives what it
names (``workspace_core/screen.py``). `api.DirectView` holds the request to it.
"""

from __future__ import annotations

from django.core.cache import cache

from connect_labs.commcare_screens import operations
from connect_labs.workflow import declared_reads
from connect_labs.workspace_core import errors as core
from connect_labs.workspace_core.screen import Screen

from .errors import InvalidInput

#: How long what a screen names is kept, for one person: a saved change counts within this.
KEPT_FOR = 30


def screen_of(request) -> Screen | None:
    """What the screen that makes this request names, or None when it is labs' own page that does. A
    screen that names nothing, or whose code can't be read, may ask for nothing."""
    reader = declared_reads.reader(request)
    if reader is None:
        return None
    key = f"connect_web:screen:{request.user.pk}:{reader}:{request.headers.get(declared_reads.SCOPE_HEADER, '')}"
    found = cache.get(key) if reader else None
    if found is None:
        try:
            found = operations.screen_in(declared_reads.reader_render_code(request) or "")
        except core.InvalidInput as exc:
            raise InvalidInput(exc.message, error_code=exc.code) from None
        cache.set(key, found, KEPT_FOR)
    return found
