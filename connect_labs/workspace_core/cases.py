"""A user's cases as the package holds them, and reading them from what CommCare HQ sends.

A case is a dict: ``case_id``, ``case_type``, ``case_name``, ``owner_id``, ``properties``,
``index`` (``{name: {case_id, case_type}}``) and ``closed``.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, field

from .errors import SourceError


def local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def safe_xml(content: bytes, what: str) -> ET.Element:
    if b"<!DOCTYPE" in content[:4096].upper() or b"<!ENTITY" in content:
        raise SourceError(f"{what} declares a DTD.")
    try:
        return ET.fromstring(content)
    except ET.ParseError:
        raise SourceError(f"{what} isn't readable XML.") from None


def matches(c: dict, case_type=None, closed=None, owner_id=None, index=None) -> bool:
    return (
        case_type in (None, c["case_type"])
        and closed in (None, c["closed"])
        and owner_id in (None, c["owner_id"])
        and (
            index is None
            or any(
                ref["case_id"] == index[1] and index[0] in (None, name) for name, ref in (c.get("index") or {}).items()
            )
        )
    )


@dataclass
class Restore:
    """`Cases` held in memory: a user's restore."""

    user_id: str
    username: str
    cases: list[dict]
    #: Names this sync to HQ, which can then send only what changed since (`caseload`).
    sync_token: str = ""
    #: What HQ knows of the user besides their name (``Registration/user_data``).
    user_data: dict[str, str] = field(default_factory=dict)

    def case(self, case_id: str) -> dict | None:
        return next((c for c in self.cases if c["case_id"] == case_id), None)

    def find(self, case_id=None, **known) -> list[dict]:
        return [c for c in self.cases if case_id in (None, c["case_id"]) and matches(c, **known)]

    def lend(self, cases: list[dict]) -> None:
        held = {c["case_id"] for c in self.cases}
        self.cases = [*self.cases, *(c for c in cases if c["case_id"] not in held)]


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


# ---------------------------------------------------------------------------
# Reading a restore
# ---------------------------------------------------------------------------


def parse_restore(content: bytes) -> Restore:
    """A restore's user (``Registration``) and every case, with properties, owner and indices."""
    root = safe_xml(content, "The restore")
    user_id = username = sync_token = ""
    user_data: dict[str, str] = {}
    cases = []
    for el in root.iter():
        name = local(el.tag)
        if name == "restore_id":
            sync_token = (el.text or "").strip()
        elif name == "Registration":
            for c in el:
                if local(c.tag) == "uuid":
                    user_id = (c.text or "").strip()
                elif local(c.tag) == "username":
                    username = (c.text or "").strip()
                elif local(c.tag) == "user_data":
                    user_data = {d.get("key", ""): d.text or "" for d in c if d.get("key")}
        elif name == "case" and el.get("case_id"):
            cases.append(_restored_case(el))
    if not user_id:
        raise SourceError("The restore didn't say who the user is.")
    return Restore(user_id=user_id, username=username, cases=cases, sync_token=sync_token, user_data=user_data)


def _restored_case(el: ET.Element) -> dict:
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
        kind = local(block.tag)
        if kind == "close":
            case["closed"] = True
        for f in block:
            key, value = local(f.tag), (f.text or "").strip()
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
    return case


def found_case(el: ET.Element) -> dict:
    """A case as a search gives it, in the shape restore's cases have."""
    fields = {local(x.tag): x.text or "" for x in el if local(x.tag) != "index"}
    return {
        "case_id": el.get("case_id", ""),
        "case_type": el.get("case_type", ""),
        "owner_id": el.get("owner_id", ""),
        "closed": el.get("status") == "closed",
        "case_name": fields.pop("case_name", ""),
        "properties": fields,
        "index": {
            local(x.tag): {"case_id": (x.text or "").strip(), "case_type": x.get("case_type", "")}
            for box in el
            if local(box.tag) == "index"
            for x in box
        },
    }


def read_fixtures(chunks: Iterable[bytes]) -> dict[str, ET.Element]:
    """The lookup data at the start of a restore, by fixture id, reading no further than the first
    case (HQ writes all of it before the cases)."""
    parser = ET.XMLPullParser(events=("start", "end"))
    head, found, root = b"", {}, None
    try:
        for chunk in chunks:
            if len(head) < 4096:
                head += chunk[:4096]
            if b"<!DOCTYPE" in head.upper() or b"<!ENTITY" in chunk:
                raise SourceError("The restore isn't readable.")
            parser.feed(chunk)
            for event, el in parser.read_events():
                name = local(el.tag)
                if event == "start":
                    root = el if root is None else root
                    if name == "case":
                        return found
                elif name == "fixture" and el.get("id"):
                    found[el.get("id")] = el
                elif el is root:
                    return found
    except ET.ParseError:
        pass
    raise SourceError("The restore isn't readable.")
