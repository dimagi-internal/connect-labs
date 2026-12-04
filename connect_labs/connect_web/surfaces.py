"""Which surface draws Connect Web's worker pages.

A surface is a set of templates (``templates/connect_web/<surface>/``) and the static files they
load (``static/connect_web/<surface>/``). The DEFAULT surface is ``android``: a replica of the
Android app a Connect worker uses today (CommCare Android 2.65's Connect screens and CommCare's
own app screens), so a worker, a partner or a reviewer sees on the web what they see on a phone.

A custom surface for one opportunity or one user (as Sprouts is, ``templates/connect_web/
sprouts.html`` over ``headless.py``) would be chosen here; for now every page uses the default.
The views ask `template` for their template, never a path, so that choice has one home.
"""

from __future__ import annotations

DEFAULT_SURFACE = "android"
SURFACES = (DEFAULT_SURFACE,)


def surface_for(request) -> str:
    """The surface for this request. Only the default exists today."""
    return DEFAULT_SURFACE


def template(request, name: str) -> str:
    """``connect_web/<surface>/<name>``: the page `name` as the request's surface draws it."""
    return f"connect_web/{surface_for(request)}/{name}"
