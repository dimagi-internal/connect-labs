"""Fake PersonalID, Connect and CommCare HQ behind one ``httpx.MockTransport``, for tests.

Behaves as the real servers do for the calls Connect Web makes (see the module docstrings of
`personalid`, `connect_api` and `hq`), and records every request so tests can assert its shape.
Nothing here can reach a real server.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from urllib.parse import parse_qs

import httpx

from . import fake_formplayer, fake_messaging

PERSONALID = "https://personalid.test"
CONNECT = "https://connect.test"
HQ = "https://www.commcarehq.org"

OPP_UUID = "3f2a6b8e-0000-4000-8000-000000000001"
USERNAME = "PoolUserOne"
BACKUP_CODE = "123456"
PASSWORD_FROM_RECOVERY = "rotated-password-1"
FORMPLAYER = fake_formplayer.FORMPLAYER
#: The released build HQ's media profile names for each Connect cc_app_id.
BUILD_IDS = {"learnapp123": "1f0e9d8c7b6a5f4e3d2c1b0a9f8e7d6c", "deliverapp456": "0b5e4d2a9c7f4e1b8a3d6c5f2e1a9b8c"}

#: HQ's public multimedia store: (media type, multimedia id, file name) -> bytes.
MEDIA_FILES = {
    ("CommCareImage", "7d14a64f451e74d2e41f2a367a5f27fd", "net_hung_up.png"): b"\x89PNG\r\n\x1a\nfake-png",
    ("CommCareImage", "3ecdb1cf4cb6e9b4c6ad32aa41105cd8", "module_icon.png"): b"\x89PNG\r\n\x1a\nicon",
    ("CommCareAudio", "aa0011223344556677889900aabbccdd", "welcome.mp3"): b"ID3" + b"a" * 97,
    ("CommCareImage", "bb0011223344556677889900aabbccdd", "logo.svg"): b"<svg xmlns='http://www.w3.org/2000/svg'/>",
}


WORK_AREA_RESTORE = (Path(__file__).parent / "fixtures" / "work_area_restore.xml").read_text()
#: The Sprouts app's released build (eu connect-demo, 2026-12-18): suite.xml and every form, for the
#: direct path (`direct.py`). Served for any build id, as HQ serves a build's files without auth.
DIRECT_FIXTURES = Path(__file__).parent / "fixtures" / "direct"
#: HQ's OpenRosa answer to a submission.
OPENROSA = b'<OpenRosaResponse xmlns="http://openrosa.org/http/response">%s</OpenRosaResponse>'

EVIL_FILE = "https://evil.example/hq/multimedia/file/CommCareImage/cc0011223344556677889900aabbccdd/elsewhere.png"


def media_suite(host: str = HQ) -> str:
    """A build's ``media_suite.xml`` as HQ writes it (shape from a real eu.commcarehq.org build)."""
    rows = []
    for (media_type, doc_id, name), folder in zip(
        MEDIA_FILES, ["commcare/image/data/question1", "commcare/image", "commcare/audio", "commcare/image"]
    ):
        rows.append(f"""  <media path="../../{folder}">
    <resource descriptor="File: {name}" lazy="false" id="media-{doc_id}-{name}" version="3">
      <location authority="local">./{folder}/{name}</location>
      <location authority="remote">{host}/hq/multimedia/file/{media_type}/{doc_id}/{name}</location>
    </resource>
  </media>""")
    # A remote location on another server is never followed.
    rows.append(f"""  <media path="../../commcare/image">
    <resource descriptor="Image File: elsewhere.png" lazy="false" id="media-x" version="1">
      <location authority="local">./commcare/image/elsewhere.png</location>
      <location authority="remote">{EVIL_FILE}</location>
    </resource>
  </media>""")
    return (
        "<?xml version='1.0' encoding='UTF-8'?>\n<suite version=\"9\" descriptor=\"Media Suite File\">\n"
        + "\n".join(rows)
        + "\n</suite>\n"
    )


def opportunity(**overrides) -> dict:
    opp = {
        "id": 77,
        "opportunity_id": OPP_UUID,
        "name": "Malaria nets",
        "description": "Distribute bed nets.",
        "short_description": "Nets",
        "organization": "demo-org",
        "start_date": "2026-11-01",
        "end_date": "2026-12-31",
        "max_visits_per_user": 20,
        "daily_max_visits_per_user": 5,
        "budget_per_visit": 3,
        "budget_per_user": 60,
        "currency": "USD",
        "is_active": True,
        "is_user_suspended": False,
        "verification_flags": {"form_submission_start": None, "form_submission_end": None},
        "payment_units": [{"name": "Household visit", "amount": 3}],
        "claim": None,
        "learn_progress": {"total_modules": 2, "completed_modules": 1},
        "deliver_progress": 0,
        "learn_app": {
            "cc_domain": "nets-learn",
            "cc_app_id": "learnapp123",
            "name": "Nets Learn",
            "description": "",
            "organization": "demo-org",
            "passing_score": 70,
            "install_url": f"{HQ}/a/nets-learn/apps/download/learnapp123/media_profile.ccpr",
            "learn_modules": [
                {"id": 1, "slug": "intro", "name": "Intro", "description": "Start here", "time_estimate": 5},
                {"id": 2, "slug": "nets", "name": "Using nets", "description": "", "time_estimate": 10},
            ],
        },
        "deliver_app": {
            "cc_domain": "nets-deliver",
            "cc_app_id": "deliverapp456",
            "name": "Nets Deliver",
            "description": "",
            "organization": "demo-org",
            "passing_score": None,
            "install_url": f"{HQ}/a/nets-deliver/apps/download/deliverapp456/media_profile.ccpr",
            "learn_modules": [],
        },
    }
    opp.update(overrides)
    return opp


class FakeServers:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.backup_code = BACKUP_CODE
        self.attempts_left = 3
        self.passwords = {USERNAME: None}  # set by recovery
        #: Passwords PersonalID answers with LOGIN_FROM_DIFFERENT_DEVICE (a phone took the account over)
        self.other_device_passwords: set[str] = set()
        self.issued = 0
        self.valid_access_tokens: set[str] = set()
        self.hq_issued = 0
        self.opportunities = [opportunity()]
        self.learn_progress = {
            "completed_modules": [{"module": 1, "date": "2026-11-02", "duration": "00:05:00", "id": 10}],
            "assessments": [],
        }
        self.delivery_progress = {
            "max_payments": 20,
            "end_date": "2026-12-31",
            "payment_accrued": 6,
            "is_user_suspended": False,
            "deliveries": [
                {
                    "id": 1,
                    "status": "approved",
                    "reason": "",
                    "visit_date": "2026-11-10",
                    "deliver_unit_name": "Household visit",
                    "deliver_unit_slug": "1",
                    "entity_id": "e1",
                    "entity_name": "House 1",
                    "flags": {},
                },
                {
                    "id": 2,
                    "status": "pending",
                    "reason": "",
                    "visit_date": "2026-11-11",
                    "deliver_unit_name": "Household visit",
                    "deliver_unit_slug": "1",
                    "entity_id": "e2",
                    "entity_name": "House 2",
                    "flags": {"gps": "Too far from the last visit"},
                },
            ],
            "payments": [
                {
                    "id": 5,
                    "payment_id": "9b0c-pay-uuid",
                    "amount": 6,
                    "date_paid": "2026-11-15",
                    "confirmed": False,
                    "confirmation_date": None,
                }
            ],
            "assigned_tasks": [],
        }
        self.claim_status = 201
        self.claim_error = None
        #: (status, error_code) Connect answers a claim with, e.g. (502, "FAILED_USER_CREATE").
        self.claim_failure: tuple[int, str] | None = None
        self.start_learn_status = 200
        self.start_learn_failure: tuple[int, str] | None = None
        #: Called (with the domain) inside HQ's token endpoint, before it answers: tests block here.
        self.hq_token_hook = None
        self._lock = threading.Lock()
        self.force_status: dict[str, int] = {}
        self.access_token_ttl = 3600
        self.hq_token_ttl = 900
        self.formplayer = fake_formplayer.FakeFormplayer()
        self.profile_status = 200
        self.profiles_served = 0
        self.media_suites_served = 0
        self.media_files_served = 0
        self.messaging = fake_messaging.FakeMessaging(self)
        #: The worker's restore (``/a/<domain>/phone/restore/``): work-area cases and others.
        self.restore_xml = WORK_AREA_RESTORE
        #: HQ's remote search (``/a/<domain>/phone/search/``): its status and body.
        self.claim_status = 201
        self.search_answer = (200, '<results id="case"/>')
        self.restore_status = 200
        self.restores_served = 0
        self.valid_hq_tokens: set[str] = set()
        #: Form submissions HQ's secure receiver took (raw multipart bodies' XML), and its answer.
        self.submissions: list[bytes] = []
        self.receiver_status = 201
        self.build_files_served = 0
        #: host -> handler, for extra servers a test plugs in (e.g. labs' own key endpoint)
        self.extra_hosts: dict = {}

    # -- plumbing ---------------------------------------------------------------------------
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def calls(self, path: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == path]

    @staticmethod
    def form(request: httpx.Request) -> dict:
        return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}

    @staticmethod
    def body(request: httpx.Request):
        return json.loads(request.content or b"null")

    def _bearer_ok(self, request) -> bool:
        auth = request.headers.get("Authorization", "")
        return auth.startswith("Bearer ") and auth[len("Bearer ") :] in self.valid_access_tokens

    def connect_calls(self) -> list[httpx.Request]:
        return [r for r in self.requests if f"{r.url.scheme}://{r.url.host}" == CONNECT]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path in self.force_status:
            return httpx.Response(self.force_status[path], json={})
        host = f"{request.url.scheme}://{request.url.host}"
        if host == PERSONALID:
            return self._personalid(request, path)
        if host == CONNECT:
            return self._connect(request, path)
        if host == HQ:
            return self._hq(request, path)
        if host == FORMPLAYER:
            return self.formplayer.handle(request)
        if host == fake_messaging.KEYS:
            return self.messaging.key(request)
        if host in self.extra_hosts:
            return self.extra_hosts[host](request)
        return httpx.Response(404)

    # -- PersonalID --------------------------------------------------------------------------
    def _personalid(self, request, path):
        if path.startswith("/messaging/"):
            return self.messaging.handle(request, path)
        if path == "/users/start_configuration":
            return httpx.Response(
                200,
                json={
                    "token": "config-session-token",
                    "required_lock": "pin",
                    "demo_user": True,
                    "toggles": {},
                    "sms_method": "personal_id",
                },
            )
        if path == "/users/recover/complete_recovery":
            if request.headers.get("Authorization") != "Bearer config-session-token":
                return httpx.Response(401, json={"error_code": "INVALID_TOKEN"})
            if self.body(request).get("backup_code") != self.backup_code:
                self.attempts_left -= 1
                return httpx.Response(200, json={"attempts_left": self.attempts_left})
            with self._lock:
                self.issued += 1
                password = f"rotated-password-{self.issued}"
            self.passwords[USERNAME] = password
            return httpx.Response(
                200, json={"username": USERNAME, "password": password, "db_key": "dbkey", "invited_user": True}
            )
        if path == "/o/token/":
            form = self.form(request)
            if form.get("client_id") != "pid-client":
                return httpx.Response(401, json={"error": "invalid_client"})
            if self.passwords.get(form.get("username")) != form.get("password"):
                if form.get("password") in self.other_device_passwords:
                    # connect-id: an old device's password once a newer device configured the account
                    return httpx.Response(
                        400,
                        json={"error": "LOGIN_FROM_DIFFERENT_DEVICE", "error_code": "LOGIN_FROM_DIFFERENT_DEVICE"},
                    )
                return httpx.Response(400, json={"error": "invalid_grant"})
            with self._lock:
                token = f"pid-access-{len(self.valid_access_tokens) + 1}"
                self.valid_access_tokens.add(token)
            return httpx.Response(
                200, json={"access_token": token, "expires_in": self.access_token_ttl, "token_type": "Bearer"}
            )
        return httpx.Response(404)

    # -- Connect -----------------------------------------------------------------------------
    def _connect(self, request, path):
        if not self._bearer_ok(request):
            return httpx.Response(401, json={"detail": "Invalid token."})
        if path == "/api/opportunity/":
            return httpx.Response(200, json=self.opportunities)
        if path == "/users/start_learn_app/":
            if self.start_learn_failure:
                status, code = self.start_learn_failure
                return httpx.Response(status, json={"error_code": code})
            if self.start_learn_status != 200:
                return httpx.Response(self.start_learn_status, text="Server Error")
            return httpx.Response(200)
        if path == f"/api/opportunity/{OPP_UUID}/learn_progress":
            return httpx.Response(200, json=self.learn_progress)
        if path == f"/api/opportunity/{OPP_UUID}/delivery_progress":
            return httpx.Response(200, json=self.delivery_progress)
        if path == f"/api/opportunity/{OPP_UUID}/claim":
            if self.claim_failure:
                status, code = self.claim_failure
                return httpx.Response(status, json={"error_code": code})
            if self.claim_error:
                return httpx.Response(400, json={"error_code": self.claim_error})
            return httpx.Response(self.claim_status, json="Opportunity is already claimed")
        if path == "/api/payment/confirm":
            payments = self.body(request).get("payments") or []
            if any(p.get("confirmed") not in ("true", "false") for p in payments):
                return httpx.Response(400, json={"error_code": "INVALID_FLAG"})
            return httpx.Response(200)
        return httpx.Response(404)

    # -- HQ ----------------------------------------------------------------------------------
    def _hq(self, request, path):
        if path == "/oauth/token/":
            form = self.form(request)
            if form.get("password") not in self.valid_access_tokens:
                return httpx.Response(400, json={"error": "invalid_grant"})
            if self.hq_token_hook:
                self.hq_token_hook(form.get("username", "").split("@")[-1].split(".")[0])
            with self._lock:
                self.hq_issued += 1
                token = f"hq-{self.hq_issued}"
                self.valid_hq_tokens.add(token)
            return httpx.Response(200, json={"access_token": token, "expires_in": self.hq_token_ttl})
        parts = path.strip("/").split("/")
        if parts[0] == "a" and parts[2:] == ["phone", "claim-case"]:
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or auth[7:] not in self.valid_hq_tokens:
                return httpx.Response(401, text="")
            return httpx.Response(self.claim_status, text="")
        if len(parts) in (4, 5) and parts[0] == "a" and parts[2:4] == ["phone", "search"]:
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or auth[7:] not in self.valid_hq_tokens:
                return httpx.Response(401, text="")
            status, content = self.search_answer
            return httpx.Response(status, content=content.encode())
        if len(parts) == 4 and parts[0] == "a" and parts[2:4] == ["phone", "restore"]:
            # The worker's OTA restore: the worker's own HQ token, as Formplayer restores.
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or auth[7:] not in self.valid_hq_tokens:
                return httpx.Response(401, text="")
            self.restores_served += 1
            if self.restore_status != 200:
                return httpx.Response(self.restore_status, text="")
            xml = self.restore_xml
            if request.url.params.get("skip_fixtures") == "true":  # as HQ: the worker's groups go too
                xml = re.sub(r"<fixture .*?</fixture>", "", xml, flags=re.S)
            return httpx.Response(200, content=xml.encode(), headers={"Content-Type": "text/xml"})
        if (
            len(parts) == 6
            and parts[0] == "a"
            and parts[2:4] == ["apps", "download"]
            and parts[5] == "media_profile.ccpr"
        ):
            # Unauthenticated, as on HQ; `latest=true` asks for the latest released build.
            domain, app_id = parts[1], parts[4]
            if request.method != "GET" or request.url.params.get("latest") != "true" or app_id not in BUILD_IDS:
                return httpx.Response(404, text="Not found")
            self.profiles_served += 1
            if self.profile_status != 200:
                return httpx.Response(self.profile_status, text="")
            profile = fake_formplayer.fixture("media_profile")
            profile = profile.replace("nets-deliver", domain).replace("deliverapp456", app_id)
            profile = profile.replace(BUILD_IDS["deliverapp456"], BUILD_IDS[app_id])
            return httpx.Response(200, content=profile.encode(), headers={"Content-Type": "application/xml"})
        if (
            len(parts) == 6
            and parts[0] == "a"
            and parts[2:4] == ["apps", "download"]
            and parts[5] == "media_suite.xml"
        ):
            if request.method != "GET" or parts[4] not in BUILD_IDS.values():
                return httpx.Response(404, text="Not found")
            self.media_suites_served += 1
            return httpx.Response(200, content=media_suite().encode(), headers={"Content-Type": "application/xml"})
        if (
            len(parts) in (6, 7)
            and parts[0] == "a"
            and parts[2:4] == ["apps", "download"]
            and (parts[5] == "suite.xml" or (len(parts) == 7 and parts[5].startswith("modules-")))
        ):
            # A build's suite and forms: unauthenticated on HQ.
            if request.method != "GET" or parts[4] not in BUILD_IDS.values():
                return httpx.Response(404, text="Not found")
            name = "suite.xml" if parts[5] == "suite.xml" else f"{parts[5]}-{parts[6]}"
            file = DIRECT_FIXTURES / name
            if not file.exists():
                return httpx.Response(404, text="Not found")
            self.build_files_served += 1
            return httpx.Response(200, content=file.read_bytes(), headers={"Content-Type": "application/xml"})
        if len(parts) == 5 and parts[0] == "a" and parts[2:4] == ["receiver", "secure"]:
            # HQ's secure receiver: the worker's own token, the form as xml_submission_file.
            auth = request.headers.get("Authorization", "")
            if request.method != "POST" or not auth.startswith("Bearer ") or auth[7:] not in self.valid_hq_tokens:
                return httpx.Response(401, text="")
            body = request.read()
            assert b'name="xml_submission_file"' in body
            start = body.index(b"<?xml")
            end = body.index(b"</data>", start) + len(b"</data>") if b"</data>" in body else body.rindex(b">") + 1
            self.submissions.append(body[start:end])
            if self.receiver_status != 201:
                return httpx.Response(
                    self.receiver_status,
                    content=OPENROSA % b'<message nature="processing_failure">InvalidCaseIndex</message>',
                )
            return httpx.Response(
                201,
                content=OPENROSA % '<message nature="submit_success">   \u221a   </message>'.encode(),
            )
        if len(parts) == 6 and parts[:3] == ["hq", "multimedia", "file"]:
            # Public on HQ: no credential may be sent.
            assert "authorization" not in request.headers
            content = MEDIA_FILES.get(tuple(parts[3:6]))
            if content is None:
                return httpx.Response(404)
            self.media_files_served += 1
            return httpx.Response(200, content=content, headers={"Content-Type": "application/octet-stream"})
        return httpx.Response(404)
