"""Submitting a form straight to CommCare HQ's receiver, without Formplayer.

The form player and the headless API (`headless.py`) send every form through Formplayer, which runs
the form's own logic. This path builds the submission on labs instead and POSTs it to HQ, so a
custom screen (Sprouts' hearing Follow-Up) can save in one request. What keeps it honest:

* **Identity is the server's**, as on every Connect Web route: the opportunity must be in the
  checked-out worker's own list (a deliver app needs a claim), and the HQ server, domain, build,
  HQ user and token come from `formplayer.target_for` / `service.hq_token`. The browser names a
  form (its xmlns), a case and answers; never a user, domain, build or token.
* **The form is the app's own**: the XForm is read from the released build by id
  (``apps/download/<build>/suite.xml`` and ``modules-N/forms-M.xml``, no auth, as the media profile
  is) and compiled into a `contract.Contract`. A form the compiler can't reproduce exactly is
  refused (`FORM_NOT_DIRECT`), never approximated.
* **The case is the worker's**: the suite's session datums say which case a form needs
  (``case[@case_type='hearing_followup'][@status='open']``) and which ids are new (``uuid()``); the
  case must be one the worker's restore holds, open, of that type. New case ids are minted here.
* **The answers are checked by the form's own binds** (`contract.Form`): only questions in the
  body may be answered, a select only with its listed values, a non-relevant question not at
  all; required and constraint as submit-all checks them; calculates, relevance and the case and
  Connect ``deliver`` blocks come out of the same evaluation.
* **The submission** goes to ``<hq>/a/<domain>/receiver/secure/<build_id>/`` with the worker's
  bearer token (the secure receiver: the plain one ignores a bearer, formplayer patch 0001), as
  ``xml_submission_file``. HQ's answer is passed on; a 201 is success.

The differential test (``tests/test_direct_differential.py``) holds this to Formplayer: the same
answers through Formplayer (captured live) and through `contract.Form` give the same instance.
"""

from __future__ import annotations

import logging
import re
import uuid as uuidlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from django.views.decorators.debug import sensitive_variables

from . import cache as lcache
from . import contract, formplayer, http, media, service, work_areas
from .errors import HQError, InvalidInput

logger = logging.getLogger(__name__)

DEVICE_ID = "connect-web-direct"
APP_VERSION = "Connect Web direct submission (labs)"
#: Largest suite.xml / XForm read from a build.
MAX_BUILD_FILE = 4 * 1024 * 1024
#: A build never changes: its compiled files are kept a day.
BUILD_FILES_TTL = 24 * 3600
#: The submission's own budget (HQ processes the form before answering).
SUBMIT_BUDGET = 60

FORM_NOT_DIRECT = "FORM_NOT_DIRECT"
CONTRACT_CHANGED = "CONTRACT_CHANGED"
CASE_NOT_YOURS = "CASE_NOT_YOURS"
FORM_UNKNOWN = "FORM_UNKNOWN"

XMLNS_RE = re.compile(r"^https?://[\w.\-/:]{1,200}$")
CASE_ID_RE = re.compile(r"^[A-Za-z0-9\-_]{1,64}$")
CASE_TYPE_DATUM_RE = re.compile(r"^instance\('casedb'\)/casedb/case\[@case_type='([\w\-]+)'\](?:\[@status='open'\])?$")
NS_SUITE_SESSION_VALUE = "instance('commcaresession')/session/data/"


# ---------------------------------------------------------------------------
# The build: which forms it has, what each needs, and each one's contract
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FormEntry:
    xmlns: str
    location: str  # ./modules-2/forms-0.xml
    command: str  # m2-f0
    case_type: str | None  # the case the form opens on, or None
    new_ids: tuple[str, ...]  # session datums minted with uuid()
    unsupported: tuple[str, ...]


def parse_suite(content: bytes) -> dict[str, FormEntry]:
    """``{xmlns: FormEntry}`` from a build's ``suite.xml``."""
    if b"<!DOCTYPE" in content[:4096].upper() or b"<!ENTITY" in content:
        raise HQError("The app's suite isn't readable.")
    root = ET.fromstring(content)
    locations = {}
    for xf in root.iter("xform"):
        res = xf.find("resource")
        loc = res.find("location[@authority='remote']") if res is not None else None
        loc = loc if loc is not None else (res.find("location") if res is not None else None)
        if res is not None and loc is not None and loc.text:
            locations[res.get("id")] = loc.text.strip()
    by_command: dict[str, str] = {}
    for menu in root.iter("menu"):
        for cmd in menu.iter("command"):
            by_command.setdefault(cmd.get("id"), "")
    out = {}
    for entry in root.iter("entry"):
        xmlns = entry.findtext("form")
        command = entry.find("command")
        if not xmlns or command is None:
            continue
        case_type, new_ids, unsupported = None, [], []
        datums = [d for d in entry.iter() if d.tag in ("datum", "instance-datum", "query", "remote-request")]
        for d in datums:
            if d.tag != "datum":
                unsupported.append(f"a {d.tag} step")
                continue
            if d.get("function") == "uuid()":
                new_ids.append(d.get("id"))
            elif d.get("nodeset"):
                m = CASE_TYPE_DATUM_RE.match(d.get("nodeset").strip())
                if not m or d.get("id") != "case_id" or (d.get("value") or "") != "./@case_id":
                    unsupported.append(f"case selection {d.get('id')}: {d.get('nodeset')}")
                elif case_type and case_type != m.group(1):
                    unsupported.append("two case selections")
                else:
                    case_type = m.group(1)
            elif (d.get("value") or "") == NS_SUITE_SESSION_VALUE + (d.get("id") or ""):
                continue  # a case-list-first module re-stating the chosen case
            else:
                unsupported.append(f"session value {d.get('id')}")
        # The form's file: the entry's command is m<i>-f<j>; the suite's xform resources are in order.
        out[xmlns] = FormEntry(
            xmlns=xmlns,
            location=_location_for(command.get("id"), locations),
            command=command.get("id"),
            case_type=case_type,
            new_ids=tuple(new_ids),
            unsupported=tuple(unsupported),
        )
    return out


def _location_for(command_id: str, locations: dict[str, str]) -> str:
    m = re.match(r"^m(\d+)-f(\d+)$", command_id or "")
    if not m:
        return ""
    wanted = f"./modules-{m.group(1)}/forms-{m.group(2)}.xml"
    return wanted if wanted in locations.values() else ""


def _build_url(target: formplayer.AppTarget, path: str) -> str:
    return (
        f"{target.hq_base.rstrip('/')}/a/{quote(target.domain, safe='')}/apps/download/"
        f"{quote(target.build_id, safe='')}/{path.lstrip('./')}"
    )


def _build_key(target: formplayer.AppTarget, what: str) -> str:
    return f"{lcache.PREFIX}:direct:{urlsplit(target.hq_base).netloc}:{target.domain}:{target.build_id}:{what}"


def suite(target: formplayer.AppTarget) -> dict[str, FormEntry]:
    key = _build_key(target, "suite")
    cached = lcache._get(key)
    if isinstance(cached, dict):
        return cached
    entries = parse_suite(media._get_bounded(_build_url(target, "suite.xml"), MAX_BUILD_FILE, "the app's suite"))
    lcache._set(key, entries, BUILD_FILES_TTL)
    return entries


def form_contract(target: formplayer.AppTarget, entry: FormEntry) -> contract.Contract:
    if not entry.location:
        raise InvalidInput("This form's file isn't in the app's build.", error_code=FORM_NOT_DIRECT)
    key = _build_key(target, f"xform:{entry.location}")
    raw = lcache._get(key)
    if not isinstance(raw, bytes):
        raw = media._get_bounded(_build_url(target, entry.location), MAX_BUILD_FILE, "the form")
        lcache._set(key, raw, BUILD_FILES_TTL)
    return contract.compile_xform(raw)


def _entry(target, xmlns) -> FormEntry:
    if not isinstance(xmlns, str) or not XMLNS_RE.match(xmlns):
        raise InvalidInput("Name the form by its xmlns.")
    entry = suite(target).get(xmlns)
    if entry is None:
        raise InvalidInput("The app has no such form.", error_code=FORM_UNKNOWN)
    return entry


def forms(session, opportunity_id: str, app_kind: str = "deliver") -> list[dict]:
    """Every form in the worker's build, and whether it can be submitted directly."""
    target = formplayer.target_for(session, opportunity_id, app_kind)
    out = []
    for xmlns, entry in suite(target).items():
        c = form_contract(target, entry)
        reasons = [*entry.unsupported, *c.unsupported]
        out.append(
            {
                "xmlns": xmlns,
                "name": c.name,
                "command": entry.command,
                "case_type": entry.case_type,
                "creates_new_ids": list(entry.new_ids),
                "direct": not reasons,
                "unsupported": reasons,
                "contract": c.sha256[:16],
            }
        )
    return out


def describe(session, opportunity_id: str, xmlns: str, app_kind: str = "deliver") -> dict:
    target = formplayer.target_for(session, opportunity_id, app_kind)
    entry = _entry(target, xmlns)
    c = form_contract(target, entry)
    out = c.describe()
    out["case_type"] = entry.case_type
    out["unsupported"] = [*entry.unsupported, *out["unsupported"]]
    out["eligible"] = not out["unsupported"]
    return out


# ---------------------------------------------------------------------------
# The worker's restore: who they are on HQ, and their cases
# ---------------------------------------------------------------------------


@dataclass
class Restore:
    user_id: str
    username: str
    cases: list[dict]

    def case(self, case_id: str) -> dict | None:
        return next((c for c in self.cases if c["case_id"] == case_id), None)


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_restore(content: bytes) -> Restore:
    """The worker's HQ user id and username (the restore's ``Registration``) and every case, with
    its properties, owner and indices."""
    if b"<!DOCTYPE" in content[:4096].upper() or b"<!ENTITY" in content:
        raise HQError("The worker's data from CommCare HQ isn't readable.")
    root = ET.fromstring(content)
    user_id = username = ""
    cases = []
    for el in root.iter():
        name = _local(el.tag)
        if name == "Registration":
            for c in el:
                if _local(c.tag) == "uuid":
                    user_id = (c.text or "").strip()
                elif _local(c.tag) == "username":
                    username = (c.text or "").strip()
        elif name == "case" and el.get("case_id"):
            case = {
                "case_id": el.get("case_id"),
                "case_type": "",
                "case_name": "",
                "owner_id": "",
                "properties": {},
                "index": {},
                "closed": False,
            }
            for block in el:
                kind = _local(block.tag)
                if kind == "close":
                    case["closed"] = True
                for f in block:
                    key, value = _local(f.tag), (f.text or "").strip()
                    if kind in ("create", "update"):
                        if key in ("case_type", "case_name", "owner_id"):
                            case[key] = value
                        else:
                            case["properties"][key] = value
                    elif kind == "index":
                        case["index"][key] = {
                            "case_id": value,
                            "case_type": f.get("case_type", ""),
                            "relationship": f.get("relationship", "child"),
                        }
            cases.append(case)
    if not user_id:
        raise HQError("CommCare HQ's restore didn't say who the worker is.")
    return Restore(user_id=user_id, username=username, cases=cases)


@sensitive_variables("token")
def restore(session, target: formplayer.AppTarget) -> Restore:
    token = service.hq_token(session, target.domain, target.hq_base)
    return parse_restore(work_areas.fetch_restore(target.hq_base, target.domain, token))


def cases(session, opportunity_id: str, case_types: list[str] | None = None, app_kind: str = "deliver") -> dict:
    """The worker's open cases (optionally of some types) straight from HQ's restore."""
    target = formplayer.target_for(session, opportunity_id, app_kind)
    types = _clean_types(case_types)
    data = restore(session, target)
    rows = [c for c in data.cases if not c["closed"] and (not types or c["case_type"] in types)]
    return {"cases": [_public_case(c) for c in rows]}


def case_with_family(session, opportunity_id: str, case_id: str, app_kind: str = "deliver") -> dict:
    """One case of the worker's, its parent chain and its open children (e.g. a follow-up, its baby,
    and its contact log)."""
    if not isinstance(case_id, str) or not CASE_ID_RE.match(case_id):
        raise InvalidInput("The case id isn't valid.")
    target = formplayer.target_for(session, opportunity_id, app_kind)
    data = restore(session, target)
    case = data.case(case_id)
    if case is None:
        raise InvalidInput("The worker has no such case.", error_code=CASE_NOT_YOURS)
    parents, seen, node = [], {case_id}, case
    while node is not None and (ref := (node.get("index") or {}).get("parent")) and ref["case_id"] not in seen:
        seen.add(ref["case_id"])
        node = data.case(ref["case_id"])
        if node is not None:
            parents.append(_public_case(node))
    children = [
        _public_case(c)
        for c in data.cases
        if not c["closed"] and any(r["case_id"] == case_id for r in (c.get("index") or {}).values())
    ]
    return {"case": _public_case(case), "parents": parents, "children": children}


def _public_case(c: dict) -> dict:
    return {
        "case_id": c["case_id"],
        "case_type": c["case_type"],
        "case_name": c["case_name"],
        "properties": c["properties"],
        "index": {
            k: {"case_id": v["case_id"], "case_type": v["case_type"]} for k, v in (c.get("index") or {}).items()
        },
        "closed": c["closed"],
    }


def _clean_types(types) -> list[str]:
    if types in (None, "", []):
        return []
    if isinstance(types, str):
        types = [types]
    if (
        not isinstance(types, list)
        or len(types) > 20
        or not all(isinstance(t, str) and re.match(r"^[\w\-]{1,64}$", t) for t in types)
    ):
        raise InvalidInput("The case types aren't valid.")
    return types


# ---------------------------------------------------------------------------
# Submitting
# ---------------------------------------------------------------------------


def _tz(offset_minutes) -> timezone:
    if offset_minutes in (None, ""):
        return timezone.utc
    if (
        isinstance(offset_minutes, bool)
        or not isinstance(offset_minutes, int)
        or not -14 * 60 <= offset_minutes <= 14 * 60
    ):
        raise InvalidInput("The time zone offset isn't valid.")
    return timezone(timedelta(minutes=offset_minutes))


def build(
    c: contract.Contract,
    entry: FormEntry,
    data: Restore,
    answers: dict,
    *,
    case_id: str | None,
    now: datetime,
    tz: timezone = timezone.utc,
    meta_location: str | None = None,
    new_id=lambda: str(uuidlib.uuid4()),
) -> contract.Form:
    """The submission for `answers` on `case_id`, checked; raises `ContractError` / `InvalidInput`."""
    reasons = [*entry.unsupported, *c.unsupported]
    if reasons:
        raise InvalidInput("This form can't be submitted directly: " + "; ".join(reasons), error_code=FORM_NOT_DIRECT)
    session_data: dict[str, str] = {}
    if entry.case_type:
        if not isinstance(case_id, str) or not CASE_ID_RE.match(case_id):
            raise InvalidInput("This form needs a case.")
        case = data.case(case_id)
        if case is None or case["closed"] or case["case_type"] != entry.case_type:
            raise InvalidInput(
                f"That isn't one of the worker's open {entry.case_type} cases.", error_code=CASE_NOT_YOURS
            )
        session_data["case_id"] = case_id
    elif case_id not in (None, ""):
        raise InvalidInput("This form doesn't open on a case.")
    for name in entry.new_ids:
        session_data[name] = new_id()
    session = contract.Session(
        user_id=data.user_id,
        username=data.username,
        device_id=DEVICE_ID,
        app_version=APP_VERSION,
        data=session_data,
        casedb=contract.casedb(data.cases),
        now=now,
        tz=tz,
        uuid=new_id,
    )
    form = contract.Form(c, session)
    form.answer(answers)
    form.validate()
    form.finalize(meta_location)
    return form


@sensitive_variables("token")
def post_to_receiver(target: formplayer.AppTarget, token: str, xml: bytes) -> tuple[bool, str, int]:
    """POST one instance to HQ's secure receiver: ``(accepted, HQ's message, status)``."""
    domain, build = quote(target.domain, safe=""), quote(target.build_id, safe="")
    url = f"{target.hq_base.rstrip('/')}/a/{domain}/receiver/secure/{build}/"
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
        if _local(el.tag) == "message":
            return " ".join((el.text or "").split())[:500]
    return ""


@sensitive_variables("token")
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
    if not isinstance(answers, dict) or len(answers) > formplayer.MAX_ANSWERS:
        raise InvalidInput("The answers aren't valid.")
    location = formplayer.clean_meta_location(meta_location)
    tz = _tz(tz_offset_minutes)
    target = formplayer.target_for(session, opportunity_id, app_kind)
    entry = _entry(target, xmlns)
    c = form_contract(target, entry)
    if contract_id is not None and contract_id != c.sha256[:16]:
        raise InvalidInput("The app has a new release since this page loaded; reload it.", error_code=CONTRACT_CHANGED)
    data = restore(session, target)
    try:
        form = build(
            c, entry, data, answers, case_id=case_id, now=datetime.now(timezone.utc), tz=tz, meta_location=location
        )
    except contract.ContractError as exc:
        return {"submitted": False, "errors": exc.errors, "message": exc.message}
    xml = form.xml()
    token = service.hq_token(session, target.domain, target.hq_base)
    accepted, message, status = post_to_receiver(target, token, xml)
    form_id = next((n.text for n in contract._walk(form.doc) if n.name == "instanceID"), "")
    if not accepted:
        logger.warning("connect_web direct: HQ refused a %s submission (HTTP %s)", c.name, status)
        return {
            "submitted": False,
            "errors": {},
            "message": message or f"CommCare HQ refused the form (HTTP {status}); nothing was saved.",
        }
    logger.info("connect_web direct: form submitted for opportunity %s (%s)", target.opportunity_id, c.name)
    service.form_submitted(session, target.opportunity_id, app_kind)
    return {
        "submitted": True,
        "message": message or f"'{c.name}' saved.",
        "form_id": form_id,
        "case_transactions": form.case_transactions(),
    }
