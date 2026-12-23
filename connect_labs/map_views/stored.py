"""A choropleth layer's figures read from labs' indicator store (``labs/indicators``) when the layer is drawn.

A layer names an ``indicator`` for the value it shades by, and a column may name one too; the
rest of the layer is as it was, and a layer that names none is untouched. `with_stored` fills
each area's ``value`` and ``facts`` from the store, so ranking, tooltips, legend and the pages
that show a call's need all read the same figures, and a reload of the source changes them all.

A figure is read for the area's own boundary. A first-level region drawn on another boundary
set than the indicators' own (geoBoundaries) may take the figure of the region of the same
name there: the same region, traced by someone else. Nothing else stands in. In particular a
rate measured for a wider place is never shown as a smaller one's, and an area with no figure
has none: it is drawn as "No data", never as zero.
"""

from __future__ import annotations

from collections import defaultdict


def names_indicators(layer: dict) -> bool:
    return bool(layer.get("indicator")) or any(c.get("indicator") for c in layer.get("columns") or [])


def problem_with(code) -> str:
    """Why an indicator cannot shade a map, or ""."""
    from connect_labs.labs.indicators import measures, policy

    if not isinstance(code, str) or code not in measures.MEASURES:
        return f"{code!r} is not a stored indicator (indicators_list names them)"
    try:
        policy.for_indicator(code)
    except KeyError:
        return f"{code} has no source that may answer it"
    return ""


def label_for(code: str, *, unit: bool = False) -> str:
    from connect_labs.labs.indicators import measures

    m = measures.get(code)
    return f"{m.label} ({m.unit})" if unit else m.label


def _place(area: dict) -> tuple[str, str]:
    return area.get("source") or "", str((area.get("ref") or {}).get("boundary_id") or "")


def _same_named_regions(areas: list[dict]) -> dict[tuple[str, str], tuple[str, str]]:
    """Each first-level area on another boundary set -> the geoBoundaries region of that name in its country."""
    from connect_labs.labs.indicators import boundaries
    from connect_labs.labs.indicators.sources.base import BoundaryMatcher

    by_country = defaultdict(dict)
    for a in areas:
        if a.get("level") == 1 and a.get("source") != boundaries.SOURCE:
            by_country[a.get("country")][a.get("name", "")] = _place(a)
    out = {}
    for iso, places in by_country.items():
        for name, b in BoundaryMatcher(iso, 1).assign(list(places)).items():
            out[places[name]] = (b.source, b.boundary_id)
    return out


def _read(codes: list[str], places: set[tuple[str, str]]) -> dict:
    """(indicator, place) -> its stored row: the policy's best source, then the latest year."""
    from connect_labs.labs.indicators import policy
    from connect_labs.labs.indicators.models import INTERNAL_ONLY, IndicatorValue

    order = {code: policy.sources(code) for code in codes}
    rows = (
        IndicatorValue.objects.filter(
            indicator__in=codes,
            boundary__boundary_id__in={bid for _, bid in places if bid},
            boundary__superseded_at__isnull=True,
        )
        .exclude(license_code__in=INTERNAL_ONLY)  # a map can be shown to anyone a call is sent to
        .select_related("boundary")
        .defer("boundary__geometry", "boundary__extra")
    )
    best: dict = {}
    for row in rows:
        place = (row.boundary.source, row.boundary.boundary_id)
        if place not in places or row.source not in order[row.indicator]:
            continue
        rank = (order[row.indicator].index(row.source), -row.year)
        at = (row.indicator, place)
        if at not in best or rank < best[at][0]:
            best[at] = (rank, row)
    return {at: row for at, (_, row) in best.items()}


def _shown(row, fmt: str) -> float:
    """A stored percentage is 0-100 where a map's ``percent`` format takes a share."""
    from connect_labs.labs.indicators import measures

    if fmt == "percent" and measures.get(row.indicator).unit.startswith("%"):
        return row.value / 100
    return row.value


def _sources(codes: list[str], used: dict[str, list], labels: dict[str, str]) -> list[dict]:
    """Where the figures drawn came from, as their stored rows say: one entry per indicator and origin."""
    out = []
    for code in codes:
        seen = set()
        for row in used.get(code, []):
            ref = row.source_ref or row.get_source_display()
            if str(row.year) not in ref:
                ref = f"{ref} ({row.year})"
            if ref in seen:
                continue
            seen.add(ref)
            out.append(
                {
                    "indicator": code,
                    "label": labels[code],
                    "source": ref,
                    "publisher": f"{row.get_source_display()}, {row.year}",
                    "url": row.source_url,
                    "year": row.year,
                    "license": row.get_license_code_display(),
                }
            )
    return out


def _source_line(sources: list[dict], written: str) -> str:
    """The citation: the shaded figure's source in full, who published each other column, then what the layer adds.

    A modelled surface's own reference is a file name, so a column is cited by publisher and year;
    ``stored_sources`` has the reference and the link.
    """
    parts, said = [], set()
    for s in sources:
        if s["source"] in said:
            continue
        said.add(s["source"])
        shaded = s["indicator"] == sources[0]["indicator"]
        parts.append(s["source"] if shaded else f"{s['label']}: {s['publisher']}")
    return "; ".join([*parts, *([written] if written else [])])


def with_stored(layer: dict) -> dict:
    """The layer with its stored figures filled in; itself when it names no indicator (or is filled already).

    Adds ``stored_sources`` (one per indicator and origin) and ``source_line`` (the citation built from them).
    """
    if "stored_sources" in layer or not names_indicators(layer):
        return layer
    shaded = layer.get("indicator")
    columns = [c for c in layer.get("columns") or [] if c.get("indicator")]
    codes = list(dict.fromkeys([*([shaded] if shaded else []), *(c["indicator"] for c in columns)]))
    areas = layer.get("areas") or []
    places = {_place(a) for a in areas}
    found = _read(codes, places)
    if any((code, _place(a)) not in found for code in codes for a in areas):
        twins = _same_named_regions(areas)
        elsewhere = _read(codes, set(twins.values())) if twins else {}
        for place, twin in twins.items():
            for code in codes:
                if (code, twin) in elsewhere:
                    found.setdefault((code, place), elsewhere[(code, twin)])

    fmt = (layer.get("scale") or {}).get("format") or "number"
    used, filled = defaultdict(list), []
    for a in areas:
        a = dict(a)
        if shaded:
            a.pop("value", None)
            row = found.get((shaded, _place(a)))
            if row is not None:
                value = _shown(row, fmt)
                # Shown as a whole number, so ranked and banded as one: 52.4 reads "52" and must sit in 52's band.
                a["value"] = int(round(value)) if fmt == "integer" else value
                used[shaded].append(row)
        facts = dict(a.get("facts") or {})
        for c in columns:
            facts.pop(c["key"], None)
            row = found.get((c["indicator"], _place(a)))
            if row is not None:
                facts[c["key"]] = _shown(row, c["format"])
                used[c["indicator"]].append(row)
        a["facts"] = facts
        filled.append(a)

    labels = {c["indicator"]: c["label"] for c in columns}
    if shaded:
        labels[shaded] = label_for(shaded)
    sources = _sources(codes, used, labels)
    return {
        **layer,
        "areas": filled,
        "stored_sources": sources,
        "source_line": _source_line(sources, layer.get("source", "")),
    }
