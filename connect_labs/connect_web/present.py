"""Present mode: Connect Web shown as "the worker's phone" on a laptop or a projector.

``?present=1`` on any Connect Web page turns it on for the browser's labs session (``?present=0``
turns it off). While it is on, a page opened in the browser's own window is answered with a shell
(`templates/connect_web/present.html`): a phone, with a status bar, centred on a soft branded
background, whose screen is an iframe of the same page. Inside the frame the page is the ordinary
page, so every Connect Web page — the opportunity pages, the form player, the Inbox — is the
phone-width layout it is on a real phone, media queries included. On a narrow screen the shell's
frame simply fills the window, so a real phone sees no phone-in-a-phone.

How a request is known to be the frame's: the browser says so (``Sec-Fetch-Dest: iframe``), or the
shell's first load of the frame carries ``cw_frame=1`` (for a browser that doesn't send the header;
the shell also redirects itself into frame mode if it ever finds itself framed). Framed pages are
allowed to be framed by labs' own origin only (``X-Frame-Options: SAMEORIGIN``), and only while
present mode is on.
"""

from __future__ import annotations

from functools import wraps
from urllib.parse import urlencode

from django.shortcuts import render

SESSION_KEY = "connect_web_present"
PARAM = "present"
FRAME_PARAM = "cw_frame"


def _is_framed(request) -> bool:
    return request.headers.get("Sec-Fetch-Dest") == "iframe" or request.GET.get(FRAME_PARAM) == "1"


def _remember(request) -> bool:
    """Apply ``?present=1|0`` to the session; whether present mode is on."""
    session = getattr(request, "session", None)
    if session is None:
        return False
    flag = request.GET.get(PARAM)
    if flag == "1":
        session[SESSION_KEY] = True
    elif flag == "0":
        session.pop(SESSION_KEY, None)
    return bool(session.get(SESSION_KEY))


def frame_src(request) -> str:
    """The page the shell's phone shows: this one, without the present-mode parameters."""
    query = [(k, v) for k, v in request.GET.lists() if k not in (PARAM, FRAME_PARAM)]
    pairs = [(k, v) for k, values in query for v in values] + [(FRAME_PARAM, "1")]
    return f"{request.path}?{urlencode(pairs)}"


def clean_path(request) -> str:
    """This page's address as the browser's bar should show it (no ``present`` / ``cw_frame``)."""
    pairs = [(k, v) for k, values in request.GET.lists() if k not in (PARAM, FRAME_PARAM) for v in values]
    return request.path + (f"?{urlencode(pairs)}" if pairs else "")


def presentable(view):
    """Wrap a Connect Web page view (GET pages only) with present mode."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        on = _remember(request)
        # Templates read it to keep test tooling (the worker switch) off the phone's screen.
        request.connect_web_present = on
        if not on:
            return view(request, *args, **kwargs)
        framed = _is_framed(request)
        user = getattr(request, "user", None)
        if request.method == "GET" and not framed and user is not None and user.is_authenticated:
            response = render(
                request,
                "connect_web/present.html",
                {"frame_src": frame_src(request), "page_path": clean_path(request)},
            )
            response["Cache-Control"] = "no-store"
            return response
        response = view(request, *args, **kwargs)
        if framed:
            # The phone's screen: framed by labs' own present-mode shell, and nothing else.
            response["X-Frame-Options"] = "SAMEORIGIN"
            response.csp_frame_ancestors = ("'self'",)
        return response

    wrapped.connect_web_presentable = True
    return wrapped
