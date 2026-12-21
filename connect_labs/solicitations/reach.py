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


class RegionsUnavailable(Exception):
    """The place index could not be read just now: a country's regions are unknown, not absent."""


def _regions(country: str) -> list[dict]:
    """The country's first-level regions as descriptors, by name; [] if the index has none.

    Raises `RegionsUnavailable` when the index cannot be read, so a passing outage is
    never taken to mean the country has no regions (which would drop their ratings).
    """
    from connect_labs.microplans.core import place_index

    try:
        index = place_index.country_index(country)
    except Exception as exc:  # noqa: BLE001 -- any source outage
        logger.exception("reach: place index failed (%s)", country)
        raise RegionsUnavailable(country) from exc
    if index is None:
        return []
    if not getattr(index, "complete", True):
        # A level failed to load (a cold list built during an outage): its regions are unknown, not absent.
        raise RegionsUnavailable(country)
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


def _parsed(raw):
    """What a page or a caller sent, JSON decoded: None, a list of {key, reach} or a {key: rating} map."""
    import json

    if raw in (None, ""):
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValidationError({"reach": "must be a list of places and how easy each is to reach"}) from e
    if not isinstance(raw, list | dict):
        raise ValidationError({"reach": "must be a list of places and how easy each is to reach"})
    return raw


def _as_map(raw) -> dict[str, str]:
    """{key: rating} from what a page or a caller sends: a list of {key, reach} or a {key: rating} map."""
    if isinstance(raw, dict):
        return {str(k): str(v or "") for k, v in raw.items()}
    out = {}
    for item in raw or []:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str) or not item["key"]:
            raise ValidationError({"reach": "each rating needs the place's key"})
        out[item["key"]] = str(item.get("reach") or "")
    return out


def clean(raw, areas, *, required: bool, field: str = "reach") -> list[dict]:
    """The stored ratings for ``areas``: [{...place, reach}], one per place in `to_rate`.

    A rating for a place not asked about is dropped. With ``required`` every place
    must be rated, or ValidationError (keyed by ``field``) names the ones that are
    not; without it, the places left unrated are left out.
    """
    parsed = _parsed(raw)
    given = _as_map(parsed)
    if not given and not required:
        return []  # nothing said, nothing asked: no need to look a country's regions up
    bad = sorted({v for v in given.values() if v and v not in KEYS})
    if bad:
        raise ValidationError({field: f"rate each place easy, moderate or hard (not {', '.join(bad)})"})
    try:
        places = to_rate(areas)
    except RegionsUnavailable as exc:
        kept = _stored_rows(parsed)
        if not required and kept is not None:
            # Ratings already stored stay as they were: an outage is not "this country has no regions".
            return kept
        raise ValidationError(
            {field: "The list of regions to rate could not be loaded just now. Try saving again in a minute."}
        ) from exc
    rated, missing = [], []
    for row in places:
        value = given.get(row["key"], "")
        if value:
            rated.append({**row, "reach": value})
        else:
            missing.append(row["name"] or "a place")
    if required and missing:
        shown = ", ".join(missing[:5]) + (f" and {len(missing) - 5} more" if len(missing) > 5 else "")
        raise ValidationError({field: f"Say how easy it is to reach every place before saving: {shown}."})
    return rated


def _stored_rows(parsed) -> list[dict] | None:
    """Ratings already stored (full rows, as `clean` returned them), kept as they are; None if ``parsed`` is not."""
    if not isinstance(parsed, list):
        return None
    rows = [r for r in parsed if isinstance(r, dict) and isinstance(r.get("key"), str) and r.get("reach") in KEYS]
    if len(rows) != len(parsed) or any("name" not in r for r in rows):
        return None
    return rows


def initial(rows) -> dict[str, str]:
    """{key: rating} of stored or posted ratings, for a page to start from (anything malformed is skipped)."""
    return {
        r["key"]: r["reach"]
        for r in rows or []
        if isinstance(r, dict) and isinstance(r.get("key"), str) and r["key"] and isinstance(r.get("reach"), str)
    }


def carried(previous, areas) -> list[dict]:
    """Ratings from ``previous`` still about a place in ``areas``: a place still named, or a region of a whole country.

    For a write that names places but asks nothing about reach (a targeting
    submission for no programme), so it does not wipe what the organisation said.
    """
    keys = {service_areas.area_key(a) for a in areas or []}
    whole = {str(a.get("country") or "") for a in areas or [] if int(a.get("level") or 0) == 0}
    return [
        r
        for r in previous or []
        if isinstance(r, dict)
        and r.get("reach") in KEYS
        and (r.get("key") in keys or (r.get("whole_country") and r.get("country") in whole))
    ]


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
