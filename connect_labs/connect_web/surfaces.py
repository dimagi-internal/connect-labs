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
   (``?surface=connect-default`` pins the default even where one is configured; ``?surface=default``
   or an unknown id forgets the choice);
2. the surface remembered in the session;
3. `configured_surface`: what Dimagi staff set in labs Settings (the ``connect_web`` namespace,
   `NAMESPACE`): the labs user's own layer first, then the opportunity's -- the opportunity in the
   URL, or on a page with none (the home list, the Inbox) the first of the worker's active
   opportunities that has one;
4. `DEFAULT_SURFACE`.

Setting it: labs Settings (``/labs/settings/opportunity/<id>/``, or a user's own page), the
``labs_config_set`` MCP tool (namespace ``connect_web``) or ``connect_web_surface_set``. Only Dimagi
staff may change it (`_check_writer`): the surface is how a program's workers see their app.

A page a surface does not draw falls back to the default surface's template (`templates`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from connect_labs.scope_config.namespaces import Namespace, register_namespace

logger = logging.getLogger(__name__)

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


#: labs Settings' namespace for Connect Web (scope_config): ``{"surface": <id>}``.
NAMESPACE_KEY = "connect_web"
#: The cached result of `configured_surface` on a request (one read per request).
_REQUEST_ATTR = "_connect_web_configured_surface"
STAFF_ONLY = "Only Dimagi staff may choose the surface Connect Web draws an opportunity's or a person's pages with."


def _check_writer(before, after, scope, caller) -> str | None:
    """Every change to this namespace is Dimagi staff's (scope_config `check_writer`)."""
    from connect_labs.labs.access.scopes import _user_of
    from connect_labs.utils.dimagi_user import is_dimagi_staff

    return None if is_dimagi_staff(_user_of(caller)) else STAFF_ONLY


NAMESPACE = register_namespace(
    Namespace(
        key=NAMESPACE_KEY,
        label="Connect Web",
        description=(
            "Which surface Connect Web (the worker app on the web) draws this opportunity's pages with, "
            "or this person's. ?surface= in the URL still overrides it for one browser session."
        ),
        schema={
            "type": "object",
            "properties": {
                "surface": {
                    "type": "string",
                    "enum": list(SURFACES),
                    "title": "Surface",
                    "description": (
                        "connect-default: the Android app's screens. aiki: the worker-day design. "
                        "sprouts: the Sprouts custom app. Empty: inherit (the default is connect-default)."
                    ),
                },
            },
            "additionalProperties": False,
        },
        layers=frozenset({"opportunity", "user"}),
        check_writer=_check_writer,
    )
)


def _stored(scope_type: str, keys: list[str]) -> dict[str, str]:
    """``{scope_key: surface}`` of the stored layers of `scope_type` among `keys` that name a known surface."""
    from connect_labs.scope_config.models import ScopeConfig

    if not keys:
        return {}
    rows = ScopeConfig.objects.filter(namespace=NAMESPACE_KEY, scope_type=scope_type, scope_key__in=keys)
    return {row.scope_key: row.data.get("surface") for row in rows if (row.data or {}).get("surface") in REGISTRY}


def _opportunity_keys(request) -> list[str]:
    """The numeric ids (as text) of the opportunities this request is about, most specific first:
    the one in the URL, else the worker's active ones in Connect's order (the worker's list, cached
    for `cache.OPPS_TTL` and read by the home page anyway)."""
    from . import service

    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return []
    session = service.current_session(user)
    if session is None:
        return []
    match = getattr(request, "resolver_match", None)
    wanted = (match.kwargs if match else {}).get("opportunity_id")
    if wanted:
        try:
            opp = service.get_opportunity(session, wanted)
        except Exception:  # noqa: BLE001 -- not the worker's: the page itself says so
            return [wanted] if str(wanted).isdigit() else []
        return [str(opp["id"])] if opp.get("id") is not None else []
    opps = [item["opp"] for item in service.list_opportunities(session)]
    return [
        str(o["id"])
        for o in opps
        if isinstance(o, dict) and o.get("id") is not None and o.get("is_active") is not False
    ]


def configured_surface(request) -> str | None:
    """The surface Dimagi staff configured (`NAMESPACE`): the labs user's own, else the opportunity's.

    Never raises: a failed read draws the default surface and is logged.
    """
    if hasattr(request, _REQUEST_ATTR):
        return getattr(request, _REQUEST_ATTR)
    found = None
    try:
        username = getattr(getattr(request, "user", None), "username", "") or ""
        if username:
            found = _stored("user", [username]).get(username)
        if found is None:
            keys = _opportunity_keys(request)
            stored = _stored("opportunity", keys)
            found = next((stored[k] for k in keys if k in stored), None)
    except Exception:  # noqa: BLE001 -- the look must never break the page
        logger.warning("connect_web: could not read the configured surface", exc_info=True)
        found = None
    try:
        setattr(request, _REQUEST_ATTR, found)
    except AttributeError:
        pass
    return found


def remember(request) -> None:
    """Apply ``?surface=`` to the session (called on every Connect Web page)."""
    session = getattr(request, "session", None)
    wanted = request.GET.get(PARAM)
    if session is None or wanted is None:
        return
    if wanted in REGISTRY:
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
