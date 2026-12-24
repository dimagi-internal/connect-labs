"""Submitting a form straight to CommCare HQ's receiver, without Formplayer: labs' `Source`.

The rules -- which forms a build has and what each needs, the contract check, the user's own
open case, the stale-contract check, the request and response shapes -- are in
`connect_labs/workspace_core/` (stdlib only, tested without Django). This module is where labs
gets things from, and the API's entry point (`api.py`'s ``Direct*View``):

* **Identity is the server's**, as on every Connect Web route: the opportunity must be in the
  checked-out worker's own list (a deliver app needs a claim), and the HQ server, domain, build,
  HQ user and token come from `formplayer.target_for` / `service.hq_token`. The browser names a
  form (its xmlns), a case and answers; never a user, domain, build or token.
* **The build's files** are read by id (``apps/download/<build>/suite.xml`` and
  ``modules-N/forms-M.xml``, no auth, as the media profile is), bounded, and kept a day (a build
  never changes).
* **The worker's cases** come from their HQ restore. A large caseload is kept between requests and
  brought up to date with what changed (`workspace_core.caseload`): encrypted, for
  `CASELOAD_TTL`, and never stored where labs has no encryption key.
* **A caseload too large to download** is searched on HQ instead (`workspace_core.search`), as the
  worker and for the worker's own owner ids. A screen asks for one or the other; labs never swaps them.
* **The submission** goes to ``<hq>/a/<domain>/receiver/secure/<build_id>/`` with the worker's
  bearer token (the secure receiver: the plain one ignores a bearer, formplayer patch 0001), as
  ``xml_submission_file``. HQ's answer is passed on; a 201 is success.

The differential test (``tests/test_direct.py``) holds the core to Formplayer: the same answers
through Formplayer (captured live) and through `contract.Form` give the same instance.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import json
import logging
import xml.etree.ElementTree as ET
import zlib
from dataclasses import asdict
from urllib.parse import quote, urlencode, urlsplit

import httpx
from django.views.decorators.debug import sensitive_variables

from connect_labs.utils import encrypted_fields
from connect_labs.workspace_core import caseload
from connect_labs.workspace_core import cases as case_data
from connect_labs.workspace_core import direct as core
from connect_labs.workspace_core import search as case_search
from connect_labs.workspace_core.files import File

from . import cache as lcache
from . import formplayer, http, media, service, work_areas
from .errors import HQError, InvalidInput

logger = logging.getLogger(__name__)

#: Largest suite.xml / XForm read from a build.
MAX_BUILD_FILE = 4 * 1024 * 1024
#: A build never changes: its files are kept a day.
BUILD_FILES_TTL = 24 * 3600
#: How long a large caseload is kept, encrypted, after it was last read.
CASELOAD_TTL = 30 * 60
#: How long a worker's owner ids (their own and their groups') are kept.
OWNERS_TTL = 10 * 60
#: How long a worker's lookup tables are kept, encrypted, and the largest set of them that is.
LOOKUPS_TTL = 10 * 60
MAX_KEPT_LOOKUPS = 2 * 1024 * 1024
#: Largest search answer read, and how long HQ may take over one (its own limit on a query is 5 s).
MAX_SEARCH_BYTES = 20 * 1024 * 1024
SEARCH_BUDGET = 30
#: The submission's own budget (HQ processes the form before answering).
SUBMIT_BUDGET = 60


def _labs_errors(fn):
    """The core's errors as Connect Web's: `InvalidInput` keeps its code, a source failure is HQ's."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except core.InvalidInput as exc:
            raise InvalidInput(exc.message, error_code=exc.code) from None
        except core.SourceError as exc:
            raise HQError(str(exc)) from None

    return wrapper


# ---------------------------------------------------------------------------
# Labs' Source: the worker's build and restore on HQ, over HTTP
# ---------------------------------------------------------------------------


class LabsSource:
    """`workspace_core.source.Source` for one checked-out worker on one released build."""

    def __init__(self, session, target: formplayer.AppTarget):
        self.session = session
        self.target = target
        self.build_key = f"{urlsplit(target.hq_base).netloc}:{target.domain}:{target.build_id}"
        self._restore = None
        self._lookups = None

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

    def strings(self, language: str) -> dict[str, str]:
        for name in dict.fromkeys((language or "default", "default")):
            try:
                text = self._build_file(f"{quote(name, safe='')}/app_strings.txt", "the app's texts").decode("utf-8")
            except HQError as exc:
                if exc.status != 404:
                    raise
                continue
            return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        return {}

    def user_data(self) -> dict[str, str]:
        return self.cases().user_data

    @sensitive_variables("token")
    def cases(self) -> core.Restore:
        if self._restore is None:
            token = service.hq_token(self.session, self.target.domain, self.target.hq_base)

            def fetch(since: str, state: str) -> bytes:
                try:
                    return work_areas.fetch_restore(self.target.hq_base, self.target.domain, token, since, state)
                except HQError as exc:
                    if since and exc.status == 412:
                        raise caseload.SyncRefused from None
                    raise

            self._restore = caseload.refresh(self._held(), fetch)
            self._hold(self._restore)
        return self._restore

    # Beneficiaries' data is only ever stored as ciphertext: where labs has no key, it isn't stored.

    def _key(self, name: str) -> str | None:
        return lcache.key(self.session, f"{name}:{urlsplit(self.target.hq_base).netloc}:{self.target.domain}")

    def _read_kept(self, name: str) -> bytes | None:
        """What `_keep` stored, or None. Unreadable is the same as absent."""
        key = self._key(name)
        stored = lcache._get(key) if key else None
        if not isinstance(stored, str):
            return None
        try:
            return zlib.decompress(base64.b64decode(encrypted_fields.decrypt(stored)))
        except (encrypted_fields.EncryptionKeyError, ValueError, zlib.error):
            return None

    def _keep(self, name: str, data: bytes, ttl: int) -> None:
        key = self._key(name)
        if key and encrypted_fields.can_encrypt():
            packed = base64.b64encode(zlib.compress(data, 1)).decode()
            lcache._set(key, encrypted_fields.encrypt(packed), ttl)

    def _held(self) -> core.Restore | None:
        """The caseload kept from an earlier request, or None."""
        kept = self._read_kept("caseload")
        try:
            return core.Restore(**json.loads(kept)) if kept else None
        except (ValueError, TypeError):
            return None

    def _hold(self, restore: core.Restore) -> None:
        """Keep a caseload large enough to be synced."""
        if restore.sync_token and len(restore.cases) >= caseload.SYNC_ABOVE:
            self._keep("caseload", json.dumps(asdict(restore)).encode(), CASELOAD_TTL)

    @sensitive_variables("token")
    def outside(self, address: str) -> ET.Element | None:
        """A lookup table, the worker's groups or places, or a report, as their restore has it."""
        kind, _, name = address.removeprefix("jr://").partition("/")
        if kind != "fixture":
            raise core.InvalidInput(
                f"This form reads {address}, which can't be read here.", error_code=core.FORM_NOT_DIRECT
            )
        if self._lookups is None:
            kept = self._read_kept("lookups")
            if kept is None:
                token = service.hq_token(self.session, self.target.domain, self.target.hq_base)
                with contextlib.closing(
                    work_areas.stream_restore_with_groups(self.target.hq_base, self.target.domain, token)
                ) as chunks:
                    self._lookups = case_data.read_fixtures(chunks)
                box = ET.Element("lookups")
                box.extend(self._lookups.values())
                kept = ET.tostring(box)
                if len(kept) <= MAX_KEPT_LOOKUPS:
                    self._keep("lookups", kept, LOOKUPS_TTL)
            else:
                self._lookups = {el.get("id"): el for el in ET.fromstring(kept)}
        found = self._lookups.get(name)
        return next(iter(found), None) if found is not None else None

    def fetch(self, address: str, params: list[tuple[str, str]]) -> str | None:
        """Labs calls no address a form names: it would do so from its own network."""
        raise core.InvalidInput(
            "This form asks a web address, which can't be done here.", error_code=core.FORM_NOT_DIRECT
        )

    def owners(self) -> case_search.Owners:
        """The worker's owner ids, from the start of their restore."""

        def fetch() -> list:
            token = service.hq_token(self.session, self.target.domain, self.target.hq_base)
            with contextlib.closing(
                work_areas.stream_restore_with_groups(self.target.hq_base, self.target.domain, token)
            ) as chunks:
                found = case_search.read_owners(chunks)
            return [found.user_id, list(found.owner_ids)]

        name = f"owners:{urlsplit(self.target.hq_base).netloc}:{self.target.domain}"
        user_id, owner_ids = lcache.cached(self.session, name, OWNERS_TTL, fetch)
        return case_search.Owners(user_id, tuple(owner_ids))

    @sensitive_variables("token", "params")
    def _ask(self, path: str, params: case_search.Params) -> tuple[int, bytes]:
        """POST to one of HQ's ``phone/`` addresses: ``(status, body)``. Not put in the address: the values
        are people's names and numbers, and addresses are logged."""
        token = service.hq_token(self.session, self.target.domain, self.target.hq_base)
        try:
            with http.client().stream(
                "POST",
                f"{self.target.hq_base.rstrip('/')}/a/{quote(self.target.domain, safe='')}/phone/{path}/",
                content=urlencode(params),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                timeout=http.attempt_timeout(SEARCH_BUDGET, SEARCH_BUDGET),
            ) as response:
                status, body = response.status_code, b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_SEARCH_BYTES:
                        raise HQError("CommCare HQ's answer is too large to read here.", status=413)
        except httpx.HTTPError as exc:
            raise HQError(f"CommCare HQ could not be reached ({type(exc).__name__})") from None
        return status, body

    @sensitive_variables("params")
    def search(self, params: case_search.Params) -> bytes:
        return self._searched("search", params)

    @sensitive_variables("params")
    def _searched(self, path: str, params: case_search.Params) -> bytes:
        status, body = self._ask(path, params)
        if status == 404:
            raise core.InvalidInput(
                "This project doesn't have case search turned on in CommCare HQ.",
                error_code=case_search.SEARCH_NOT_AVAILABLE,
            )
        if status == 400:
            # HQ's own words are left out: they can quote what was searched for, and labs logs this message.
            slow = b"timed out" in body
            raise core.InvalidInput(
                (
                    "This search took CommCare HQ too long. Try a narrower one."
                    if slow
                    else "CommCare HQ refused this search."
                ),
                error_code=case_search.SEARCH_REFUSED,
            )
        if status != 200:
            raise HQError(status=status)
        return body

    @sensitive_variables("params")
    def form_search(self, project: str, route: str, app: str, params: dict[str, list[str]]) -> ET.Element:
        """The search a form's own design opens it from, run as the design has it."""
        if project != self.target.domain or app not in ("", self.target.cc_app_id, self.target.build_id):
            raise core.InvalidInput("This form searches another project's cases.", error_code=core.FORM_NOT_DIRECT)
        path = f"{route}/{quote(app or self.target.cc_app_id, safe='')}"
        pairs = [(name, value) for name, values in params.items() for value in values]
        if route == "search":
            return case_data.safe_xml(self._searched(path, pairs), "CommCare HQ's answer")
        status, body = self._ask(path, pairs)
        if status in (400, 404):
            raise core.InvalidInput("You have no such case.", error_code=core.CASE_NOT_YOURS)
        if status != 200:
            raise HQError(status=status)
        return case_data.safe_xml(body, "CommCare HQ's answer")

    @sensitive_variables("case_ids")
    def claim(self, case_ids: list[str]) -> None:
        status, _body = self._ask("claim-case", [("case_id", case_id) for case_id in dict.fromkeys(case_ids)])
        if status == 410:
            raise core.InvalidInput("You have no such case.", error_code=core.CASE_NOT_YOURS)
        if status not in (200, 201, 204):
            raise HQError(status=status)

    @sensitive_variables("token")
    def submit(self, xml: bytes, attachments: dict[str, File]) -> core.Submitted:
        token = service.hq_token(self.session, self.target.domain, self.target.hq_base)
        accepted, message, status = post_to_receiver(self.target, token, xml, attachments)
        if not accepted:
            logger.warning("connect_web direct: HQ refused a submission (HTTP %s)", status)
            return core.Submitted(
                accepted=False,
                message=message or f"CommCare HQ refused the form (HTTP {status}); nothing was saved.",
            )
        return core.Submitted(accepted=True, message=message)


def _source(session, opportunity_id: str, app_kind: str) -> LabsSource:
    return LabsSource(session, formplayer.target_for(session, opportunity_id, app_kind))


@sensitive_variables("token")
def post_to_receiver(
    target: formplayer.AppTarget, token: str, xml: bytes, attachments: dict[str, File] | None = None
) -> tuple[bool, str, int]:
    """POST one instance, and the files its answers name, to HQ's secure receiver: ``(accepted, HQ's
    message, status)``. A file's type is worked out here, never the browser's word for it: HQ shows a
    file to people as the type stored with it."""
    domain, build_id = quote(target.domain, safe=""), quote(target.build_id, safe="")
    url = f"{target.hq_base.rstrip('/')}/a/{domain}/receiver/secure/{build_id}/"
    try:
        response = http.client().post(
            url,
            files={
                "xml_submission_file": ("form.xml", xml, "text/xml"),
                **{name: (name, f.body, f.content_type) for name, f in (attachments or {}).items()},
            },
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
def search(session, opportunity_id: str, case_type, filters=None, app_kind: str = "deliver") -> dict:
    """The worker's open cases of a type that match, from HQ's remote search: ``{cases, more}``."""
    return case_search.search(_source(session, opportunity_id, app_kind), case_type, filters)


@_labs_errors
def run_query(
    session,
    opportunity_id: str,
    allowed: list[case_search.SavedQuery],
    name,
    values=None,
    app_kind: str = "deliver",
) -> dict:
    """One of the saved queries `allowed` to the screen that asks: ``{rows, more}``. `allowed` comes from
    the screen's own version on the server. No route calls this until a screen has such a list."""
    return case_search.run_query(_source(session, opportunity_id, app_kind), allowed, name, values)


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
    "forms",
    "describe",
    "cases",
    "case_with_family",
    "search",
    "run_query",
    "submit",
    "post_to_receiver",
]
