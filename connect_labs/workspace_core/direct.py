"""Submitting a form without Formplayer, checked by the form's own contract.

Everything this module reads or writes goes through a `source.Source`: the released build's own
files, the cases restore gives the user, and HQ's receiver.

What keeps it honest:

* **The form is the app's own.** The XForm is read from the released build and compiled into a
  `contract.Contract`. A form the compiler can't reproduce exactly is refused
  (`FORM_NOT_DIRECT`), never approximated.
* **The case is the user's.** The app's suite says what is chosen before a form opens and which ids are
  new (`suite`). What the browser chose must be in the list the app would offer this user.
* **The answers are checked by the form's own binds.** Only questions in the body may be
  answered; a select only with its listed values; a non-relevant question not at all. Required
  and constraint are checked as submit-all checks them. Calculates, relevance and the case and
  Connect ``deliver`` blocks come out of the same evaluation.
* **Identity is the server's.** The browser names a form (its xmlns), a case and answers, never a
  user, domain or build. The `Source` is built server-side.

This module imports nothing from Django, HQ or labs, so its tests run without a database.
"""

from __future__ import annotations

import re
import uuid as uuidlib
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from . import contract, xpath
from .casedb import casedb
from .cases import Restore, found_case, local, parse_restore, public_case
from .errors import CASE_NOT_YOURS, CONTRACT_CHANGED, FORM_NOT_DIRECT, FORM_UNKNOWN, InvalidInput, SourceError
from .files import File
from .form import Form, Session, walk
from .source import Cases, Source, Submitted
from .suite import FormEntry, go_through, parse_suite

#: What a submission's ``meta`` names as its device and app version, so HQ's data shows which forms
#: came this way.
DEVICE_ID = "connect-web-direct"
APP_VERSION = "Connect Web direct submission (labs)"
MAX_ANSWERS = 500

XMLNS_RE = re.compile(r"^https?://[\w.\-/:]{1,200}$")
LANGUAGE_RE = re.compile(r"^[\w-]{1,20}$")
CASE_ID_RE = re.compile(r"^[A-Za-z0-9\-_]{1,64}$")
_NUM = r"-?\d{1,3}(?:\.\d{1,12})?"
#: ``lat lon [altitude [accuracy]]``; `clean_meta_location` range-checks lat and lon.
META_LOCATION_RE = re.compile(
    rf"^({_NUM}) ({_NUM})(?: (-?\d{{1,6}}(?:\.\d{{1,6}})?)(?: (\d{{1,7}}(?:\.\d{{1,6}})?))?)?$"
)


# ---------------------------------------------------------------------------
# The build: which forms it has, what each needs, and each one's contract
# ---------------------------------------------------------------------------


#: Compiled contracts by (build, form file, language). A build never changes, so nothing expires; the
#: bound keeps a long-lived process from growing without limit.
_CONTRACTS: dict[tuple[str, str, str | None], contract.Contract] = {}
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


def form_contract(src: Source, entry: FormEntry, language: str | None = None) -> contract.Contract:
    if not entry.location:
        raise InvalidInput("This form's file isn't in the app's build.", error_code=FORM_NOT_DIRECT)
    if language is not None and not (isinstance(language, str) and LANGUAGE_RE.match(language)):
        raise InvalidInput("The language isn't valid.")
    key = (src.build_key, entry.location, language)
    if key in _CONTRACTS:
        return _CONTRACTS[key]
    try:
        compiled = contract.compile_xform(src.xform(entry.location), language)
    except (ValueError, ET.ParseError):
        # Not an XForm at all (a DTD, no model, not XML): the build is broken, not the request.
        raise SourceError(f"The form {entry.location} isn't readable.") from None
    return _remember(_CONTRACTS, key, compiled)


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
        try:
            c = form_contract(src, entry)
        except (InvalidInput, SourceError) as exc:
            # One form that can't be read or compiled is listed as not direct; the rest still are.
            reason = exc.message if isinstance(exc, InvalidInput) else str(exc)
            out.append(
                {
                    "xmlns": xmlns,
                    "name": "",
                    "command": entry.command,
                    "case_type": entry.case_type,
                    "creates_new_ids": list(entry.new_ids),
                    "direct": False,
                    "unsupported": [*entry.unsupported, reason],
                    "contract": "",
                }
            )
            continue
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


def describe(src: Source, xmlns, language=None) -> dict:
    entry = _entry(src, xmlns)
    out = form_contract(src, entry, language).describe()
    out["case_type"] = entry.case_type
    out["session"] = entry.describe()
    out["unsupported"] = [*entry.unsupported, *out["unsupported"]]
    out["eligible"] = not out["unsupported"]
    return out


# ---------------------------------------------------------------------------
# The user's cases
# ---------------------------------------------------------------------------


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


def cases(src: Source, case_types=None) -> dict:
    """The user's open cases, optionally of some types."""
    types = _clean_types(case_types)
    rows = [c for c in src.cases().find(closed=False) if not types or c["case_type"] in types]
    return {"cases": [public_case(c) for c in rows]}


def case_with_family(src: Source, case_id) -> dict:
    """One of the user's cases, its parent chain and its open children."""
    if not isinstance(case_id, str) or not CASE_ID_RE.match(case_id):
        raise InvalidInput("The case id isn't valid.")
    data = src.cases()
    case = data.case(case_id)
    if case is None:
        raise InvalidInput("You have no such case.", error_code=CASE_NOT_YOURS)
    parents, seen, node = [], {case_id}, case
    while node is not None and (ref := (node.get("index") or {}).get("parent")) and ref["case_id"] not in seen:
        seen.add(ref["case_id"])
        node = data.case(ref["case_id"])
        if node is not None:
            parents.append(public_case(node))
    children = [public_case(c) for c in data.find(closed=False, index=(None, case_id))]
    return {"case": public_case(case), "parents": parents, "children": children}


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


def clean_width(value) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 100_000:
        raise InvalidInput("The window width isn't valid.")
    return str(value)


class _Way:
    """What a form's steps need from outside them (`suite.go_through`)."""

    def __init__(self, src: Source, data: Cases, language: str):
        self.src, self.data, self.language = src, data, language
        self.found: dict[str, dict] = {}

    def search(self, *args) -> ET.Element:
        results = self.src.form_search(*args)
        for el in results:
            if local(el.tag) == "case":
                case = found_case(el)
                self.found[case["case_id"]] = case
        return results

    def lend(self, case_ids: list[str]) -> None:
        self.data.lend([self.found[i] for i in case_ids if i in self.found])

    def say(self, text_id: str) -> str:
        return (self.src.strings(self.language).get(text_id) or "") if text_id else ""


def _session(c: contract.Contract, data: Cases, *, now, tz, meta_location, new_id, src, window_width) -> Session:
    return Session(
        user_id=data.user_id,
        username=data.username,
        device_id=DEVICE_ID,
        app_version=APP_VERSION,
        data={},
        casedb=casedb(data),
        now=now,
        tz=tz,
        uuid=new_id,
        language=c.language,
        window_width=window_width,
        here=meta_location or "",
        user_data=src.user_data(),
        outside=src.outside,
        fetch=src.fetch,
    )


def open_form(
    src: Source,
    c: contract.Contract,
    entry: FormEntry,
    data: Cases,
    *,
    case_id: str | None,
    now: datetime,
    tz: timezone = timezone.utc,
    meta_location: str | None = None,
    new_id=lambda: str(uuidlib.uuid4()),
    window_width: str = "",
    session: dict | None = None,
    files: dict[str, File] | None = None,
) -> Form:
    """The form opened for this user, on `case_id` when it needs a case, after the app's steps with what
    `session` says for them; raises `InvalidInput`."""
    reasons = [*entry.unsupported, *c.unsupported]
    if reasons:
        raise InvalidInput("This form can't be submitted directly: " + "; ".join(reasons), error_code=FORM_NOT_DIRECT)
    if case_id not in (None, ""):
        if entry.main is None:
            raise InvalidInput("This form doesn't open on a case.")
        if (
            session is not None
            and not isinstance(session, dict)
            or (session or {}).get(entry.main.id, case_id) != case_id
        ):
            raise InvalidInput("The form's session isn't valid.")
        session = {**(session or {}), entry.main.id: case_id}
    start = _session(
        c, data, now=now, tz=tz, meta_location=meta_location, new_id=new_id, src=src, window_width=window_width
    )
    opened = go_through(entry, start, session, _Way(src, data, c.language))
    opened.session.files = files
    form = Form(c, opened.session)
    form.claims = opened.claims
    return form


def now() -> datetime:
    """The submission clock (tests replace it)."""
    return datetime.now(timezone.utc)


def _opened(
    src: Source,
    xmlns,
    answers,
    *,
    case_id,
    contract_id,
    meta_location,
    tz_offset_minutes,
    language,
    window_width,
    session,
    files,
    max_answers=MAX_ANSWERS,
) -> Form:
    """The form a request names, opened for its answers."""
    if not isinstance(answers, dict) or len(answers) > max_answers:
        raise InvalidInput("The answers aren't valid.")
    entry = _entry(src, xmlns)
    c = form_contract(src, entry, language)
    if contract_id is not None and contract_id != c.sha256[:16]:
        raise InvalidInput("The app has a new release since this page loaded; reload it.", error_code=CONTRACT_CHANGED)
    return open_form(
        src,
        c,
        entry,
        src.cases(),
        case_id=case_id,
        now=now(),
        tz=tz_from_offset(tz_offset_minutes),
        meta_location=clean_meta_location(meta_location),
        window_width=clean_width(window_width),
        session=session,
        files=files,
    )


def submit(
    src: Source,
    xmlns,
    answers,
    *,
    case_id=None,
    contract_id=None,
    meta_location=None,
    tz_offset_minutes=None,
    language=None,
    window_width=None,
    session=None,
    files=None,
    max_answers=MAX_ANSWERS,
) -> dict:
    """Check and submit one form: ``{submitted, message, form_id, case_transactions}`` or
    ``{submitted: false, errors, message}``. Nothing reaches the receiver unless the contract
    accepts it."""
    try:
        form = _opened(
            src,
            xmlns,
            answers,
            case_id=case_id,
            contract_id=contract_id,
            meta_location=meta_location,
            tz_offset_minutes=tz_offset_minutes,
            language=language,
            window_width=window_width,
            session=session,
            files=files or {},
            max_answers=max_answers,
        )
        form.answer(answers)
        form.validate()
        form.finalize(clean_meta_location(meta_location))
    except contract.ContractError as exc:
        return {"submitted": False, "errors": exc.errors, "message": exc.message}
    except xpath.EvalError:
        # The form's own logic failed on these answers: refused like any other answer it won't take.
        return {
            "submitted": False,
            "errors": {},
            "message": "The form's logic couldn't be worked out for these answers; nothing was saved.",
        }
    if form.claims:
        src.claim(form.claims)
    result = src.submit(form.xml(), form.attachments())
    if not result.accepted:
        return {
            "submitted": False,
            "errors": {},
            "message": result.message or "CommCare refused the form; nothing was saved.",
        }
    form_id = next((n.text for n in walk(form.doc) if n.name == "instanceID"), "")
    return {
        "submitted": True,
        "message": result.message or f"'{form.contract.name}' saved.",
        "form_id": form_id,
        "case_transactions": form.case_transactions(),
    }


def check(src: Source, xmlns, answers, *, max_answers=MAX_ANSWERS, **given) -> dict:
    """What the form makes of the answers so far (`Form.check`), taking what `submit` takes. Saves
    nothing. An answer can name a file that isn't sent: only a save needs the file."""
    given = {
        k: given.get(k)
        for k in (
            "case_id",
            "contract_id",
            "meta_location",
            "tz_offset_minutes",
            "language",
            "window_width",
            "session",
        )
    }
    try:
        return {
            **_opened(src, xmlns, answers, **given, files=None, max_answers=max_answers).check(answers),
            "message": "",
        }
    except contract.ContractError as exc:
        return {"questions": {}, "choices": {}, "errors": exc.errors, "message": exc.message}


def form_search(src: Source, xmlns, session, step, *, tz_offset_minutes=None, language=None) -> dict:
    """Run one of the searches a form opens from, with what the person typed: ``{cases, related}``. ``cases``
    are those the form can open on; ``related`` came with them (parents, say)."""
    entry = _entry(src, xmlns)
    c = form_contract(src, entry, language)
    given = session if isinstance(session, dict) else {}
    if step not in [s["id"] for s in entry.describe() if s["kind"] == "search"]:
        raise InvalidInput(f"The form has no search {step!r}.")
    data = src.cases()
    start = _session(c, data, now=now(), tz=tz_from_offset(tz_offset_minutes), meta_location=None,
                     new_id=lambda: str(uuidlib.uuid4()), src=src, window_width="")  # fmt: skip
    results, offered = go_through(entry, start, {step: {}, **given}, _Way(src, data, c.language), stop_at=step)
    found = [found_case(el) for el in results if local(el.tag) == "case"]
    choose = set(offered)
    return {"cases": [public_case(c) for c in found if c["case_id"] in choose],
            "related": [public_case(c) for c in found if c["case_id"] not in choose]}  # fmt: skip


__all__ = [
    "CASE_NOT_YOURS",
    "CONTRACT_CHANGED",
    "FORM_NOT_DIRECT",
    "FORM_UNKNOWN",
    "InvalidInput",
    "Restore",
    "Source",
    "SourceError",
    "Submitted",
    "case_with_family",
    "cases",
    "check",
    "clean_meta_location",
    "describe",
    "form_search",
    "forms",
    "parse_restore",
    "submit",
]
