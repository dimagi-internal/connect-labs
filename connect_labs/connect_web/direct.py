"""Custom screens for a **Connect worker**: who the user is, and which app they may use. Everything else a screen
does is `connect_labs/commcare_screens/`.

As on every Connect Web route, both answers are the server's: the opportunity must be in the checked-out worker's own
list (a deliver app needs a claim), and the HQ server, project, app and build come from `formplayer.target_for`. The
token is the worker's own (`service.hq_token`), and what is kept of their data is kept in their cache namespace.
"""

from __future__ import annotations

from connect_labs.commcare_screens.client import HQClient
from connect_labs.commcare_screens.operations import Caller
from connect_labs.workspace_core.screen import Screen

from . import cache as lcache
from . import formplayer, service
from .errors import hq_errors


def hq_client(session, target: formplayer.AppTarget) -> HQClient:
    return HQClient(
        target.hq_base,
        target.domain,
        target.cc_app_id,
        target.build_id,
        lambda: service.hq_token(session, target.domain, target.hq_base),
        lcache.key(session, "screens"),
    )


def restore(session, target: formplayer.AppTarget) -> bytes:
    """The worker's restore, without lookup tables, for Connect Web's own pages."""
    with hq_errors():
        return hq_client(session, target).restore()


def caller(session, target: formplayer.AppTarget, screen: Screen | None) -> Caller:
    return Caller(hq_client(session, target), screen)
