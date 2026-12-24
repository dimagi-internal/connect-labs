"""A CommCare HQ for tests: the addresses labs uses and no others, each as strict as HQ's own code.

=====================================  ===============================================================
address, under ``/a/<project>/``       in commcare-hq
=====================================  ===============================================================
``GET phone/restore/``                 ``ota/urls.py`` ``ota_restore``: `mobile_auth_or_formplayer`
``POST phone/search/[<app>/]``         ``remote_search``, ``app_aware_remote_search``: `mobile_auth`
``POST phone/case_fixture/<app>/``     ``case_fixture``: `mobile_auth`
``POST phone/claim-case/``             ``claim_case``: `mobile_auth`
``POST receiver/secure/<build>/``      ``receiver_secure_post_with_app_id``: `_secure_post_oauth2`
``GET apps/download/<build>/...``      ``download_file``: no sign-in
=====================================  ===============================================================

All but the last ask for a bearer token with the ``sync`` scope (``oauth_scopes=['sync']``), from a member of the
project; the ``phone/`` ones also for the "Mobile App Access" permission (`require_mobile_access`). A token with a
``domain:<name>`` scope works in that project only. Anything else a client sends fails the test that sent it.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl

import httpx

HOST = "www.commcarehq.org"
BASE = f"https://{HOST}"
#: A small demo app: babies, their hearing follow-ups, a contact log.
APP_FILES = Path(__file__).parents[2] / "connect_web" / "tests" / "fixtures" / "direct"
FOLLOW_UP_FORM = "http://openrosa.org/formdesigner/80A5AFD5-80E2-48A3-B907-F23FA3D0AD1A"
CLOSE_FORM = "http://openrosa.org/formdesigner/155A9BDF-98DC-4723-B64A-E406248A0A98"
CLOSE_ANSWERS = {"close_reason": "moved", "close_date": "2026-12-17"}

RESTORE = """<OpenRosaResponse xmlns="http://openrosa.org/http/response">
<message nature="ota_restore_success">ok</message>
<Sync xmlns="http://commcarehq.org/sync"><restore_id>{sync}</restore_id></Sync>
<Registration xmlns="http://openrosa.org/user/registration"><username>{username}</username>
<password>pbkdf2-of-{username}</password><uuid>{user_id}</uuid><date>2026-12-03</date></Registration>
{lookups}{cases}</OpenRosaResponse>"""
CASE = """<case xmlns="http://commcarehq.org/case/transaction/v2" case_id="{id}" user_id="{owner}"
 date_modified="2026-12-18T19:08:30.000000Z"><create><case_type>{type}</case_type><case_name>{name}</case_name>
<owner_id>{owner}</owner_id></create><update/></case>"""
LOOKUPS = (
    '<fixture id="user-groups" user_id="{user_id}"><groups><group id="team-of-{username}"/></groups></fixture>'
    '<fixture id="item-list:town" user_id="{user_id}"><town_list><town><name>Town of {username}</name></town>'
    "</town_list></fixture>"
)


@dataclass
class Person:
    """An HQ account in one project, holding ``cases``: ``(id, type, name)``."""

    username: str
    project: str
    cases: list[tuple[str, str, str]] = field(default_factory=list)
    mobile_access: bool = True

    @property
    def user_id(self) -> str:
        return f"id-of-{self.username}"

    def restore(self, sync: str, lookups: bool) -> str:
        return RESTORE.format(
            sync=sync,
            username=self.username,
            user_id=self.user_id,
            lookups=LOOKUPS.format(user_id=self.user_id, username=self.username) if lookups else "",
            cases="".join(CASE.format(id=i, type=t, name=n, owner=self.user_id) for i, t, n in self.cases),
        )


class StubHQ:
    def __init__(self, project: str, app_id: str, build_id: str):
        self.project, self.app_id, self.build_id = project, app_id, build_id
        self.people: dict[str, Person] = {}
        #: token: (person, its scopes).
        self.tokens: dict[str, tuple[Person, set[str]]] = {}
        self.requests: list[httpx.Request] = []
        #: What was saved: (person, build id, body).
        self.saved: list[tuple[Person, str, bytes]] = []
        self.claimed: list[tuple[str, str]] = []
        #: Other files of the app, over the demo app's: ``{path: bytes}``.
        self.files: dict[str, bytes] = {}
        #: Added to every restore that has lookup tables.
        self.lookups = ""
        self._numbers = itertools.count(1)

    def person(self, username: str, **given) -> Person:
        self.people[username] = person = Person(username, self.project, **given)
        return person

    def token(self, person: Person, scope: str = "sync") -> str:
        token = f"token-{next(self._numbers)}-{person.username}"
        self.tokens[token] = (person, set(scope.split()))
        return token

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def paths(self) -> list[tuple[str, str]]:
        return [(r.method, r.url.path) for r in self.requests]

    # -- answering --------------------------------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        assert request.url.scheme == "https" and request.url.host == HOST, request.url
        parts = request.url.path.strip("/").split("/")
        assert parts[0] == "a" and parts[1] == self.project, f"HQ was asked about another project: {request.url}"
        match request.method, parts[2:]:
            case "GET", ["apps", "download", self.app_id, "media_profile.ccpr"]:
                assert dict(request.url.params) == {"latest": "true"}
                url = f"{BASE}/a/{self.project}/receiver/secure/{self.build_id}/"
                return httpx.Response(200, text=f'<profile><property key="PostURL" value="{url}"/></profile>')
            case "GET", ["apps", "download", _, "media_profile.ccpr"]:
                return httpx.Response(404)
            case "GET", ["apps", "download", self.build_id, *path]:
                return self._file("/".join(path), request)
            case "GET", ["phone", "restore"]:
                return self._phone(request, self._restore)
            case "POST", ["phone", "search"]:
                return self._phone(request, self._search)
            case "POST", ["phone", "search" | "case_fixture", self.app_id]:
                return self._phone(request, self._search)
            case "POST", ["phone", "claim-case"]:
                return self._phone(request, self._claim)
            case "POST", ["receiver", "secure", self.build_id]:
                return self._phone(request, self._receive, needs_mobile_access=False)
        raise AssertionError(f"HQ has no such address, or not for this method: {request.method} {request.url}")

    def _phone(self, request, answer, needs_mobile_access=True) -> httpx.Response:
        kind, _, token = request.headers.get("Authorization", "").partition(" ")
        person, scopes = self.tokens.get(token, (None, set()))
        if kind != "Bearer" or person is None or "sync" not in scopes:
            return httpx.Response(401)
        only = {s.removeprefix("domain:") for s in scopes if s.startswith("domain:")}
        if person.project != self.project or (only and self.project not in only):
            return httpx.Response(403)
        if needs_mobile_access and not person.mobile_access:
            return httpx.Response(403)
        return answer(request, person)

    def _file(self, path: str, request) -> httpx.Response:
        assert "Authorization" not in request.headers, "a token was sent where none is needed"
        if path in self.files:
            return httpx.Response(200, content=self.files[path])
        file = APP_FILES / path.replace("/", "-")
        return httpx.Response(200, content=file.read_bytes()) if file.exists() else httpx.Response(404)

    def _restore(self, request, person) -> httpx.Response:
        asked = dict(request.url.params)
        assert set(asked) <= {"version", "device_id", "skip_fixtures", "since", "state"}, asked
        assert asked["version"] == "2.0" and asked["device_id"]
        assert request.headers["X-OpenRosa-Version"] == "3.0"
        text = person.restore(f"sync-{person.username}", "skip_fixtures" not in asked)
        if "skip_fixtures" not in asked:
            text = text.replace("</Registration>", f"</Registration>{self.lookups}")
        return httpx.Response(200, text=text)

    def _search(self, request, person) -> httpx.Response:
        assert not request.url.query, "what is searched for is in the address"
        assert request.headers["Content-Type"] == "application/x-www-form-urlencoded"
        asked = parse_qs(request.content.decode())
        owner = asked.get("owner_id", [None])[0]
        rows = "".join(
            f'<case case_id="{i}" case_type="{t}" owner_id="{p.user_id}" status="open">'
            f"<case_name>{n}</case_name></case>"
            for p in self.people.values()
            for i, t, n in p.cases
            if t in asked["case_type"] and owner in (None, p.user_id)
        )
        return httpx.Response(200, text=f'<results id="case">{rows}</results>')

    def _claim(self, request, person) -> httpx.Response:
        self.claimed += [(person.username, case_id) for name, case_id in parse_qsl(request.content.decode())]
        return httpx.Response(201)

    def _receive(self, request, person) -> httpx.Response:
        assert request.headers["X-OpenRosa-Version"] == "3.0"
        assert request.headers["Content-Type"].startswith("multipart/form-data")
        body = request.content
        assert b'name="xml_submission_file"; filename="form.xml"' in body
        self.saved.append((person, self.build_id, body))
        return httpx.Response(201, text="<OpenRosaResponse><message>Thanks!</message></OpenRosaResponse>")
