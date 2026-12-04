"""Which surface draws Connect Web's worker pages.

A surface is a whole look for the worker app over the SAME backend: the same views, service calls,
form engine API (api.py) and Inbox API (inbox.py). Its pages are templates under
``templates/connect_web/<surface>/`` and its styles and scripts live under
``static/connect_web/<surface>/``.

* ``connect-default`` (the default): a replica of the Android app a Connect worker uses today
  (CommCare Android 2.65's Connect screens and CommCare's own app screens), so a worker, a partner
  or a reviewer sees on the web what they see on a phone.
* ``aiki`` (Hausa for "work"): a worker app designed from the worker's day rather than copied from
  the phone (see templates/connect_web/aiki/).
* ``sprouts``: a fully custom app with routes of its own (``x/sprouts/``, headless.py). It has no
  pages here; choosing it sends the worker's home to its entry page.

Choosing a surface, in order (`surface_for`):

1. ``?surface=<id>`` on any Connect Web page: used, and remembered for the browser's labs session
   (``?surface=default`` or an unknown id forgets it);
2. the surface remembered in the session;
3. `configured_surface`: the seam for a per-opportunity or per-user choice (none yet);
4. `DEFAULT_SURFACE`.

A page a surface does not draw falls back to the default surface's template (`templates`).
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_SURFACE = "connect-default"
SESSION_KEY = "connect_web_surface"
PARAM = "surface"


@dataclass(frozen=True)
class Surface:
    id: str
    label: str
    #: The URL name a surface with routes of its own starts at (sprouts); None for a page surface.
    entry: str | None = None


REGISTRY: dict[str, Surface] = {
    s.id: s
    for s in (
        Surface(DEFAULT_SURFACE, "Connect (Android app)"),
        Surface("aiki", "Aiki"),
        Surface("sprouts", "Sprouts", entry="connect_web:sprouts"),
    )
}
SURFACES = tuple(REGISTRY)


def configured_surface(request) -> str | None:
    """The surface configured for this worker or opportunity: the seam for per-opp / per-user
    surfaces (an admin choice stored on the opportunity or the pool worker). None for now."""
    return None


def remember(request) -> None:
    """Apply ``?surface=`` to the session (called on every Connect Web page)."""
    session = getattr(request, "session", None)
    wanted = request.GET.get(PARAM)
    if session is None or wanted is None:
        return
    if wanted in REGISTRY and wanted != DEFAULT_SURFACE:
        session[SESSION_KEY] = wanted
    else:
        session.pop(SESSION_KEY, None)


def surface_for(request) -> str:
    """The surface for this request (see the module docstring for the order)."""
    wanted = request.GET.get(PARAM)
    if wanted in REGISTRY:
        return wanted
    session = getattr(request, "session", None)
    remembered = session.get(SESSION_KEY) if session is not None else None
    if remembered in REGISTRY:
        return remembered
    configured = configured_surface(request)
    if configured in REGISTRY:
        return configured
    return DEFAULT_SURFACE


def entry_url_name(request) -> str | None:
    """The URL name to send the worker's home to when the surface has routes of its own."""
    return REGISTRY[surface_for(request)].entry


def templates(request, name: str) -> list[str]:
    """The templates to try for page `name`: the request's surface's, then the default's."""
    surface = surface_for(request)
    names = [f"connect_web/{surface}/{name}"]
    if surface != DEFAULT_SURFACE:
        names.append(f"connect_web/{DEFAULT_SURFACE}/{name}")
    return names


def template(request, name: str) -> str:
    """``connect_web/<surface>/<name>`` for the request's surface (the first of `templates`)."""
    return templates(request, name)[0]
