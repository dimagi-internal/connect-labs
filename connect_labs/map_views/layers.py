"""What a map view's layers may be, and how each is drawn for one reader.

A map view (`models.MapView`) is a list of layers drawn read-only on labs' one area
picker (`static/labs/area_picker.js`). Every layer says whether it is **real** or
**simulated** and where its figures come from (`source`), and is one of four kinds:

* ``areas`` -- admin areas given inline, each with a ``category`` (``style: categorical``,
  coloured by ``categories``) or a numeric ``value`` (``style: choropleth``, coloured by
  ``scale``), plus a ``label``, ``tip`` and per-value citation ``cite``. A choropleth may name
  a stored ``indicator`` instead of giving values, and so may its columns: those figures and
  their citation are read from labs' indicator store at render (``stored.py``).
* ``targeting`` -- the current targeting submissions of named organisations for one
  programme (``solicitations/targeting.py``), each area painted its grade's colour. Each
  organisation may carry a display ``label`` ("Baidoa partner"), used everywhere the
  layer names it.
* ``respondent_area_counts`` -- how many organisations that answered a call say they work
  in each area: inline ``areas`` with a ``count`` each, else counted from the respondents'
  targeting and service areas. ALWAYS internal: drawn only for a reader who may read the
  call's responses, and never with a name on the map (a names list only with
  ``names_list: true``, and only for those readers).
* ``microplan_work_areas`` -- the work areas of microplans (``program_id`` + ``plan_ids``),
  each coloured by its coverage (``coverage`` inline, keyed by work-area id, else the work
  area's own ``coverage`` property): covered / partly / not reached. ``coverage_by_day``
  (ISO date -> the same mapping as it stood at the end of that day) adds a day picker, so
  one map plays a campaign filling in; ``?day=`` chooses, else the last day shows.

`clean_layers` checks and stores what a caller gave (resolving each area's outline once,
at save time); `render` builds what one reader sees. Nothing here is country-specific.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import date

from django.core.exceptions import ValidationError

from . import stored

logger = logging.getLogger(__name__)

KINDS = ("areas", "targeting", "respondent_area_counts", "microplan_work_areas")
PROVENANCES = {"real": "Real", "simulated": "Simulated"}
STYLES = ("categorical", "choropleth")
MAX_LAYERS = 12
MAX_LAYER_AREAS = 300
MAX_COVERAGE_DAYS = 62
MAX_TEXT = 600
LAYER_ID = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

#: Categorical colours, in order, for categories given without one.
CATEGORY_COLOURS = ["#2563eb", "#dc2626", "#16a34a", "#9333ea", "#ea580c", "#0891b2", "#ca8a04", "#db2777"]
#: Sequential palettes, light to dark.
SEQUENTIAL = {
    "orange": ["#fef0d9", "#fdcc8a", "#fc8d59", "#e34a33", "#b30000"],
    "blue": ["#eff3ff", "#bdd7e7", "#6baed6", "#3182bd", "#08519c"],
    "purple": ["#f2f0f7", "#cbc9e2", "#9e9ac8", "#756bb1", "#54278f"],
    "green": ["#edf8e9", "#bae4b3", "#74c476", "#31a354", "#006d2c"],
}
#: An area whose layer has no figure for it.
NO_DATA_COLOUR = "#d1d5db"
#: Coverage of a microplan work area, best first.
COVERAGE = [
    {"key": "covered", "label": "Covered", "colour": "#16a34a"},
    {"key": "partly", "label": "Partly covered", "colour": "#f59e0b"},
    {"key": "not_reached", "label": "Not reached", "colour": "#dc2626"},
    {"key": "unknown", "label": "No coverage yet", "colour": "#9ca3af"},
]
#: A work area counts as covered from this share of its target, partly above zero.
COVERED_FROM = 0.8

DEFAULT_OPACITY = {"categorical": 0.3, "choropleth": 0.7, "targeting": 0.45, "counts": 0.7, "microplans": 0.5}

#: What a layer adds to an admin area (`source` is the area's boundary source, so a value's citation is `cite`).
_AREA_EXTRA = ("category", "value", "label", "tip", "cite", "count", "facts")
MAX_COLUMNS = 6
MAX_REASONS = 8


# -- cleaning what a caller gives ------------------------------------------------


def _bad(msg: str):
    return ValidationError({"layers": msg})


def _text(value, what: str, limit: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _bad(f"{what} must be text")
    value = value.strip()
    if len(value) > limit:
        raise _bad(f"{what} is longer than {limit} characters")
    return value


def _colour(value, what: str) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or not HEX.match(value):
        raise _bad(f"{what} must be a colour like #1f77b4")
    return value.lower()


def _number(value, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _bad(f"{what} must be a number")
    return value


def _resolve_area(raw, what: str) -> dict:
    """One admin area as solicitation_area_search returns it -> stored, with its outline."""
    from connect_labs.solicitations import service_areas

    if not isinstance(raw, dict):
        raise _bad(f"{what} must be an admin area")
    desc = {k: v for k, v in raw.items() if k not in _AREA_EXTRA}
    try:
        [area] = service_areas.normalise([desc], field="layers")
    except ValidationError as exc:
        raise _bad(f"{what}: {'; '.join(exc.messages)}") from exc
    return area


def _clean_areas(layer: dict, raw_areas, what: str, *, needs: str) -> list[dict]:
    if not isinstance(raw_areas, list):
        raise _bad(f"{what}: areas must be a list")
    if len(raw_areas) > MAX_LAYER_AREAS:
        raise _bad(f"{what}: at most {MAX_LAYER_AREAS} areas")
    out, seen = [], set()
    for i, raw in enumerate(raw_areas):
        here = f"{what}, area {i + 1}"
        area = _resolve_area(raw, here)
        if area["key"] in seen:
            raise _bad(f"{here}: {area['name']} is named twice")
        seen.add(area["key"])
        extra = {
            "label": _text(raw.get("label"), f"{here} label", 120),
            "tip": _text(raw.get("tip"), f"{here} tip"),
            "cite": _text(raw.get("cite"), f"{here} cite"),
        }
        if needs == "category":
            cat = raw.get("category")
            if cat not in layer["_category_keys"]:
                raise _bad(f"{here}: category must be one of {sorted(layer['_category_keys'])}")
            extra["category"] = cat
        elif needs == "value":
            if not layer.get("indicator"):  # else the store's, at render; a value given here is not kept
                extra["value"] = _number(raw.get("value"), f"{here} value")
            facts = _clean_facts(raw.get("facts"), layer.get("columns") or [], here)
            if facts:
                extra["facts"] = facts
        elif needs == "count":
            count = raw.get("count")
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise _bad(f"{here}: count must be a whole number")
            extra["count"] = count
        out.append({**area, **{k: v for k, v in extra.items() if v != ""}})
    return out


def _clean_columns(raw, what: str) -> list[dict]:
    """The further figures a ranked list shows beside the one it ranks by: [{key, label, format, indicator?}]."""
    if raw in (None, []):
        return []
    if not isinstance(raw, list) or len(raw) > MAX_COLUMNS:
        raise _bad(f"{what}: columns is a list of at most {MAX_COLUMNS} {{key, label, format}}")
    out, seen = [], set()
    for j, col in enumerate(raw):
        code = _clean_indicator(col.get("indicator"), what) if isinstance(col, dict) else ""
        key = (col.get("key") or code) if isinstance(col, dict) else None
        if not isinstance(key, str) or not LAYER_ID.match(key) or key in seen:
            raise _bad(f"{what}: column {j + 1} needs its own key (lower-case letters, digits, - or _)")
        seen.add(key)
        fmt = col.get("format")
        out.append(
            {
                "key": key,
                "label": _text(col.get("label"), f"{what} column label", 80)
                or (stored.label_for(code) if code else key),
                "format": fmt if fmt in ("percent", "number", "integer") else "number",
                **({"indicator": code} if code else {}),
            }
        )
    return out


def _clean_indicator(code, what: str) -> str:
    if code in (None, ""):
        return ""
    problem = stored.problem_with(code)
    if problem:
        raise _bad(f"{what}: {problem}")
    return code


def _clean_reasons(raw, what: str) -> list[str]:
    """Why this figure ranks need, and why this source: short sentences shown beside the list."""
    if raw in (None, []):
        return []
    if not isinstance(raw, list) or len(raw) > MAX_REASONS:
        raise _bad(f"{what}: reasons is a list of at most {MAX_REASONS} sentences")
    return [_text(r, f"{what} reason", 400) for r in raw if r]


def _clean_facts(raw, columns: list[dict], what: str) -> dict:
    if raw in (None, {}):
        return {}
    known = {c["key"] for c in columns}
    if not isinstance(raw, dict) or not set(raw) <= known:
        raise _bad(f"{what}: facts gives numbers for the layer's columns ({', '.join(sorted(known)) or 'none set'})")
    read = {c["key"] for c in columns if c.get("indicator")}  # the store's, at render
    return {k: _number(v, f"{what} {k}") for k, v in raw.items() if v is not None and k not in read}


def _clean_one(raw, i: int) -> dict:
    what = f"layer {i + 1}"
    if not isinstance(raw, dict):
        raise _bad(f"{what} must be an object")
    lid = raw.get("id")
    if not isinstance(lid, str) or not LAYER_ID.match(lid):
        raise _bad(f"{what}: id must be lower-case letters, digits, - or _ (e.g. 'fms')")
    what = f"layer '{lid}'"
    kind = raw.get("kind")
    if kind not in KINDS:
        raise _bad(f"{what}: kind must be one of {', '.join(KINDS)}")
    provenance = raw.get("provenance")
    if provenance not in PROVENANCES:
        raise _bad(f"{what}: provenance must be 'real' or 'simulated'")
    layer = {
        "id": lid,
        "kind": kind,
        "title": _text(raw.get("title"), f"{what} title", 160) or lid,
        "provenance": provenance,
        "source": _text(raw.get("source"), f"{what} source"),
        "note": _text(raw.get("note"), f"{what} note"),
        "visible": raw.get("visible", True) is not False,
        "internal": bool(raw.get("internal")) or kind == "respondent_area_counts",
    }
    if raw.get("opacity") is not None:
        op = _number(raw.get("opacity"), f"{what} opacity")
        if not 0 <= op <= 1:
            raise _bad(f"{what}: opacity is between 0 and 1")
        layer["opacity"] = op
    if raw.get("line") is not None:
        layer["line"] = max(0.0, min(6.0, float(_number(raw.get("line"), f"{what} line"))))
    if raw.get("line_colour"):
        layer["line_colour"] = _colour(raw.get("line_colour"), f"{what} line_colour")

    if kind == "areas":
        style = raw.get("style") or (
            "choropleth"
            if raw.get("indicator") or any("value" in (a or {}) for a in raw.get("areas") or [])
            else "categorical"
        )
        if style not in STYLES:
            raise _bad(f"{what}: style must be categorical or choropleth")
        layer["style"] = style
        if raw.get("indicator") and style != "choropleth":
            raise _bad(f"{what}: an indicator shades a choropleth layer")
        if style == "categorical":
            cats = raw.get("categories")
            if not isinstance(cats, list) or not cats:
                raise _bad(f"{what}: a categorical layer names its categories [{{key, label, colour}}]")
            clean = []
            for j, c in enumerate(cats):
                if not isinstance(c, dict) or not isinstance(c.get("key"), str) or not c["key"]:
                    raise _bad(f"{what}: category {j + 1} needs a key")
                clean.append(
                    {
                        "key": c["key"],
                        "label": _text(c.get("label"), f"{what} category label", 120) or c["key"],
                        "colour": _colour(c.get("colour"), f"{what} category colour")
                        or CATEGORY_COLOURS[j % len(CATEGORY_COLOURS)],
                        "note": _text(c.get("note"), f"{what} category note"),
                    }
                )
            layer["categories"] = clean
            layer["_category_keys"] = {c["key"] for c in clean}
            layer["areas"] = _clean_areas(layer, raw.get("areas") or [], what, needs="category")
            layer.pop("_category_keys")
        else:
            layer["scale"] = _clean_scale(raw.get("scale") or {}, what)
            code = _clean_indicator(raw.get("indicator"), what)
            if code:
                layer["indicator"] = code
                layer["scale"]["label"] = layer["scale"]["label"] or stored.label_for(code, unit=True)
            layer["ranked"] = bool(raw.get("ranked"))
            layer["columns"] = _clean_columns(raw.get("columns"), what)
            layer["reasons"] = _clean_reasons(raw.get("reasons"), what)
            layer["areas"] = _clean_areas(layer, raw.get("areas") or [], what, needs="value")
    elif kind == "targeting":
        orgs = raw.get("orgs")
        if not isinstance(orgs, list) or not orgs:
            raise _bad(f"{what}: name the organisations, [{{org, label}}]")
        clean = []
        for j, o in enumerate(orgs):
            if isinstance(o, str):
                o = {"org": o}
            if not isinstance(o, dict) or not isinstance(o.get("org"), str) or not o["org"].strip():
                raise _bad(f"{what}: organisation {j + 1} needs an org slug")
            clean.append({"org": o["org"].strip(), "label": _text(o.get("label"), f"{what} org label", 120)})
        layer["orgs"] = clean
        layer["programme"] = _text(raw.get("programme"), f"{what} programme", 40).lower()
        layer["synthetic"] = bool(raw.get("synthetic"))
        grades = raw.get("grades")
        if grades is not None:
            if not isinstance(grades, list) or not all(isinstance(g, str) for g in grades):
                raise _bad(f"{what}: grades must be a list of grade keys")
            layer["grades"] = grades
    elif kind == "respondent_area_counts":
        sol = raw.get("solicitation")
        if sol in (None, "") or isinstance(sol, bool):
            raise _bad(f"{what}: name the call (solicitation id)")
        layer["solicitation"] = str(sol)
        layer["names_list"] = bool(raw.get("names_list"))
        layer["scale"] = _clean_scale(raw.get("scale") or {"palette": "purple"}, what)
        if raw.get("areas"):
            layer["areas"] = _clean_areas(layer, raw["areas"], what, needs="count")
    elif kind == "microplan_work_areas":
        pid = raw.get("program_id")
        if pid not in (None, "") and (isinstance(pid, bool) or not isinstance(pid, int)):
            raise _bad(f"{what}: program_id must be a whole number")
        plan_ids = raw.get("plan_ids") or []
        if not isinstance(plan_ids, list) or not all(isinstance(p, int) and not isinstance(p, bool) for p in plan_ids):
            raise _bad(f"{what}: plan_ids must be a list of plan ids")
        if plan_ids and pid in (None, ""):
            raise _bad(f"{what}: plan_ids need their program_id")
        coverage = raw.get("coverage") or {}
        if not isinstance(coverage, dict):
            raise _bad(f"{what}: coverage maps a work-area id to covered | partly | not_reached or a share 0-1")
        for k, v in coverage.items():
            _coverage_key(v, f"{what} coverage of {k}")
        layer.update({"program_id": pid if pid not in ("",) else None, "plan_ids": plan_ids, "coverage": coverage})
        by_day = _clean_coverage_by_day(raw.get("coverage_by_day"), what)
        if by_day:
            layer["coverage_by_day"] = by_day
    return layer


def _clean_coverage_by_day(raw, what: str) -> dict:
    """ISO date -> coverage at the end of that day, in date order."""
    if raw in (None, "", {}):
        return {}
    if not isinstance(raw, dict):
        raise _bad(f"{what}: coverage_by_day maps a date (YYYY-MM-DD) to that day's coverage")
    if len(raw) > MAX_COVERAGE_DAYS:
        raise _bad(f"{what}: coverage_by_day has at most {MAX_COVERAGE_DAYS} days")
    for day, coverage in raw.items():
        try:
            ok = date.fromisoformat(day).isoformat() == day
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise _bad(f"{what}: {day} is not a date (YYYY-MM-DD)")
        if not isinstance(coverage, dict):
            raise _bad(f"{what}: coverage on {day} maps a work-area id to its coverage")
        for k, v in coverage.items():
            _coverage_key(v, f"{what} coverage of {k} on {day}")
    return {day: raw[day] for day in sorted(raw)}


def coverage_day(layer: dict, day: str | None) -> str | None:
    """The recorded day a layer shows for ``day``: that day, else the last one before it, else the last."""
    days = sorted(layer.get("coverage_by_day") or {})
    if not days:
        return None
    if not day:
        return days[-1]
    before = [d for d in days if d <= day]
    return before[-1] if before else days[0]


def _clean_scale(raw, what: str) -> dict:
    if not isinstance(raw, dict):
        raise _bad(f"{what}: scale must be an object")
    palette = raw.get("palette") or "orange"
    if palette not in SEQUENTIAL:
        raise _bad(f"{what}: palette must be one of {', '.join(SEQUENTIAL)}")
    scale = {
        "palette": palette,
        "label": _text(raw.get("label"), f"{what} scale label", 160),
        "format": raw.get("format") if raw.get("format") in ("percent", "number", "integer") else "number",
    }
    breaks = raw.get("breaks")
    if breaks is not None:
        if (
            not isinstance(breaks, list)
            or not 1 <= len(breaks) <= 4
            or any(isinstance(b, bool) or not isinstance(b, (int, float)) for b in breaks)
            or sorted(breaks) != breaks
        ):
            raise _bad(f"{what}: breaks are 1-4 ascending numbers (the upper bounds of all but the last band)")
        scale["breaks"] = breaks
    return scale


def clean_layers(raw) -> list[dict]:
    """A caller's layers, checked and stored (each area's outline resolved once, here)."""
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise _bad("layers must be a list")
    if len(raw) > MAX_LAYERS:
        raise _bad(f"a map view has at most {MAX_LAYERS} layers")
    out = [_clean_one(item, i) for i, item in enumerate(raw)]
    ids = [layer["id"] for layer in out]
    dupes = sorted({x for x in ids if ids.count(x) > 1})
    if dupes:
        raise _bad(f"layer ids must be unique: {', '.join(dupes)}")
    return out


def merge_layers(existing: list[dict], new: list[dict], remove=()) -> list[dict]:
    """Replace layers by id, append new ones, drop `remove`; order kept."""
    by_id = {layer["id"]: layer for layer in new}
    out = [by_id.pop(layer["id"], layer) for layer in existing if layer["id"] not in set(remove)]
    out.extend(layer for layer in new if layer["id"] in by_id)
    return out


# -- who may see what ----------------------------------------------------------


def may_read_responses(caller, solicitation) -> bool:
    """Who may see a call's respondents: its owner and support, or a directory round's readers."""
    from connect_labs.solicitations import access

    return access.can_read_round_responses(caller, solicitation) or access.can_manage(caller, solicitation)


def _solicitation(key):
    from connect_labs.solicitations.local_models import Solicitation

    key = str(key).strip()
    qs = Solicitation.objects.select_related("owner_org")
    if key.isdigit():
        found = qs.filter(pk=int(key)).first()
        if found:
            return found
    return qs.filter(slug=key).first() if hasattr(Solicitation, "slug") else None


def may_see_layer(layer: dict, caller, user) -> bool:
    """An internal layer is drawn only for its readers; every other layer for anyone who may see the view."""
    from connect_labs.utils.dimagi_user import is_dimagi_staff

    if layer["kind"] == "respondent_area_counts":
        sol = _solicitation(layer.get("solicitation"))
        return sol is not None and may_read_responses(caller, sol)
    if layer.get("internal"):
        return is_dimagi_staff(user)
    return True


# -- drawing for one reader ----------------------------------------------------


def _fmt(value, fmt: str) -> str:
    if value is None:
        return ""
    if fmt == "percent":
        return f"{value * 100:.0f}%"
    if fmt == "integer" or float(value).is_integer():
        return f"{int(round(value)):,}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def _bands(values: list[float], scale: dict) -> tuple[list[float], list[str]]:
    """Upper bounds of every band but the last, and the band colours."""
    colours = SEQUENTIAL[scale.get("palette") or "orange"]
    breaks = scale.get("breaks")
    if not breaks:
        vals = sorted(values)
        if not vals or vals[0] == vals[-1]:
            return [], colours[-1:]
        n = min(len(colours), len(set(vals)))
        breaks = []
        for k in range(1, n):
            b = vals[min(len(vals) - 1, math.ceil(k * len(vals) / n) - 1)]
            if not breaks or b > breaks[-1]:
                breaks.append(b)
        breaks = [b for b in breaks if b < vals[-1]]
    n = len(breaks) + 1
    picked = [colours[round(i * (len(colours) - 1) / (n - 1))] for i in range(n)] if n > 1 else colours[-1:]
    return list(breaks), picked


def _band_of(value: float, breaks: list[float]) -> int:
    for i, b in enumerate(breaks):
        if value <= b:
            return i
    return len(breaks)


def _choropleth(rows: list[dict], scale: dict) -> tuple[list[dict], list[dict]]:
    """rows [{area, value, name, tip}] -> painted areas and the legend (with counts)."""
    if not rows:
        return [], []
    values = [r["value"] for r in rows]
    breaks, colours = _bands(values, scale)
    fmt = scale.get("format") or "number"
    legend = []
    lo = min(values) if values else None
    for i, colour in enumerate(colours):
        low = lo if i == 0 else breaks[i - 1]
        high = breaks[i] if i < len(breaks) else (max(values) if values else None)
        if fmt == "integer":
            # Whole counts: say the counts each band holds ("2 to 3", "4 or more").
            first = int(lo) if i == 0 else int(low) + 1
            if i == len(colours) - 1 and breaks:
                label = f"{first} or more"
            else:
                label = str(first) if first >= int(high) else f"{first} to {int(high)}"
        elif i == 0:
            label = f"up to {_fmt(high, fmt)}" if breaks else _fmt(high, fmt)
        elif i == len(colours) - 1:
            label = f"over {_fmt(low, fmt)}"
        else:
            label = f"{_fmt(low, fmt)} to {_fmt(high, fmt)}"
        legend.append({"label": label, "colour": colour, "count": 0})
    painted = []
    for r in rows:
        band = _band_of(r["value"], breaks)
        legend[band]["count"] += 1
        painted.append({"geometry": r["geometry"], "colour": colours[band], "name": r["name"], "tip": r["tip"]})
    return painted, legend


def _tip(*parts) -> str:
    return "\n".join(p for p in parts if p)


def _stored_facts(layer: dict, area: dict) -> list[str]:
    """An area's figures for the columns read from the store, as tooltip lines (typed ones are the caller's `tip`)."""
    facts = area.get("facts") or {}
    return [
        f"{c['label']}: {_fmt(facts[c['key']], c['format']) if c['key'] in facts else 'no data'}"
        for c in layer.get("columns") or []
        if c.get("indicator")
    ]


def ranking(layer: dict) -> dict:
    """A choropleth layer as a list, highest value first: rank, colour band, value and the layer's other columns.

    Areas with the same value share a rank. An area with no figure is not ranked.
    """
    layer = stored.with_stored(layer)
    scale = layer.get("scale") or {}
    fmt = scale.get("format") or "number"
    columns = layer.get("columns") or []
    valued = [a for a in layer.get("areas") or [] if isinstance(a.get("value"), (int, float))]
    breaks, colours = _bands([a["value"] for a in valued], scale) if valued else ([], [])
    rows, rank, last = [], 0, None
    for i, a in enumerate(sorted(valued, key=lambda a: (-a["value"], a.get("name", "")))):
        if a["value"] != last:
            rank, last = i + 1, a["value"]
        facts = a.get("facts") or {}
        rows.append(
            {
                "rank": rank,
                "key": a["key"],
                "name": a.get("name", ""),
                "parent_name": a.get("parent_name", ""),
                "country": a.get("country", ""),
                "level": a.get("level"),
                "value": _fmt(a["value"], fmt),
                "colour": colours[_band_of(a["value"], breaks)],
                "facts": [_fmt(facts.get(c["key"]), c["format"]) for c in columns],
            }
        )
    return {"value_label": scale.get("label", ""), "columns": columns, "rows": rows, "of": len(rows)}


def _render_areas(layer: dict) -> dict:
    layer = stored.with_stored(layer)
    if layer.get("style") == "categorical":
        cats = {c["key"]: c for c in layer.get("categories") or []}
        counts = {k: 0 for k in cats}
        areas = []
        for a in layer.get("areas") or []:
            cat = cats.get(a.get("category"))
            if not cat:
                continue
            counts[cat["key"]] += 1
            areas.append(
                {
                    "geometry": a.get("geometry"),
                    "colour": cat["colour"],
                    "name": a.get("name", ""),
                    "tip": _tip(a.get("label") or cat["label"], a.get("tip"), a.get("cite")),
                }
            )
        legend = [
            {"label": c["label"], "colour": c["colour"], "count": counts[k], "note": c.get("note", "")}
            for k, c in cats.items()
        ]
        return {"areas": areas, "legend": legend, "opacity_default": DEFAULT_OPACITY["categorical"]}
    scale = layer.get("scale") or {}
    fmt = scale.get("format") or "number"
    rows = [
        {
            "geometry": a.get("geometry"),
            "value": a["value"],
            "name": a.get("name", ""),
            "tip": _tip(
                f"{scale.get('label') or 'Value'}: {_fmt(a['value'], fmt)}",
                a.get("label"),
                *_stored_facts(layer, a),
                a.get("tip"),
                a.get("cite"),
            ),
        }
        for a in layer.get("areas") or []
        if isinstance(a.get("value"), (int, float))
    ]
    areas, legend = _choropleth(rows, scale)
    problems = []
    without = [a for a in layer.get("areas") or [] if not isinstance(a.get("value"), (int, float))]
    if without:
        areas += [
            {
                "geometry": a.get("geometry"),
                "colour": NO_DATA_COLOUR,
                "name": a.get("name", ""),
                "tip": _tip(f"{scale.get('label') or 'Value'}: no data", a.get("label"), *_stored_facts(layer, a)),
            }
            for a in without
        ]
        legend.append({"label": "No data", "colour": NO_DATA_COLOUR, "count": len(without)})
        names = ", ".join(a.get("name", "") for a in without[:10])
        problems.append(f"No figure for {names}{f' and {len(without) - 10} more' if len(without) > 10 else ''}.")
    return {
        "problems": problems,
        "source": layer.get("source_line", layer.get("source", "")),
        "areas": areas,
        "legend": legend,
        "ranking": ranking(layer) if layer.get("ranked") else None,
        "reasons": layer.get("reasons") or [],
        "scale_label": scale.get("label", ""),
        "opacity_default": DEFAULT_OPACITY["choropleth"],
    }


def _render_targeting(layer: dict, caller) -> dict:
    from connect_labs.solicitations import access, targeting

    vocab = targeting.vocabulary()
    grades = {g["key"]: g for g in vocab["grades"]}
    shown = set(layer.get("grades") or grades)
    labels, orgs, problems = {}, [], []
    for o in layer.get("orgs") or []:
        org = access.resolve_org(o["org"])
        if org is None:
            problems.append(f"No organisation {o['org']}")
            continue
        if not targeting.may_read(caller, org):
            problems.append("An organisation's grades are not shown to you")
            continue
        orgs.append(org)
        labels[org.pk] = o.get("label") or org.name
    programme = layer.get("programme") or None  # none named: every programme
    subs = (
        targeting.current_views(orgs=orgs, programme=programme, synthetic=layer.get("synthetic", False))
        if orgs
        else []
    )
    counts, areas, groups = {}, [], []
    seen_orgs = set()
    for sub in subs:
        label = labels.get(sub.org_id, sub.org.name)
        n = 0
        for row in sub.areas.all():
            if row.grade not in shown:
                continue
            grade = grades.get(row.grade, {})
            counts[row.grade] = counts.get(row.grade, 0) + 1
            if row.area.get("geometry"):
                n += 1
                areas.append(
                    {
                        "geometry": row.area["geometry"],
                        "colour": grade.get("colour") or "#6b7280",
                        "name": f"{label}: {row.name}",
                        "tip": _tip(grade.get("label", row.grade), row.note),
                    }
                )
        seen_orgs.add(sub.org_id)
        groups.append({"label": label, "count": n})
    for org in orgs:
        if org.pk not in seen_orgs:
            problems.append(f"{labels[org.pk]}: no current submission for this programme")
    legend = [
        {"label": g["label"], "colour": g.get("colour"), "count": counts.get(g["key"], 0)}
        for g in vocab["grades"]
        if g["key"] in shown and counts.get(g["key"])
    ]
    return {
        "areas": areas,
        "legend": legend,
        "groups": groups,
        "problems": problems,
        "opacity_default": DEFAULT_OPACITY["targeting"],
    }


def _respondent_rows(sol) -> tuple[dict, dict, int, int]:
    """From the respondents' own records: area key -> area, area key -> org names, respondents, those with areas."""
    from connect_labs.solicitations.geography_models import OrgServiceAreas
    from connect_labs.solicitations.targeting_models import TargetingSubmission

    org_ids = set(
        sol.responses.exclude(llo_entity=None).exclude(status="draft").values_list("llo_entity_id", flat=True)
    )
    areas, names, with_areas = {}, {}, 0
    by_org: dict[int, dict] = {oid: {} for oid in org_ids}
    for sub in TargetingSubmission.objects.filter(
        org_id__in=org_ids, superseded_by__isnull=True, synthetic=False
    ).prefetch_related("areas"):
        for row in sub.areas.all():
            by_org[sub.org_id].setdefault(row.area.get("key") or row.name, row.area)
    for rec in OrgServiceAreas.objects.filter(org_id__in=org_ids).select_related("org"):
        for a in rec.areas or []:
            if a.get("no_detail"):
                continue
            by_org[rec.org_id].setdefault(a.get("key") or a.get("name"), a)
    from connect_labs.labs.models import LabsOrg

    org_names = dict(LabsOrg.objects.filter(pk__in=org_ids).values_list("pk", "name"))
    for oid, mine in by_org.items():
        if mine:
            with_areas += 1
        for key, a in mine.items():
            areas.setdefault(key, a)
            names.setdefault(key, []).append(org_names.get(oid, ""))
    return areas, names, len(org_ids), with_areas


def _render_counts(layer: dict) -> dict:
    sol = _solicitation(layer.get("solicitation"))
    problems, names_by_area = [], {}
    if layer.get("areas"):
        rows = [
            {
                "geometry": a.get("geometry"),
                "value": a["count"],
                "name": a.get("name", ""),
                "tip": _tip(
                    f"{a['count']} organisation{'s' if a['count'] != 1 else ''} say they work here", a.get("tip")
                ),
            }
            for a in layer["areas"]
            if a.get("count")
        ]
        basis = "counted from the answers"
    else:
        found, names, n_resp, n_with = _respondent_rows(sol) if sol else ({}, {}, 0, 0)
        rows = [
            {
                "geometry": a.get("geometry"),
                "value": len(names[key]),
                "name": a.get("name", ""),
                "tip": f"{len(names[key])} organisation{'s' if len(names[key]) != 1 else ''} say they work here",
            }
            for key, a in found.items()
            if a.get("geometry")
        ]
        names_by_area = {found[k].get("name", k): sorted(v) for k, v in names.items()}
        basis = f"from the respondents' own areas: {n_with} of {n_resp} gave any"
        if n_resp and n_with * 2 < n_resp:
            problems.append(
                "Most respondents have no structured areas; give inline counts per area (computed from their answers)."
            )
    scale = {**(layer.get("scale") or {}), "format": "integer"}
    areas, legend = _choropleth(rows, scale)
    out = {
        "areas": areas,
        "legend": legend,
        "scale_label": "Organisations that say they work here",
        "problems": problems,
        "basis": basis,
        "opacity_default": DEFAULT_OPACITY["counts"],
    }
    if layer.get("names_list") and names_by_area:
        out["names"] = [{"area": k, "orgs": v} for k, v in sorted(names_by_area.items())]
    return out


def _coverage_key(value, what: str) -> str:
    if value in (None, ""):
        return "unknown"
    if isinstance(value, str):
        if value not in {c["key"] for c in COVERAGE}:
            raise _bad(f"{what} must be covered | partly | not_reached or a share 0-1")
        return value
    share = _number(value, what)
    if share >= COVERED_FROM:
        return "covered"
    return "partly" if share > 0 else "not_reached"


def _render_microplans(layer: dict, user, day: str | None = None) -> dict:
    colours = {c["key"]: c for c in COVERAGE}
    counts = {c["key"]: 0 for c in COVERAGE}
    areas, points, problems = [], [], []
    shown = coverage_day(layer, day)
    coverage = layer["coverage_by_day"][shown] if shown else layer.get("coverage") or {}
    for plan_id in layer.get("plan_ids") or []:
        try:
            from connect_labs.mcp.tools.microplans import _data_access, _require_program_access

            _require_program_access(user, layer["program_id"])
            da = _data_access(user, layer["program_id"])
            try:
                plan = da.get_plan(int(plan_id))
            finally:
                da.close()
        except Exception:  # noqa: BLE001 -- a plan we cannot read is said, not a broken page
            logger.info("map view: plan %s of program %s not readable", plan_id, layer.get("program_id"))
            plan = None
        if plan is None:
            problems.append(f"Plan {plan_id} could not be read")
            continue
        for w in plan.work_areas:
            wid = str(w.get("id"))
            props = w.get("properties") or {}
            # A chosen day speaks for every area: one it does not name was not reached yet, so the
            # plan's own (latest) coverage must not show through.
            raw = coverage.get(f"{plan_id}:{wid}", coverage.get(wid, None if shown else props.get("coverage")))
            try:
                key = _coverage_key(raw, "coverage")
            except ValidationError:
                key = "unknown"
            counts[key] += 1
            c = colours[key]
            name = f"{plan.name}: work area {wid}"
            item = {"colour": c["colour"], "name": name, "tip": c["label"]}
            if w.get("geometry"):
                areas.append({**item, "geometry": w["geometry"]})
            else:
                centroid = w.get("centroid") or [None, None]
                points.append({**item, "lon": centroid[0], "lat": centroid[1]})
    legend = [{"label": c["label"], "colour": c["colour"], "count": counts[c["key"]]} for c in COVERAGE]
    return {
        "areas": areas,
        "points": points,
        "legend": legend,
        "problems": problems,
        "opacity_default": DEFAULT_OPACITY["microplans"],
        **({"day": shown, "days": sorted(layer["coverage_by_day"])} if shown else {}),
    }


def render(view, caller, user, *, shown_ids=None, day=None) -> dict:
    """What one reader sees: the layers they may see, drawn; how many internal layers were left out.

    ``shown_ids`` (from ``?layers=``) chooses which start switched on; else each layer's ``visible``.
    ``day`` (from ``?day=``) is the day a layer with ``coverage_by_day`` shows.
    """
    drawn, withheld = [], 0
    for layer in view.layers or []:
        if not may_see_layer(layer, caller, user):
            withheld += 1
            continue
        try:
            body = {
                "areas": _render_areas,
                "targeting": lambda la: _render_targeting(la, caller),
                "respondent_area_counts": _render_counts,
                "microplan_work_areas": lambda la: _render_microplans(la, user, day),
            }[layer["kind"]](layer)
        except Exception:  # noqa: BLE001 -- one broken layer must not take the map down
            logger.exception("map view %s: layer %s failed", view.slug, layer.get("id"))
            body = {"areas": [], "legend": [], "problems": ["This layer could not be drawn."]}
        visible = (layer["id"] in shown_ids) if shown_ids is not None else layer.get("visible", True)
        drawn.append(
            {
                "id": layer["id"],
                "kind": layer["kind"],
                "title": layer["title"],
                "provenance": layer["provenance"],
                "provenance_label": PROVENANCES[layer["provenance"]],
                "source": layer.get("source", ""),
                "note": layer.get("note", ""),
                "internal": layer.get("internal", False),
                "visible": visible,
                "opacity": layer.get("opacity", body.pop("opacity_default", 0.45)),
                "line": layer.get("line"),
                "line_colour": layer.get("line_colour"),
                **{k: v for k, v in body.items() if k != "opacity_default"},
            }
        )
    return {"layers": drawn, "withheld": withheld}


def summary(layer: dict) -> dict:
    """A stored layer without its outlines (what map_view_get returns by default), stored indicators' figures read."""
    layer = stored.with_stored(layer)
    out = {k: v for k, v in layer.items() if k not in ("areas", "coverage_by_day")}
    if layer.get("coverage_by_day"):
        out["coverage_days"] = sorted(layer["coverage_by_day"])
    if "areas" in layer:
        out["areas"] = [{k: v for k, v in a.items() if k != "geometry"} for a in layer["areas"]]
    return out
