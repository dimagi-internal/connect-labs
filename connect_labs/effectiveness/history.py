"""Why a model input has the value it has now: each change of value, with its reason and sources.

connect-cea-models keeps one record per model (``history/<model>.json``, written by its ``tools/input_history.py``),
vendored with the specs into ``data/history/`` (and into a draft's own directory). It holds the value each input had
when the record starts (``first``) and every change since (``changes``, newest first), including inputs added later.
Labels and wording are not recorded there, so they are never shown as changes.

A value that differs from the record is shown as a change nobody has explained (``unexplained``), never hidden.

Pure: reads vendored JSON only, at the model version being read (``engine.version``).
"""

from __future__ import annotations

import json
from functools import lru_cache

from connect_labs.effectiveness import engine

FIELDS = ("version", "date", "from", "to", "reason", "detail", "feedback")


@lru_cache(maxsize=None)
def _file(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def clear() -> None:
    _file.cache_clear()


def _record(model: str) -> dict:
    if model not in engine.MODELS:
        raise KeyError(model)
    return _file(str(engine._dir(engine.version()) / "history" / f"{engine.MODELS[engine.MODELS.index(model)]}.json"))


def _entry(model: str, raw: dict) -> dict:
    out = {f: raw.get(f) for f in FIELDS}
    # each figure or method the new value rests on; only an https link is passed on
    out["sources"] = [
        {"text": s.get("text") or "", "url": s["url"] if (s.get("url") or "").startswith("https://") else None}
        for s in raw.get("sources") or []
    ]
    place = raw.get("place")
    out["place"] = ((engine.spec(model).get("places") or {}).get(place) or {}).get("name", place) if place else None
    return out


def of_input(model: str, spec_input: dict) -> dict | None:
    """The input's history, or None when the model has no record: ``since`` (the version the record starts at),
    ``changes`` (newest first; a country figure's change names its ``place``) and ``unexplained`` (the value on
    record, as ``{"was": ...}``, when the model's value has moved and the record does not say why)."""
    rec = _record(model)
    if not rec:
        return None
    key = spec_input["key"]
    changes = [_entry(model, e) for e in (rec.get("changes") or {}).get(key, [])]
    own = [c for c in changes if not c["place"]]
    first = rec.get("first") or {}
    was = own[0]["to"] if own else (first.get("values") or {}).get(key)
    return {
        "since": first.get("version"),
        "changes": changes,
        "unexplained": {"was": was} if was != spec_input["value"] else None,
    }


def by_version(model: str) -> list[dict]:
    """The model's releases that changed an input, newest first: ``{version, date, changes}``, each change with its
    input's ``key``, ``label`` and ``format``."""
    inputs = {i["key"]: i for i in engine.spec(model)["inputs"]}
    releases: dict[str, dict] = {}
    for key, entries in (_record(model).get("changes") or {}).items():
        i = inputs.get(key) or {}
        for raw in entries:
            e = {**_entry(model, raw), "key": key, "label": i.get("label", key), "format": i.get("format")}
            r = releases.setdefault(e["version"], {"version": e["version"], "date": e["date"] or "", "changes": []})
            r["date"] = max(r["date"], e["date"] or "")
            r["changes"].append(e)
    return sorted(releases.values(), key=lambda r: r["date"], reverse=True)
