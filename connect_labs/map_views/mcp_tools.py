"""map_view_* MCP tools: save, read and list layered maps (docs/map-views.md).

Every tool runs as the caller through `service.py`: anyone signed in may make a map view;
only its owner and Dimagi staff change it; internal layers are withheld from a reader who
may not see them (`layers.may_see_layer`), in a tool result exactly as on the page.
"""

from __future__ import annotations

from django.core.exceptions import PermissionDenied, ValidationError

from connect_labs.mcp.outline import outline
from connect_labs.mcp.tool_registry import MCPToolError, register

from . import layers, service
from .models import VISIBILITIES, MapView

_LAYER = {
    "type": "object",
    "description": (
        "One layer. Every layer: `id` (lower-case, e.g. 'fms'; the ?layers= key), `kind`, `title`, "
        "`provenance` ('real' | 'simulated', shown as a badge), `source` (the citation line), `note`, "
        "`visible` (on when the page opens; default true), `internal` (Dimagi staff only), `opacity` 0-1, "
        "`line` (outline width), `line_colour`.\n"
        "kind 'areas': `style` 'categorical' with `categories` [{key, label, colour, note}] and `areas` "
        "[admin area as solicitation_area_search returns it + `category`, `label`, `tip`, `cite` (its "
        "citation)], or "
        "'choropleth' with `scale` {label, palette: orange|blue|purple|green, format: number|percent|integer, "
        "breaks?} and areas carrying a numeric `value` (+ `label`, `tip`, `cite` per value). `ranked: true` also "
        "writes the areas beside the map as a list, highest value first, with up to 6 further `columns` [{key, "
        "label, format}] filled from each area's `facts` {column key: number}, and `reasons` [sentence]: why this "
        "figure and this source. `indicator` (a code from indicators_list) in place of the areas' values, or on a "
        "column in place of its facts, reads the figure and its citation from the indicator store each time the map "
        "is drawn: it stays in step with the store, needs no `value` or `source`, and an area without a stored "
        "figure shows as no data. A call can show such a layer as its need map (targeting_call_need_map_set).\n"
        "kind 'targeting': `orgs` [{org: slug, label: 'Baidoa partner'}] (the label is shown instead of the "
        "name), `programme` (e.g. 'chc'), `synthetic`, `grades`? (keys to show; default all). Painted by grade.\n"
        "kind 'respondent_area_counts' (always internal: only readers of the call's responses; counts only, "
        "never names on the map): `solicitation` (id), `areas`? [admin area + `count`] (inline counts "
        "computed from the answers; else counted from the respondents' targeting and service areas), "
        "`names_list` (default false: a names-by-area list for those readers), `scale`.\n"
        "kind 'microplan_work_areas': `program_id`, `plan_ids` [plan id] (may be empty until the plans "
        "exist), `coverage` {work-area id or 'plan:wa': 'covered'|'partly'|'not_reached' or a share 0-1}; "
        "`coverage_by_day` {'YYYY-MM-DD': that same mapping as it stood at the end of that day} puts a day "
        "picker on the page (`?day=` links to one day; the last day shows by default; an area a day leaves "
        "out has no coverage yet). map_view_get lists its dates as `coverage_days`."
    ),
    "properties": {
        "id": {"type": "string"},
        "kind": {"type": "string", "enum": list(layers.KINDS)},
        "title": {"type": "string"},
        "provenance": {"type": "string", "enum": list(layers.PROVENANCES)},
    },
    "required": ["id", "kind", "provenance"],
}


def _error(exc):
    if isinstance(exc, ValidationError):
        msgs = exc.message_dict if hasattr(exc, "error_dict") else {"error": exc.messages}
        return MCPToolError("INVALID_ARGUMENT", "; ".join(f"{k}: {' '.join(v)}" for k, v in msgs.items()))
    if isinstance(exc, PermissionDenied):
        return MCPToolError("PERMISSION_DENIED", str(exc) or "Not allowed")
    if isinstance(exc, MapView.DoesNotExist):
        return MCPToolError("NOT_FOUND", str(exc))
    raise exc


@register(
    name="map_view_set",
    is_write=True,
    description=(
        "Create or change a saved map view: a named, layered map drawn read-only on labs' shared area map at "
        "/labs/maps/<slug>/, each layer toggleable, badged Real or Simulated and with its source line. "
        "`layers` replaces the whole list; with `merge: true` each given layer replaces the one with its id "
        "and new ids are appended; `remove_layers` drops ids. Areas' outlines are resolved here, once. "
        "Anyone signed in may create one; only its owner or Dimagi staff change it. Returns the view and its "
        "`url` (add ?layers=a,b to choose what is on, &at=lat,lng,zoom to open at a place, &present=1 to hide "
        "labs' chrome for a screenshot)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "Lower-case letters, digits and hyphens."},
            "title": {"type": "string"},
            "description": {"type": "string"},
            "country": {"type": "string", "description": "ISO alpha-3, e.g. SOM."},
            "visibility": {"type": "string", "enum": [k for k, _ in VISIBILITIES]},
            "layers": {"type": "array", "items": _LAYER, "maxItems": layers.MAX_LAYERS},
            "merge": {"type": "boolean", "default": False},
            "remove_layers": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["slug"],
        "additionalProperties": False,
    },
)
def map_view_set(
    user,
    slug: str,
    title=None,
    description=None,
    country=None,
    visibility=None,
    layers=None,
    merge: bool = False,
    remove_layers=None,
) -> dict:
    try:
        view, created = service.save(
            user,
            slug,
            title=title,
            description=description,
            country=country,
            visibility=visibility,
            layers=layers,
            merge=merge,
            remove_layers=remove_layers or (),
        )
    except (ValidationError, PermissionDenied) as exc:
        raise _error(exc) from exc
    return {"created": created, **service.describe(view, user)}


@register(
    name="map_view_get",
    description=(
        "One saved map view: its layers as stored (without outlines unless `geometry`), and its url. An "
        "internal layer the caller may not see comes back as {id, kind, title, withheld: true}. A map with many "
        "areas or coverage days is long: `summary: true` gives every layer with its large parts as {omitted, "
        "items, chars}, and `layer` then reads one layer in full."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string"},
            "geometry": {"type": "boolean", "default": False},
            "summary": {"type": "boolean", "default": False, "description": "Sizes in place of the large parts."},
            "layer": {"type": "string", "description": "Only the layer with this id."},
        },
        "required": ["slug"],
        "additionalProperties": False,
    },
)
def map_view_get(user, slug: str, geometry: bool = False, summary: bool = False, layer: str | None = None) -> dict:
    try:
        view = service.get(user, slug)
    except MapView.DoesNotExist as exc:
        raise _error(exc) from exc
    out = service.describe(view, user, geometry=geometry)
    if layer:
        ids = [la["id"] for la in out["layers"]]
        if layer not in ids:
            raise MCPToolError("NOT_FOUND", f"No layer {layer} on map view {slug}. Its layers: {', '.join(ids)}.")
        out["layers"] = [la for la in out["layers"] if la["id"] == layer]
    if summary:
        out["layers"] = [outline(la) for la in out["layers"]]
    return out


@register(
    name="map_view_list",
    description="The saved map views the caller may open: slug, title, country, layer ids and url.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
)
def map_view_list(user) -> dict:
    return {
        "views": [
            {
                "slug": v.slug,
                "title": v.title,
                "country": v.country,
                "layers": [la.get("id") for la in v.layers or []],
                "url": service.url(v),
            }
            for v in service.visible_to(user)
        ]
    }
