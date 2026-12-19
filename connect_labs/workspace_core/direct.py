"""Submitting a form without Formplayer, checked by the form's own contract.

THE CANONICAL COPY (connect-labs ``connect_labs/workspace_core/``; see VENDORING.md there). The
rules (ACE's design doc "Submitting CommCare forms without Formplayer", §6; labs PRs #3756, #3759)
run over a `Source`, which is all that differs between the systems that use them:

* labs (``connect_web/direct.py``, ``LabsSource``): the build's files and the worker's restore come
  from CommCare HQ over HTTP, and the form is POSTed to HQ's ``/receiver/secure/``;
* the CommCare HQ fork (``corehq/apps/workspace/hq.py``, ``HQSource``): the released build's own
  files, the cases restore would give the acting user, and ``submit_form_locally``.

This refactor over a `Source` was first written in the HQ fork and adopted here as canonical.

What keeps it honest, unchanged from labs:

* **The form is the app's own.** The XForm is read from the released build and compiled into a
  `contract.Contract`. A form the compiler can't reproduce exactly is refused
  (`FORM_NOT_DIRECT`), never approximated.
* **The case is the user's.** The suite's session datums say which case a form needs and which
  ids are new. The case must be one the user's restore holds, open, of that type.
* **The answers are checked by the form's own binds.** Only questions in the body may be
  answered; a select only with its listed values; a non-relevant question not at all. Required
  and constraint are checked as submit-all checks them. Calculates, relevance and the case and
  Connect ``deliver`` blocks come out of the same evaluation.
* **Identity is the server's.** The browser names a form (its xmlns), a case and answers, never a
  user, domain or build. The `Source` is built server-side.

This module imports nothing from Django or HQ, so its tests run without a database.
"""

from __future__ import annotations

import re
import uuid as uuidlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

from . import contract

DEVICE_ID = "commcare-workspace-direct"
APP_VERSION = "CommCare workspace direct submission"
MAX_ANSWERS = 500

FORM_NOT_DIRECT = "FORM_NOT_DIRECT"
CONTRACT_CHANGED = "CONTRACT_CHANGED"
CASE_NOT_YOURS = "CASE_NOT_YOURS"
FORM_UNKNOWN = "FORM_UNKNOWN"
INVALID = "INVALID"

XMLNS_RE = re.compile(r"^https?://[\w.\-/:]{1,200}$")
CASE_ID_RE = re.compile(r"^[A-Za-z0-9\-_]{1,64}$")
CASE_TYPE_DATUM_RE = re.compile(r"^instance\('casedb'\)/casedb/case\[@case_type='([\w\-]+)'\](?:\[@status='open'\])?$")
NS_SUITE_SESSION_VALUE = "instance('commcaresession')/session/data/"
META_LOCATION_RE = re.compile(r"^-?\d{1,3}(\.\d+)? -?\d{1,3}(\.\d+)?( -?\d+(\.\d+)?){0,2}$")


class InvalidInput(ValueError):
    """A request this path refuses; ``code`` is the API's error code (HTTP 400)."""

    def __init__(self, message: str, error_code: str = INVALID):
        super().__init__(message)
        self.message = message
        self.code = error_code


class SourceError(RuntimeError):
    """The build or the case data couldn't be read (HTTP 502-ish; never the browser's fault)."""


# ---------------------------------------------------------------------------
# Where things come from
# ---------------------------------------------------------------------------


@dataclass
class Restore:
    """Who the acting user is, and every case their restore would hold."""

    user_id: str
    username: str
    cases: list[dict]

    def case(self, case_id: str) -> dict | None:
        return next((c for c in self.cases if c["case_id"] == case_id), None)


@dataclass
class Submitted:
    accepted: bool
    message: str = ""
    form_id: str = ""


class Source(Protocol):
    """Everything the direct path reads or writes, for one user on one released build."""

    #: Identifies the build (the contract cache key). A build never changes.
    build_key: str

    def suite_xml(self) -> bytes: ...

    def xform(self, location: str) -> bytes: ...

    def restore(self) -> Restore: ...

    def submit(self, xml: bytes) -> Submitted: ...

    def form_names(self) -> dict[tuple[str, str], str]:
        """``{(module name, form name): xmlns}``, in the app's default language."""
        ...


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


def _safe_xml(content: bytes, what: str) -> ET.Element:
    if b"<!DOCTYPE" in content[:4096].upper() or b"<!ENTITY" in content:
        raise SourceError(f"{what} isn't readable.")
    return ET.fromstring(content)


def parse_suite(content: bytes) -> dict[str, FormEntry]:
    """``{xmlns: FormEntry}`` from a build's ``suite.xml``."""
    root = _safe_xml(content, "The app's suite")
    locations = {}
    for xf in root.iter("xform"):
        res = xf.find("resource")
        loc = res.find("location[@authority='remote']") if res is not None else None
        loc = loc if loc is not None else (res.find("location") if res is not None else None)
        if res is not None and loc is not None and loc.text:
            locations[res.get("id")] = loc.text.strip()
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


#: Compiled contracts by (build, form file). A build never changes, so nothing expires; the
#: bound keeps a long-lived process from growing without limit.
_CONTRACTS: dict[tuple[str, str], contract.Contract] = {}
_SUITES: dict[str, dict[str, FormEntry]] = {}
_CACHE_MAX = 256


def _remember(cache: dict, key, value):
    if len(cache) >= _CACHE_MAX:
        cache.pop(next(iter(cache)))
    cache[key] = value
    return value


def suite(src: Source) -> dict[str, FormEntry]:
    if src.build_key in _SUITES:
        return _SUITES[src.build_key]
    return _remember(_SUITES, src.build_key, parse_suite(src.suite_xml()))


def form_contract(src: Source, entry: FormEntry) -> contract.Contract:
    if not entry.location:
        raise InvalidInput("This form's file isn't in the app's build.", error_code=FORM_NOT_DIRECT)
    key = (src.build_key, entry.location)
    if key in _CONTRACTS:
        return _CONTRACTS[key]
    return _remember(_CONTRACTS, key, contract.compile_xform(src.xform(entry.location)))


def _entry(src: Source, xmlns) -> FormEntry:
    if not isinstance(xmlns, str) or not XMLNS_RE.match(xmlns):
        raise InvalidInput("Name the form by its xmlns.")
    entry = suite(src).get(xmlns)
    if entry is None:
        raise InvalidInput("The app has no such form.", error_code=FORM_UNKNOWN)
    return entry


def forms(src: Source) -> list[dict]:
    """Every form in the build, and whether it can be submitted directly."""
    out = []
    for xmlns, entry in suite(src).items():
        c = form_contract(src, entry)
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


def describe(src: Source, xmlns) -> dict:
    entry = _entry(src, xmlns)
    out = form_contract(src, entry).describe()
    out["case_type"] = entry.case_type
    out["unsupported"] = [*entry.unsupported, *out["unsupported"]]
    out["eligible"] = not out["unsupported"]
    return out


# ---------------------------------------------------------------------------
# The user's cases
# ---------------------------------------------------------------------------


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_restore(content: bytes) -> Restore:
    """A restore payload's user (``Registration``) and every case, with properties, owner and
    indices. HQSource builds `Restore` from the case store directly; this reads a captured
    restore (the tests' fixture)."""
    root = _safe_xml(content, "The restore")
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
        raise SourceError("The restore didn't say who the user is.")
    return Restore(user_id=user_id, username=username, cases=cases)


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


def public_case(c: dict) -> dict:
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


def cases(src: Source, case_types=None) -> dict:
    """The user's open cases, optionally of some types."""
    types = _clean_types(case_types)
    data = src.restore()
    rows = [c for c in data.cases if not c["closed"] and (not types or c["case_type"] in types)]
    return {"cases": [public_case(c) for c in rows]}


def case_with_family(src: Source, case_id) -> dict:
    """One of the user's cases, its parent chain and its open children."""
    if not isinstance(case_id, str) or not CASE_ID_RE.match(case_id):
        raise InvalidInput("The case id isn't valid.")
    data = src.restore()
    case = data.case(case_id)
    if case is None:
        raise InvalidInput("You have no such case.", error_code=CASE_NOT_YOURS)
    parents, seen, node = [], {case_id}, case
    while node is not None and (ref := (node.get("index") or {}).get("parent")) and ref["case_id"] not in seen:
        seen.add(ref["case_id"])
        node = data.case(ref["case_id"])
        if node is not None:
            parents.append(public_case(node))
    children = [
        public_case(c)
        for c in data.cases
        if not c["closed"] and any(r["case_id"] == case_id for r in (c.get("index") or {}).values())
    ]
    return {"case": public_case(case), "parents": parents, "children": children}


# ---------------------------------------------------------------------------
# The Sprouts screens' case-list and fill routes, by module and form name
# ---------------------------------------------------------------------------


def _xmlns_by_name(src: Source, module, form) -> str:
    if not isinstance(module, str) or not isinstance(form, str):
        raise InvalidInput("Name the module and the form.")
    xmlns = src.form_names().get((module, form))
    if not xmlns:
        raise InvalidInput(f"The app has no form '{form}' in '{module}'.", error_code=FORM_UNKNOWN)
    return xmlns


def case_list(src: Source, module, form) -> dict:
    """``{title, columns, cases: [{case_id, case_name, <property>: value, ...}]}``: the open cases a
    form in `module` opens on, read from the case store (not a Formplayer case list). A row is
    the case's properties, which is what the Sprouts screens read."""
    entry = _entry(src, _xmlns_by_name(src, module, form))
    if not entry.case_type:
        raise InvalidInput(f"'{form}' doesn't open on a case.", error_code=FORM_UNKNOWN)
    data = src.restore()
    rows, columns = [], []
    for c in data.cases:
        if c["closed"] or c["case_type"] != entry.case_type:
            continue
        row = {**c["properties"], "case_id": c["case_id"], "case_name": c["case_name"]}
        for parent_key, ref in (c.get("index") or {}).items():
            row[f"{parent_key}_case_id"] = ref["case_id"]
        rows.append(row)
        columns.extend(k for k in c["properties"] if k not in columns)
    return {"title": module, "columns": ["case_name", *columns], "cases": rows}


# ---------------------------------------------------------------------------
# Submitting
# ---------------------------------------------------------------------------


def tz_from_offset(offset_minutes) -> timezone:
    if offset_minutes in (None, ""):
        return timezone.utc
    if (
        isinstance(offset_minutes, bool)
        or not isinstance(offset_minutes, int)
        or not -14 * 60 <= offset_minutes <= 14 * 60
    ):
        raise InvalidInput("The time zone offset isn't valid.")
    return timezone(timedelta(minutes=offset_minutes))


def clean_meta_location(value) -> str | None:
    """``"lat lon [altitude [accuracy]]"`` (an XForms geopoint), range-checked; None when absent."""
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not META_LOCATION_RE.match(value.strip()):
        raise InvalidInput("The location isn't valid.")
    lat, lon = (float(x) for x in value.split()[:2])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise InvalidInput("The location isn't valid.")
    return value.strip()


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
            raise InvalidInput(f"That isn't one of your open {entry.case_type} cases.", error_code=CASE_NOT_YOURS)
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


def now() -> datetime:
    """The submission clock (tests replace it)."""
    return datetime.now(timezone.utc)


def submit(
    src: Source,
    xmlns,
    answers,
    *,
    case_id=None,
    contract_id=None,
    meta_location=None,
    tz_offset_minutes=None,
    max_answers: int = MAX_ANSWERS,
) -> dict:
    """Check and submit one form: ``{submitted, message, form_id, case_transactions}`` or
    ``{submitted: false, errors, message}``. Nothing reaches the receiver unless the contract
    accepts it."""
    if not isinstance(answers, dict) or len(answers) > max_answers:
        raise InvalidInput("The answers aren't valid.")
    location = clean_meta_location(meta_location)
    tz = tz_from_offset(tz_offset_minutes)
    entry = _entry(src, xmlns)
    c = form_contract(src, entry)
    if contract_id is not None and contract_id != c.sha256[:16]:
        raise InvalidInput("The app has a new release since this page loaded; reload it.", error_code=CONTRACT_CHANGED)
    data = src.restore()
    try:
        form = build(c, entry, data, answers, case_id=case_id, now=now(), tz=tz, meta_location=location)
    except contract.ContractError as exc:
        return {"submitted": False, "errors": exc.errors, "message": exc.message}
    result = src.submit(form.xml())
    if not result.accepted:
        return {
            "submitted": False,
            "errors": {},
            "message": result.message or "CommCare refused the form; nothing was saved.",
        }
    form_id = result.form_id or next((n.text for n in contract._walk(form.doc) if n.name == "instanceID"), "")
    return {
        "submitted": True,
        "message": result.message or f"'{c.name}' saved.",
        "form_id": form_id,
        "case_transactions": form.case_transactions(),
    }


def fill(src: Source, module, form, answers, *, case_id=None, tz_offset_minutes=None) -> dict:
    """The Sprouts screens' fill-form route (``{module, form, case_id, answers}``), which on labs
    went through Formplayer. Here it is `submit` on the form named, so it gets the same contract
    check. ``{submitted, message, errors?}``."""
    out = submit(src, _xmlns_by_name(src, module, form), answers, case_id=case_id, tz_offset_minutes=tz_offset_minutes)
    return {k: v for k, v in out.items() if k in ("submitted", "message", "errors", "form_id")}
