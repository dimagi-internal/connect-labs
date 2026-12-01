"""The CEA investigation tracker, and linked external models.

``data/investigations.json`` lists every intervention the CEA team is investigating, from the team's meeting
notes: Dimagi's own models (which Labs computes), the pipeline, exploratory ideas, other organisations'
published models we link rather than rebuild ("don't make our own, get what GiveWell has", 11 Nov 2026), and
the programmes we are not modelling for now. Each entry says where its facts came from (``source_note``), and
an external link only appears once someone opened it and confirmed it is the right page (``external.checked``).

Two rules keep the tracker from drifting from the models:

* **A Labs model's range is worked out here, never typed.** For an entry with ``labs_model``, ``range`` is the
  model at its own inputs (the base multiple) and the lowest and highest multiple across the scenarios its
  builders wrote in the spec (``explore.scenarios``), base included, so it moves when the spec does.
* **A linked model is read-only figures.** It has no formulas: what Labs holds is the publisher's own figure,
  quoted with its page and its units. It can never be run with Labs' dials (``LinkedModelError``), and every
  place it is shown says so (``LINKED_LABEL``). GiveWell has changed its units over the years ("cash
  transfers" before 2024, "GiveWell's benchmark" since), so a linked figure carries its own ``units`` and is not
  put on the same axis as Labs' multiples.

Pure functions over vendored JSON: nothing here touches the database.
"""

from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path

from connect_labs.effectiveness import engine

REGISTRY = Path(__file__).with_name("data") / "investigations.json"

#: The label every view puts on a linked model, so no one mistakes a quoted figure for a Labs result.
LINKED_LABEL = "{publisher}'s model, linked; Labs does not compute it"

#: How a Labs model's range is worked out, said once so the page, the MCP tool and the guidance agree.
RANGE_BASIS = (
    "Base: the model at its own current inputs. Range: the lowest to highest multiple across those inputs and the "
    "scenarios the model's builders wrote in its spec. Worked out live by Labs from the model's own formulas."
)


#: Fields only a signed-in person sees: who on staff owns an entry, and notes about funders and deals.
PRIVATE_FIELDS = ("owner", "internal_note")


class LinkedModelError(ValueError):
    """Asked to run a linked model: Labs holds its published figures, not its formulas."""

    def __init__(self, entry: dict):
        self.entry = entry
        publisher = (entry.get("external") or {}).get("publisher") or "Another organisation"
        message = (
            f"{entry['intervention']} is {LINKED_LABEL.format(publisher=publisher)}. "
            "It has no formulas in Labs, so it cannot be run with Labs' inputs or dials; read its published figure."
        )
        super().__init__(message)
        self.message = message


@lru_cache(maxsize=1)
def _load() -> dict:
    with REGISTRY.open(encoding="utf-8") as f:
        return json.load(f)


def tiers() -> list[dict]:
    """The tracker's sections, in order."""
    return copy.deepcopy(_load()["tiers"])


def updated() -> str:
    return _load()["updated"]


def entries() -> list[dict]:
    """Every entry as stored (no live figures)."""
    return copy.deepcopy(_load()["entries"])


def entry(key: str) -> dict | None:
    return next((e for e in entries() if e["key"] == key), None)


def is_linked(key: str) -> bool:
    """True for an entry that is another organisation's model we link to (never run by Labs)."""
    e = entry(key)
    return bool(e and e["tier"] == "linked")


def refuse_run(key: str) -> None:
    """Raise ``LinkedModelError`` when ``key`` names a linked model, so no code path runs it with Labs' dials."""
    e = entry(key)
    if e and not e.get("labs_model") and e["tier"] == "linked":
        raise LinkedModelError(e)


def labs_range(model: str) -> dict:
    """A Labs model's base multiple and its range across the spec's own scenarios, worked out now."""
    from connect_labs.effectiveness import explore, valuation

    base = explore.run(model)["headline"]["multiple"]
    xs = [s["multiple"] for s in explore.scenarios(model)]
    low, high = (min([base, *xs]), max([base, *xs]))
    return {
        "base": base,
        "low": low,
        "high": high,
        "scenarios": len(xs),
        "basis": RANGE_BASIS,
        "units": "times GiveWell's benchmark",
        "bar": valuation.bar(),
        "spec_version": engine.spec(model).get("version"),
        "source_commit": (engine.source().get("commit") or "")[:7],
    }


def label_for(e: dict) -> str | None:
    """The plain label for a linked entry, or None for anything else."""
    if e["tier"] != "linked":
        return None
    publisher = (e.get("external") or {}).get("publisher") or "Another organisation"
    return LINKED_LABEL.format(publisher=publisher)


def tracker(*, public: bool = False) -> dict:
    """The whole tracker with live ranges for Labs models, grouped by tier.

    ``public`` drops ``PRIVATE_FIELDS``: the public page shows what is being investigated, not who on staff is doing
    it or which funder conversation it serves.
    """
    rows = entries()
    for e in rows:
        e["range"] = labs_range(e["labs_model"]) if e.get("labs_model") else None
        e["linked_label"] = label_for(e)
        if public:
            for field in PRIVATE_FIELDS:
                e.pop(field, None)
    sections = [{**t, "entries": [e for e in rows if e["tier"] == t["key"]]} for t in tiers()]
    from connect_labs.effectiveness import valuation

    return {"updated": updated(), "range_basis": RANGE_BASIS, "bar": valuation.bar(), "tiers": sections}


def linked_models() -> list[dict]:
    """Linked entries with a published figure: what the Models page lists beside Labs' models, read-only."""
    out = []
    for e in entries():
        if e["tier"] == "linked" and e.get("published"):
            out.append({**e, "linked_label": label_for(e)})
    return out


def linked_figures() -> dict[str, dict]:
    """Read-only published figures by entry key, for a comparison or a tool to quote (never to compute with)."""
    return {
        e["key"]: {
            "intervention": e["intervention"],
            "label": e["linked_label"],
            "published": e["published"],
            "url": e["external"]["url"],
        }
        for e in linked_models()
    }
