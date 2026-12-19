"""Submitting a form straight to CommCare HQ's receiver, without Formplayer: labs' `Source`.

The rules -- which forms a build has and what each needs, the contract check, the user's own
open case, the stale-contract check, the request and response shapes -- are the shared workspace
core's (`connect_labs/workspace_core/direct.py`, the canonical copy the CommCare HQ fork
vendors). This module is only where labs gets things from:

* **Identity is the server's**, as on every Connect Web route: the opportunity must be in the
  checked-out worker's own list (a deliver app needs a claim), and the HQ server, domain, build,
  HQ user and token come from `formplayer.target_for` / `service.hq_token`. The browser names a
  form (its xmlns), a case and answers; never a user, domain, build or token.
* **The build's files** are read by id (``apps/download/<build>/suite.xml`` and
  ``modules-N/forms-M.xml``, no auth, as the media profile is), bounded, and kept a day (a build
  never changes).
* **The worker's cases** come from their HQ restore.
* **The submission** goes to ``<hq>/a/<domain>/receiver/secure/<build_id>/`` with the worker's
  bearer token (the secure receiver: the plain one ignores a bearer, formplayer patch 0001), as
  ``xml_submission_file``. HQ's answer is passed on; a 201 is success.

The differential test (``tests/test_direct.py``) holds the core to Formplayer: the same answers
through Formplayer (captured live) and through `contract.Form` give the same instance.
"""

from __future__ import annotations

import functools
import logging
import xml.etree.ElementTree as ET
from urllib.parse import quote, urlsplit

from django.views.decorators.debug import sensitive_variables

from connect_labs.workspace_core import contract
from connect_labs.workspace_core import direct as core

from . import cache as lcache
from . import formplayer, http, media, service, work_areas
from .errors import HQError, InvalidInput

logger = logging.getLogger(__name__)

#: Largest suite.xml / XForm read from a build.
MAX_BUILD_FILE = 4 * 1024 * 1024
#: A build never changes: its files are kept a day.
BUILD_FILES_TTL = 24 * 3600
#: The submission's own budget (HQ processes the form before answering).
SUBMIT_BUDGET = 60

# The core's names, for callers and tests that reach them through this module.
FORM_NOT_DIRECT = core.FORM_NOT_DIRECT
CONTRACT_CHANGED = core.CONTRACT_CHANGED
CASE_NOT_YOURS = core.CASE_NOT_YOURS
FORM_UNKNOWN = core.FORM_UNKNOWN
FormEntry = core.FormEntry
Restore = core.Restore
parse_suite = core.parse_suite
parse_restore = core.parse_restore
build = core.build


def _labs_errors(fn):
    """The core's errors as Connect Web's: `InvalidInput` keeps its code, a source failure is HQ's."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except core.InvalidInput as exc:
            # The core's generic code is INVALID; labs' API has always said INVALID_INPUT.
            code = "" if exc.code == core.INVALID else exc.code
            raise InvalidInput(exc.message, error_code=code) from None
        except core.SourceError as exc:
            raise HQError(str(exc)) from None

    return wrapper


# ---------------------------------------------------------------------------
# Labs' Source: the worker's build and restore on HQ, over HTTP
# ---------------------------------------------------------------------------


class LabsSource:
    """`core.Source` for one checked-out worker on one released build."""

    def __init__(self, session, target: formplayer.AppTarget):
        self.session = session
        self.target = target
        self.build_key = f"{urlsplit(target.hq_base).netloc}:{target.domain}:{target.build_id}"
        self._restore = None

    def _build_url(self, path: str) -> str:
        t = self.target
        return (
            f"{t.hq_base.rstrip('/')}/a/{quote(t.domain, safe='')}/apps/download/"
            f"{quote(t.build_id, safe='')}/{path.lstrip('./')}"
        )

    def _build_file(self, path: str, what: str) -> bytes:
        key = f"{lcache.PREFIX}:direct:{self.build_key}:file:{path}"
        raw = lcache._get(key)
        if not isinstance(raw, bytes):
            raw = media._get_bounded(self._build_url(path), MAX_BUILD_FILE, what)
            lcache._set(key, raw, BUILD_FILES_TTL)
        return raw

    def suite_xml(self) -> bytes:
        return self._build_file("suite.xml", "the app's suite")

    def xform(self, location: str) -> bytes:
        return self._build_file(location, "the form")

    @sensitive_variables("token")
    def restore(self) -> core.Restore:
        if self._restore is None:
            token = service.hq_token(self.session, self.target.domain, self.target.hq_base)
            self._restore = core.parse_restore(
                work_areas.fetch_restore(self.target.hq_base, self.target.domain, token)
            )
        return self._restore

    @sensitive_variables("token")
    def submit(self, xml: bytes) -> core.Submitted:
        token = service.hq_token(self.session, self.target.domain, self.target.hq_base)
        accepted, message, status = post_to_receiver(self.target, token, xml)
        if not accepted:
            logger.warning("connect_web direct: HQ refused a submission (HTTP %s)", status)
            return core.Submitted(
                accepted=False,
                message=message or f"CommCare HQ refused the form (HTTP {status}); nothing was saved.",
            )
        return core.Submitted(accepted=True, message=message)

    def form_names(self) -> dict[tuple[str, str], str]:
        # Labs' screens name forms by xmlns; the by-name routes are the HQ fork's.
        return {}


def _source(session, opportunity_id: str, app_kind: str) -> LabsSource:
    return LabsSource(session, formplayer.target_for(session, opportunity_id, app_kind))


@sensitive_variables("token")
def post_to_receiver(target: formplayer.AppTarget, token: str, xml: bytes) -> tuple[bool, str, int]:
    """POST one instance to HQ's secure receiver: ``(accepted, HQ's message, status)``."""
    domain, build_id = quote(target.domain, safe=""), quote(target.build_id, safe="")
    url = f"{target.hq_base.rstrip('/')}/a/{domain}/receiver/secure/{build_id}/"
    try:
        response = http.client().post(
            url,
            files={"xml_submission_file": ("form.xml", xml, "text/xml")},
            headers={"Authorization": f"Bearer {token}", "X-OpenRosa-Version": "3.0"},
            timeout=http.attempt_timeout(SUBMIT_BUDGET, SUBMIT_BUDGET),
        )
    except Exception as exc:  # noqa: BLE001 — httpx errors; the form may or may not have landed
        raise HQError(
            f"CommCare HQ could not be reached ({type(exc).__name__}); check before sending again."
        ) from None
    message = _openrosa_message(response.content)
    return response.status_code in (200, 201, 202), message, response.status_code


def _openrosa_message(content: bytes) -> str:
    try:
        root = ET.fromstring(content[:200_000]) if content and b"<!DOCTYPE" not in content[:4096].upper() else None
    except ET.ParseError:
        root = None
    if root is None:
        return ""
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] == "message":
            return " ".join((el.text or "").split())[:500]
    return ""


# ---------------------------------------------------------------------------
# The routes' operations (api.py), each the core's over labs' Source
# ---------------------------------------------------------------------------


@_labs_errors
def forms(session, opportunity_id: str, app_kind: str = "deliver") -> list[dict]:
    """Every form in the worker's build, and whether it can be submitted directly."""
    return core.forms(_source(session, opportunity_id, app_kind))


@_labs_errors
def describe(session, opportunity_id: str, xmlns: str, app_kind: str = "deliver") -> dict:
    return core.describe(_source(session, opportunity_id, app_kind), xmlns)


@_labs_errors
def cases(session, opportunity_id: str, case_types: list[str] | None = None, app_kind: str = "deliver") -> dict:
    """The worker's open cases (optionally of some types) straight from HQ's restore."""
    return core.cases(_source(session, opportunity_id, app_kind), case_types)


@_labs_errors
def case_with_family(session, opportunity_id: str, case_id: str, app_kind: str = "deliver") -> dict:
    """One case of the worker's, its parent chain and its open children."""
    return core.case_with_family(_source(session, opportunity_id, app_kind), case_id)


@_labs_errors
def submit(
    session,
    opportunity_id: str,
    xmlns,
    answers,
    *,
    case_id=None,
    contract_id=None,
    meta_location=None,
    tz_offset_minutes=None,
    app_kind: str = "deliver",
) -> dict:
    """Check and submit one form directly: ``{submitted, message, form_id, case_transactions}`` or
    ``{submitted: false, errors, message}``."""
    src = _source(session, opportunity_id, app_kind)
    out = core.submit(
        src,
        xmlns,
        answers,
        case_id=case_id,
        contract_id=contract_id,
        meta_location=meta_location,
        tz_offset_minutes=tz_offset_minutes,
        max_answers=formplayer.MAX_ANSWERS,
    )
    if out.get("submitted"):
        logger.info("connect_web direct: form submitted for opportunity %s", src.target.opportunity_id)
        service.form_submitted(session, src.target.opportunity_id, app_kind)
    return out


__all__ = [
    "LabsSource",
    "contract",
    "forms",
    "describe",
    "cases",
    "case_with_family",
    "submit",
    "post_to_receiver",
]
