"""`HQClient`: CommCare HQ's own web APIs as `workspace_core.source.Source`, for one user of one released app.

It is given everything it needs and works nothing out: the server, the project, the app, its released build, a
function that returns the user's own HQ token, and a cache namespace that is theirs alone. Whose token it is, and
whether they may use the project, is the caller's to decide.

=================  ==================================================  ==========================
used for           address, under ``<hq>/a/<project>/``                sent as the user
=================  ==================================================  ==========================
cases, lookups     ``GET phone/restore/``                              yes
search             ``POST phone/search/``                              yes
a form's search    ``POST phone/search/<app>/``, ``phone/case_fixture/<app>/``  yes
claim              ``POST phone/claim-case/``                          yes
save               ``POST receiver/secure/<build>/``                   yes
the app's files    ``GET apps/download/<build>/...``                   no sign-in needed
=================  ==================================================  ==========================

Every address but the last asks for a token with the ``sync`` scope. Every project has restore, the receiver and the
app's files; search and claim need case search turned on.

A user's data is kept only as ciphertext (`store.PrivateStore`). The restore itself is never kept: it holds
the hash of their password.
"""

from __future__ import annotations

import contextlib
import json
import logging
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import asdict
from urllib.parse import quote, urlencode, urlsplit

from django.views.decorators.debug import sensitive_variables

from connect_labs.workspace_core import caseload
from connect_labs.workspace_core import cases as case_data
from connect_labs.workspace_core import direct as core
from connect_labs.workspace_core import search as case_search
from connect_labs.workspace_core.files import File

from . import http, store
from .errors import SAVE_NOT_CONFIRMED, HQError

logger = logging.getLogger(__name__)

#: Largest suite.xml / XForm read from a build, and how long it is kept: a build never changes.
MAX_BUILD_FILE = 4 * 1024 * 1024
BUILD_FILES_TTL = 24 * 3600
BUILD_FILE_BUDGET = 60
#: How long a large caseload is kept after it was last read.
CASELOAD_TTL = 30 * 60
#: How long a user's owner ids (their own and their groups') are kept.
OWNERS_TTL = 10 * 60
#: How long a user's lookup tables are kept, and the largest set of them that is.
LOOKUPS_TTL = 10 * 60
MAX_KEPT_LOOKUPS = 2 * 1024 * 1024
#: The largest restore read (lookup tables left out), and how long HQ may take over one.
MAX_RESTORE_BYTES = 40 * 1024 * 1024
RESTORE_BUDGET = 60
#: Largest search answer read, and how long HQ may take over one (its own limit on a query is 5 s).
MAX_SEARCH_BYTES = 20 * 1024 * 1024
SEARCH_BUDGET = 30
#: HQ processes a form before answering.
SUBMIT_BUDGET = 60
MAX_RECEIPT = 200_000
#: HQ keeps a sync record per device id, so these never touch a phone's or Formplayer's. The second reads the
#: lookup tables, which the first leaves out: HQ may answer a device from its cache.
CASES_DEVICE = "labs-screens"
LOOKUPS_DEVICE = "labs-screens-lookups"


class HQClient:
    """`workspace_core.source.Source` for one user of one released app, over HTTP."""

    def __init__(
        self,
        hq_base: str,
        domain: str,
        app_id: str,
        build_id: str,
        token: Callable[[], str],
        namespace: str | None = None,
    ):
        """``token`` is called for each request, so it can refresh. ``namespace``: None keeps nothing of the
        user's between requests."""
        self.hq_base = hq_base.rstrip("/")
        self.domain = domain
        self.app_id = app_id
        self.build_id = build_id
        self._token = token
        host = urlsplit(hq_base).netloc
        self.build_key = f"{host}:{domain}:{build_id}"
        self._private = store.PrivateStore(f"{namespace}:{host}:{domain}" if namespace else None)
        self._restore: core.Restore | None = None
        self._lookups: dict[str | None, ET.Element] | None = None
        self._owners: case_search.Owners | None = None

    def _url(self, path: str) -> str:
        return f"{self.hq_base}/a/{quote(self.domain, safe='')}/{path}"

    # -- the app's files ------------------------------------------------------------------------------

    def _build_file(self, path: str, what: str) -> bytes:
        key = f"{store.PREFIX}:file:{self.build_key}:{path}"
        raw = store.get(key)
        if not isinstance(raw, bytes):
            url = self._url(f"apps/download/{quote(self.build_id, safe='')}/{path.lstrip('./')}")
            with http.answer("GET", url, seconds=BUILD_FILE_BUDGET, what=what) as response:
                if response.status_code != 200:
                    raise HQError(f"CommCare HQ didn't send {what}.", status=response.status_code)
                raw = http.read(response, MAX_BUILD_FILE, what)
            store.put(key, raw, BUILD_FILES_TTL)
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

    # -- the user's restore ---------------------------------------------------------------------------

    def _restore_stream(self, query: dict[str, str]) -> Iterator[bytes]:
        headers = {**http.bearer(self._token()), "X-OpenRosa-Version": "3.0"}
        url = self._url(f"phone/restore/?{urlencode({'version': '2.0', **query})}")
        with http.answer("GET", url, seconds=RESTORE_BUDGET, what="the user's data", headers=headers) as response:
            if response.status_code == 202:
                raise HQError("CommCare HQ is still preparing the user's data. Try again in a minute.", status=503)
            if response.status_code != 200:
                raise HQError(status=response.status_code)
            yield from response.iter_bytes()

    def restore(self, since: str = "", state: str = "") -> bytes:
        """The user's restore, without lookup tables. With ``since`` and ``state``, what changed since that sync
        (`workspace_core.caseload`)."""
        query = {"skip_fixtures": "true", "device_id": CASES_DEVICE}
        if since:
            query |= {"since": since, "state": state}
        chunks, size = [], 0
        with contextlib.closing(self._restore_stream(query)) as stream:
            for chunk in stream:
                size += len(chunk)
                if size > MAX_RESTORE_BYTES:
                    raise HQError("The user's data from CommCare HQ is too large to read here.", status=413)
                chunks.append(chunk)
        return b"".join(chunks)

    def _with_lookups(self) -> contextlib.closing:
        """The restore with its lookup tables, places and groups, which HQ writes before the cases: for a reader
        that stops early."""
        return contextlib.closing(self._restore_stream({"device_id": LOOKUPS_DEVICE}))

    def user_data(self) -> dict[str, str]:
        return self.cases().user_data

    def cases(self) -> core.Restore:
        if self._restore is None:

            def fetch(since: str, state: str) -> bytes:
                try:
                    return self.restore(since, state)
                except HQError as exc:
                    if since and exc.status == 412:
                        raise caseload.SyncRefused from None
                    raise

            self._restore = caseload.refresh(self._held(), fetch)
            if self._restore.sync_token and len(self._restore.cases) >= caseload.SYNC_ABOVE:
                self._private.put("caseload", json.dumps(asdict(self._restore)).encode(), CASELOAD_TTL)
        return self._restore

    def _held(self) -> core.Restore | None:
        """The caseload kept from an earlier request, or None."""
        kept = self._private.get("caseload")
        try:
            return core.Restore(**json.loads(kept)) if kept else None
        except (ValueError, TypeError):
            return None

    def owners(self) -> case_search.Owners:
        """The user's owner ids, from the start of their restore."""
        if self._owners is None:
            kept = self._private.get("owners")
            if kept is None:
                with self._with_lookups() as chunks:
                    self._owners = case_search.read_owners(chunks)
                self._private.put("owners", json.dumps(asdict(self._owners)).encode(), OWNERS_TTL)
            else:
                found = json.loads(kept)
                self._owners = case_search.Owners(found["user_id"], tuple(found["owner_ids"]))
        return self._owners

    def outside(self, address: str) -> ET.Element | None:
        """A lookup table, the user's groups or places, or a report, as their restore has it."""
        kind, _, name = address.removeprefix("jr://").partition("/")
        if kind != "fixture":
            raise core.InvalidInput(
                f"This form reads {address}, which can't be read here.", error_code=core.FORM_NOT_DIRECT
            )
        if self._lookups is None:
            kept = self._private.get("lookups")
            if kept is None:
                with self._with_lookups() as chunks:
                    self._lookups = case_data.read_fixtures(chunks)
                box = ET.Element("lookups")
                box.extend(self._lookups.values())
                kept = ET.tostring(box)
                if len(kept) <= MAX_KEPT_LOOKUPS:
                    self._private.put("lookups", kept, LOOKUPS_TTL)
            else:
                self._lookups = {el.get("id"): el for el in ET.fromstring(kept)}
        found = self._lookups.get(name)
        return next(iter(found), None) if found is not None else None

    def fetch(self, address: str, params: list[tuple[str, str]]) -> str | None:
        """Labs calls no address a form names: it would do so from its own network."""
        raise core.InvalidInput(
            "This form asks a web address, which can't be done here.", error_code=core.FORM_NOT_DIRECT
        )

    # -- HQ's search and claim ------------------------------------------------------------------------

    @sensitive_variables("token", "params")
    def _ask(self, path: str, params: case_search.Params) -> tuple[int, bytes]:
        """POST to one of HQ's ``phone/`` addresses: ``(status, body)``. What is asked goes in the body, never the
        address: the values are people's names and numbers, and addresses are logged."""
        token = self._token()
        headers = {**http.bearer(token), "Content-Type": "application/x-www-form-urlencoded"}
        with http.answer(
            "POST",
            self._url(f"phone/{path}/"),
            seconds=SEARCH_BUDGET,
            what="an answer",
            content=urlencode(params),
            headers=headers,
        ) as response:
            return response.status_code, http.read(response, MAX_SEARCH_BYTES, "the answer")

    @sensitive_variables("params")
    def search(self, params: case_search.Params) -> bytes:
        return self._searched("search", params)

    @sensitive_variables("params")
    def _searched(self, path: str, params: case_search.Params) -> bytes:
        status, body = self._ask(path, params)
        if status == 404 and body.lstrip().startswith(b"<") and any(n == "x_commcare_endpoint_id" for n, _ in params):
            # HQ's error page, not its "search is off" text: it reads `case_id` from every row.
            raise core.InvalidInput(
                "This saved query doesn't work in CommCare HQ. Every row needs a column named case_id.",
                error_code=case_search.SEARCH_REFUSED,
            )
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
        if project != self.domain or app not in ("", self.app_id, self.build_id):
            raise core.InvalidInput("This form searches another project's cases.", error_code=core.FORM_NOT_DIRECT)
        path = f"{route}/{quote(app or self.app_id, safe='')}"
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

    # -- saving ---------------------------------------------------------------------------------------

    @sensitive_variables("token")
    def submit(self, xml: bytes, attachments: dict[str, File]) -> core.Submitted:
        """POST one form, and the files its answers name, to HQ's secure receiver (the plain one ignores a
        token). A file's type is worked out here, never the browser's word for it: HQ shows a file to people as
        the type stored with it."""
        token = self._token()
        try:
            response = http.client().post(
                self._url(f"receiver/secure/{quote(self.build_id, safe='')}/"),
                files={
                    "xml_submission_file": ("form.xml", xml, "text/xml"),
                    **{name: (name, f.body, f.content_type) for name, f in attachments.items()},
                },
                headers={**http.bearer(token), "X-OpenRosa-Version": "3.0"},
                timeout=http.timeout(SUBMIT_BUDGET),
            )
        except Exception:  # noqa: BLE001 — any failure here leaves it unknown whether the form landed
            raise HQError(code=SAVE_NOT_CONFIRMED) from None
        status = response.status_code
        if status >= 500:  # a gateway's time-out says nothing about what HQ did
            raise HQError(status=status, code=SAVE_NOT_CONFIRMED)
        if status in (401, 403):
            raise HQError(status=status)
        message = _receipt(response.content)
        if status in (200, 201, 202):
            return core.Submitted(accepted=True, message=message)
        logger.warning("commcare_screens: HQ refused a submission (HTTP %s)", status)
        return core.Submitted(
            accepted=False, message=message or f"CommCare HQ refused the form (HTTP {status}); nothing was saved."
        )


def _receipt(content: bytes) -> str:
    """The message in HQ's OpenRosa answer, or ""."""
    try:
        root = (
            ET.fromstring(content[:MAX_RECEIPT]) if content and b"<!DOCTYPE" not in content[:4096].upper() else None
        )
    except ET.ParseError:
        root = None
    if root is None:
        return ""
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] == "message":
            return " ".join((el.text or "").split())[:500]
    return ""


__all__ = ["HQClient"]
