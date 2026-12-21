"""How easy each place an organisation works in is for it to reach: easy, moderate or hard.

Asked beside "where do you work" (the area picker's ``country_first`` mode, on an
organisation's areas page, its geography link and a call response), and answered
for every place it names:

* a place it picked (a region, a district, a ward) is rated as itself;
* a whole country (all of it, or named with no places, ``no_detail``) is rated one
  level down, region by region, because few organisations find all of a country
  equally easy to reach. The regions are the place index's (`place_index`), the
  same list the picker's checklist shows; a country the index has no regions for
  is rated as itself.

The ratings are stored beside the areas, never in them: the areas stay what the
organisation said (a country stays a country), and `reach` says, for each place
asked about, how easy it is. Pages require every place to be rated before they
save; the back-office writes (an MCP tool, an EOI import) take ratings when they
have them and never invent them.
"""

from __future__ import annotations

import logging

from django.core.exceptions import ValidationError

from connect_labs.solicitations import service_areas

logger = logging.getLogger(__name__)

EASY = "easy"
MODERATE = "moderate"
HARD = "hard"

#: Easiest first. `hint` is what the page says each one means.
RATINGS = [
    {"key": EASY, "label": "Easy", "hint": "We're based here or work here all the time."},
    {
        "key": MODERATE,
        "label": "Moderate",
        "hint": "We've worked here or nearby before, but not regularly.",
    },
    {
        "key": HARD,
        "label": "Hard",
        "hint": "We've never worked here, or we know of a barrier (security, access, roads, permissions).",
    },
]
KEYS = frozenset(r["key"] for r in RATINGS)
LABELS = {r["key"]: r["label"] for r in RATINGS}

_ROW_KEYS = ("key", "name", "level", "country", "region", "parent_name", "source", "ref")


def _row(desc: dict, *, whole_country: str = "") -> dict:
    row = {k: desc.get(k, "") for k in _ROW_KEYS}
    row["key"] = service_areas.area_key(desc)
    row["level"] = int(desc.get("level") or 0)
    row["ref"] = desc["ref"] if isinstance(desc.get("ref"), dict) else {}
    if whole_country:
        row["whole_country"] = whole_country
    return row


def _regions(country: str) -> list[dict]:
    """The country's first-level regions as descriptors, by name; [] if the index has none."""
    from connect_labs.microplans.core import place_index

    try:
        index = place_index.country_index(country)
    except Exception:  # noqa: BLE001 -- a source outage: rate the country itself
        logger.exception("reach: place index failed (%s)", country)
        return []
    if index is None:
        return []
    regions = [p.descriptor() for p in index.places.values() if p.level == 1]
    return sorted(regions, key=lambda d: str(d.get("name") or "").lower())


def to_rate(areas) -> list[dict]:
    """The places to rate for these areas, in order: each picked place, a whole country's regions.

    Each row is a descriptor (``key``, ``name``, ``level``, ``country``...) without
    geometry; a region asked about because its whole country was picked carries
    ``whole_country`` (the country's name).
    """
    out, seen = [], set()
    for area in areas or []:
        rows = []
        if int(area.get("level") or 0) == 0:
            rows = [_row(r, whole_country=str(area.get("name") or "")) for r in _regions(area.get("country", ""))]
        if not rows:
            rows = [_row(area)]
        for row in rows:
            if row["key"] not in seen:
                seen.add(row["key"])
                out.append(row)
    return out


def _as_map(raw) -> dict[str, str]:
    """{key: rating} from what a page or a caller sends: a list of {key, reach} or a {key: rating} map."""
    import json

    if raw in (None, ""):
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValidationError({"reach": "must be a list of places and how easy each is to reach"}) from e
    if isinstance(raw, dict):
        return {str(k): str(v or "") for k, v in raw.items()}
    if not isinstance(raw, list):
        raise ValidationError({"reach": "must be a list of places and how easy each is to reach"})
    out = {}
    for item in raw:
        if not isinstance(item, dict) or not item.get("key"):
            raise ValidationError({"reach": "each rating needs the place's key"})
        out[str(item["key"])] = str(item.get("reach") or "")
    return out


def clean(raw, areas, *, required: bool, field: str = "reach") -> list[dict]:
    """The stored ratings for ``areas``: [{...place, reach}], one per place in `to_rate`.

    A rating for a place not asked about is dropped. With ``required`` every place
    must be rated, or ValidationError (keyed by ``field``) names the ones that are
    not; without it, the places left unrated are left out.
    """
    given = _as_map(raw)
    if not given and not required:
        return []  # nothing said, nothing asked: no need to look a country's regions up
    bad = sorted({v for v in given.values() if v and v not in KEYS})
    if bad:
        raise ValidationError({field: f"rate each place easy, moderate or hard (not {', '.join(bad)})"})
    rated, missing = [], []
    for row in to_rate(areas):
        value = given.get(row["key"], "")
        if value:
            rated.append({**row, "reach": value})
        else:
            missing.append(row["name"] or "a place")
    if required and missing:
        shown = ", ".join(missing[:5]) + (f" and {len(missing) - 5} more" if len(missing) > 5 else "")
        raise ValidationError({field: f"Say how easy it is to reach every place before saving: {shown}."})
    return rated


def initial(rows) -> dict[str, str]:
    """{key: rating} of stored ratings, for a page to start from."""
    return {r["key"]: r["reach"] for r in rows or [] if isinstance(r, dict) and r.get("key") and r.get("reach")}


def describe(rows) -> list[str]:
    """One line per rating: "Bay (Somalia): Hard"."""
    out = []
    for r in rows or []:
        where = r.get("whole_country") or r.get("parent_name") or ""
        name = f"{r.get('name', '')} ({where})" if where else str(r.get("name", ""))
        out.append(f"{name}: {LABELS.get(r.get('reach'), r.get('reach'))}")
    return out


def picker_config(stored=()) -> dict:
    """What the picker's reach list needs (`static/labs/area_reach.js`)."""
    return {"ratings": RATINGS, "initial": initial(stored)}
