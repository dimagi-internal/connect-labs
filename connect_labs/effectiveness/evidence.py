"""Evidence cards: why each model input has the value it has, as the models' builders wrote it.

connect-cea-models keeps one card per input (``evidence/<model>.json``; the leveraging inputs every model shares are
in ``evidence/common.json``), vendored with the specs into ``data/evidence/`` (and into a draft's own directory). A
card
says what the research found (``research``), why the model needs the input (``why``), whether the figure holds
everywhere (``holds`` and ``holds_why``) and where it comes from (``sources``). ``to_confirm`` lists claims on the card
that nobody has checked yet: they are shown as *not yet checked*, never dropped, so a reader can tell an audited
figure from an open one.

Pure: reads vendored JSON only, at the model version being read (``engine.version``).
"""

from __future__ import annotations

import json
from functools import lru_cache

from connect_labs.effectiveness import engine

#: The card files vendored from connect-cea-models ``evidence/``: one per model, plus the inputs they share.
FILES = (*engine.MODELS, "common")
FIELDS = ("research", "why", "holds", "holds_why", "sources", "to_confirm")
NOT_CHECKED = "Not yet checked"


@lru_cache(maxsize=None)
def _file(name: str, version: str) -> dict:
    if name not in FILES:
        raise KeyError(name)
    path = engine._dir(version) / "evidence" / f"{FILES[FILES.index(name)]}.json"
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def clear() -> None:
    _file.cache_clear()


def status(model: str) -> str:
    """What the model's cards say about how they were checked (their ``_about.status``), or ''."""
    return ((_file(model, engine.version()).get("_about") or {}).get("status")) or ""


def card(model: str, key: str) -> dict | None:
    """The input's card, from the model's own file, else from the shared one; None when it has none."""
    v = engine.version()
    raw = (_file(model, v).get("cards") or {}).get(key)
    shared = False
    if raw is None:
        raw = (_file("common", v).get("cards") or {}).get(key)
        shared = raw is not None
    if raw is None:
        return None
    out = {f: raw.get(f) for f in FIELDS}
    out["sources"] = list(out["sources"] or [])
    out["to_confirm"] = list(out["to_confirm"] or [])
    out["checked"] = not out["to_confirm"]
    out["not_checked"] = (f"{NOT_CHECKED}: " + "; ".join(out["to_confirm"]) + ".") if out["to_confirm"] else ""
    out["shared"] = shared
    return out


def cards(model: str) -> dict[str, dict]:
    """Every input of the model that has a card, keyed by input."""
    return {i["key"]: c for i in engine.spec(model)["inputs"] if (c := card(model, i["key"])) is not None}
