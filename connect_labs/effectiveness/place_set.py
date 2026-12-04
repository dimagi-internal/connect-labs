"""A scenario's places, named the one way: whole countries, and regions chosen within countries.

The area picker (``static/labs/area_picker.js``, ``AreaPicker``) chooses places and draws a set of them as chips; this
is the server's side of the same thing, so a page, a table caption, the country page and the agent name a place set
in the same words:

* ``summary(countries, regions)`` is the text and the parts, pure: ``"Kenya; Nigeria: Kano, Kaduna"``, at most
  ``LIMIT`` names and then ``"+N more"``; no places at all is ``ALL_TEXT``. ``AreaPicker.chipsText`` follows the same
  rules, and both are tested against ``static/labs/area_picker_cases.json``.
* ``places_summary(scenario)`` is that for a scenario, region names read from the boundaries.
* ``country_regions(iso3)`` is what the picker offers in a country: the regions Labs sizes (geoBoundaries ADM1, the
  targeting set ``indicators.boundaries.owned()``).
* ``resolve_refs(values)`` turns what an agent gives (``"NGA:<shapeID>"`` or ``"NGA:Kano"``) into region refs.

A region is ``ISO3:boundary_id``: geoBoundaries' ``shapeID``, the natural key a boundary snapshot imports by, so a
saved scenario names the same region after a reload. A database id would not survive one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from connect_labs.effectiveness.scenario import region_country, region_ref

#: The most names a place set is written out with before "+N more".
LIMIT = 4
#: A scenario with no countries and no regions: the baseline's default scope.
ALL_TEXT = "All of Africa"
#: The level a region is chosen at: the level territory grain sizes (``people``).
REGION_LEVEL = 1


class PlaceError(ValueError):
    """A region that cannot be found, with words for the person or agent who named it."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def country_name(iso3: str) -> str:
    from connect_labs.labs.indicators.africa import name_for

    return name_for(iso3)


def in_scope(iso3: str) -> bool:
    """Whether a place may be chosen in this country (Labs answers for it)."""
    from connect_labs.labs.indicators.africa import in_scope as labs_in_scope

    return labs_in_scope(iso3)


def scope_countries() -> list[dict]:
    """The countries a place may be chosen in (Labs' scope: Africa and the named few beyond it), by name."""
    from connect_labs.labs.indicators.africa import SCOPE

    return sorted(({"alpha3": k, "name": v} for k, v in SCOPE.items()), key=lambda c: c["name"])


def _regions_qs(iso3: str | None = None):
    from connect_labs.labs.indicators import boundaries as boundary_set

    qs = boundary_set.owned().filter(admin_level=REGION_LEVEL)
    return qs.filter(iso_code=iso3.upper()) if iso3 else qs


def country_regions(iso3: str) -> list[dict]:
    """Every region of a country the picker may offer, ``[{id, iso3, name}]`` by name."""
    rows = _regions_qs(iso3).order_by("name").values_list("iso_code", "boundary_id", "name")
    return [{"id": f"{iso}:{bid}", "iso3": iso, "name": name} for iso, bid, name in rows]


def region_items(refs: Iterable[str]) -> list[dict]:
    """Region refs as ``[{id, iso3, name}]``, in the order given; a ref no boundary answers keeps an empty name."""
    refs = [r for r in refs if r]
    if not refs:
        return []
    by_country: dict[str, set[str]] = {}
    for r in refs:
        by_country.setdefault(region_country(r), set()).add(r.partition(":")[2])
    names: dict[str, str] = {}
    for iso, ids in by_country.items():
        for bid, name in _regions_qs(iso).filter(boundary_id__in=ids).values_list("boundary_id", "name"):
            names[f"{iso}:{bid}"] = name
    return [{"id": r, "iso3": region_country(r), "name": names.get(r, "")} for r in refs]


def resolve_refs(values: Iterable[str]) -> list[str]:
    """Region refs from what someone named: ``"NGA:<shapeID>"``, or ``"NGA:Kano"`` by the region's name (any case).

    Raises ``PlaceError`` naming the first that is no region Labs sizes, with the country's regions to choose from."""
    out: list[str] = []
    for raw in values or ():
        ref = region_ref(raw)
        if ref is None:
            raise PlaceError(f"{raw!r} is not a region: name it as ISO3:region, such as NGA:Kano.")
        iso, _, given = ref.partition(":")
        qs = _regions_qs(iso)
        hit = qs.filter(boundary_id=given).values_list("boundary_id", flat=True).first()
        if hit is None:
            hits = list(qs.filter(name__iexact=given).values_list("boundary_id", flat=True)[:2])
            if len(hits) == 1:
                hit = hits[0]
        if hit is None:
            choices = ", ".join(r["name"] for r in country_regions(iso)) or "none loaded"
            raise PlaceError(f"No region {given!r} in {country_name(iso)}. Its regions: {choices}.")
        joined = f"{iso}:{hit}"
        if joined not in out:
            out.append(joined)
    return out


def summary(
    countries: Iterable[str],
    regions: Iterable[Mapping],
    *,
    names: Mapping[str, str] | None = None,
    limit: int = LIMIT,
) -> dict:
    """A place set as parts and one line of text (pure).

    ``countries`` are whole countries (ISO3), ``regions`` ``{id, iso3, name}``; ``names`` maps ISO3 to a country's
    name (else ``country_name``). Whole countries come first, then each country's regions after its name, in the order
    given; at most ``limit`` names are written, and the rest are ``+N more``."""
    names = names if names is not None else _NamesFromScope()
    whole = [c.upper() for c in dict.fromkeys(countries) if c]
    regs = [dict(r) for r in regions if r and r.get("id")]
    groups: dict[str, list[dict]] = {}
    for r in regs:
        groups.setdefault((r.get("iso3") or region_country(r["id"])).upper(), []).append(r)
    whole = [c for c in whole if c not in groups]
    parts, shown, hidden = [], 0, 0
    for iso in whole:
        if shown < limit:
            parts.append(names.get(iso) or iso)
            shown += 1
        else:
            hidden += 1
    for iso, rs in groups.items():
        written = []
        for r in rs:
            if shown < limit:
                written.append(r.get("name") or r["id"].partition(":")[2])
                shown += 1
            else:
                hidden += 1
        if written:
            parts.append(f"{names.get(iso) or iso}: {', '.join(written)}")
    text = "; ".join(parts) if parts else ALL_TEXT
    if hidden:
        text += f" +{hidden} more"
    return {
        "countries": [{"iso3": c, "name": names.get(c) or c} for c in whole],
        "regions": [
            {"id": r["id"], "iso3": iso, "name": r.get("name") or ""} for iso, rs in groups.items() for r in rs
        ],
        "text": text,
        "all": not whole and not groups,
        # every country named, whole or by its regions, for a page drawing the chips (``AreaPicker.renderChips``)
        "names": {iso: names.get(iso) or iso for iso in [*whole, *groups]},
    }


class _NamesFromScope(dict):
    def get(self, key, default=None):
        return country_name(key)


def places_summary(scenario) -> dict:
    """``summary`` of a scenario's places: ``{countries: [{iso3, name}], regions: [{id, iso3, name}], text, all,
    names}``."""
    return summary(scenario.places.iso, region_items(scenario.places.regions))
