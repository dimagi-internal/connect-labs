"""Geography tools: where an organisation works, and links that set it (or a call's limits) without a login.

Every tool runs as the caller through `solicitations/geography.py`, which checks
standing the same way the signed-in pages do: an organisation's members (and
platform support) set its service areas and issue links for them; a call's
managers issue links for its area limits. A raw link is returned once, by the
call that issues it, and is never readable again.
"""

from __future__ import annotations

from django.core.exceptions import PermissionDenied, ValidationError

from connect_labs.solicitations import access, geography, service_areas
from connect_labs.solicitations.geography_models import GeographyLink

from ..tool_registry import MCPToolError, register
from .solicitations import _AREA_DESCRIPTOR, _coerce_id, _da, _mcp_error

_TARGET = (
    "Name exactly one target: `org` (an organisation slug, Connect slug or id) for a link that sets where that "
    "organisation works, or `solicitation_id` for a link that sets that call's area limits."
)


def _org(key):
    org = access.resolve_org(key) if key not in (None, "") else None
    if org is None:
        raise MCPToolError("NOT_FOUND", f"No organisation {key!r} in labs")
    return org


def _call(user, solicitation_id):
    solicitation = _da(user).get_solicitation_by_id(_coerce_id(solicitation_id))
    if solicitation is None:
        raise MCPToolError("NOT_FOUND", f"Solicitation {solicitation_id} not found")
    return solicitation


def _target(user, org, solicitation_id):
    if (org in (None, "")) == (solicitation_id in (None, "")):
        raise MCPToolError("INVALID_ARGUMENT", _TARGET)
    if solicitation_id not in (None, ""):
        return None, _call(user, solicitation_id)
    return _org(org), None


@register(
    name="org_service_areas_get",
    description=(
        "Where an organisation says it works: the admin areas set by its members or through a geography link, "
        "plus every area its current targeting submissions grade as working there (targeting_current for the "
        "grades). Returns each area's name, level and parent (no outlines), and, for its members and Dimagi staff "
        "only, how easy each place is to reach (`reach`; null for anyone else)."
    ),
    input_schema={
        "type": "object",
        "properties": {"org": {"type": "string", "description": "Organisation slug, Connect slug or id."}},
        "required": ["org"],
        "additionalProperties": False,
    },
)
def org_service_areas_get(user, org: str) -> dict:
    target = _org(org)
    record = geography.org_areas_record(target)
    areas = list(record.areas) if record else []
    # How easy each place is to reach is the organisation's own operating knowledge: shown to its
    # members, platform support and Dimagi staff (who ask for it), and to no one else.
    caller = _da(user).caller
    may_see_reach = access.can_manage_org(caller, target) or geography.may_ask_many(caller)
    return {
        "org": target.slug,
        "org_name": target.name,
        "areas": service_areas.without_geometry(areas),
        "described": service_areas.describe(areas),
        # How easy each place is to reach: a whole country is rated region by region (`reach`).
        "reach": (
            [
                {k: r.get(k) for k in ("key", "name", "level", "country", "whole_country", "reach")}
                for r in (record.reach if record else [])
            ]
            if may_see_reach
            else None
        ),
        "updated_at": record.updated_at.isoformat() if record else None,
        "updated_via_link_id": record.updated_via_id if record else None,
    }


@register(
    name="org_service_areas_set",
    is_write=True,
    description=(
        "Set where an organisation works (members of that organisation, or platform support). Replaces the whole "
        "plain list, keeping the one it replaces in the targeting history; for graded areas per programme use "
        "targeting_submit. Find each area with solicitation_area_search and pass it through unchanged. "
        "Optionally `reach`: how easy each place is to reach (easy, moderate, hard), keyed by the place's key; "
        "a whole country is rated by its first-level regions. Only pass ratings the organisation gave."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "org": {"type": "string", "description": "Organisation slug, Connect slug or id."},
            "areas": {"type": "array", "items": _AREA_DESCRIPTOR, "minItems": 1},
            "reach": {
                "type": "object",
                "description": "{place key: easy|moderate|hard}, as the organisation said it.",
                "additionalProperties": {"type": "string", "enum": ["easy", "moderate", "hard"]},
            },
        },
        "required": ["org", "areas"],
        "additionalProperties": False,
    },
)
def org_service_areas_set(user, org: str, areas: list, reach: dict | None = None) -> dict:
    target = _org(org)
    try:
        record = geography.set_org_areas(_da(user).caller, target, areas, user=user, reach_raw=reach)
    except (ValidationError, PermissionDenied) as exc:
        raise _mcp_error(exc) from exc
    return {
        "org": target.slug,
        "described": service_areas.describe(record.areas),
        "reach_rated": len(record.reach or []),
        "updated_at": record.updated_at.isoformat(),
    }


@register(
    name="geography_link_issue",
    is_write=True,
    description=(
        "Issue a private link that lets someone WITHOUT a labs login set where an organisation works, or a call's "
        "area limits, on a map. " + _TARGET + " The URL is returned once and never again: send it to the person. "
        "Default 30 days, at most 90; revoke with geography_link_revoke."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "org": {"type": "string", "description": "Organisation slug, Connect slug or id (org link)."},
            "solicitation_id": {"type": ["string", "integer"], "description": "The call's id (call link)."},
            "label": {"type": "string", "description": "Who the link is for, shown on the links list."},
            "days": {"type": "integer", "minimum": 1, "maximum": geography.MAX_DAYS},
            "targeting": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Org links only: ask for graded areas per programme (targeting_submit), with the "
                    "organisation's earlier submissions shown to compare, instead of a plain list."
                ),
            },
            "programme": {
                "type": "string",
                "description": "With targeting: fix the programme (targeting_vocabulary); omit to let them choose.",
            },
            "answers_solicitation_id": {
                "type": ["string", "integer"],
                "description": (
                    "With targeting: the call this asks for. What is saved is the organisation's answer to that "
                    "call (its page: /solicitations/<id>/area-answers/), and the page shows the call's need map."
                ),
            },
            "synthetic": {
                "type": "boolean",
                "default": False,
                "description": "With targeting: for a simulation; what is saved stays on the simulated chain.",
            },
        },
        "additionalProperties": False,
    },
)
def geography_link_issue(
    user,
    org=None,
    solicitation_id=None,
    label: str = "",
    days: int | None = None,
    targeting: bool = False,
    programme: str = "",
    answers_solicitation_id=None,
    synthetic: bool = False,
) -> dict:
    target_org, solicitation = _target(user, org, solicitation_id)
    answers = _call(user, answers_solicitation_id) if answers_solicitation_id not in (None, "") else None
    try:
        link, raw = geography.issue_link(
            _da(user).caller,
            org=target_org,
            solicitation=solicitation,
            label=label,
            days=days,
            user=user,
            targeting_mode=targeting,
            programme=programme,
            answers=answers,
            synthetic=synthetic,
        )
    except (ValidationError, PermissionDenied) as exc:
        raise _mcp_error(exc) from exc
    return {"url": geography.link_url(None, raw), "link": geography.serialize_link(link)}


@register(
    name="geography_link_list",
    description="The geography links issued for one organisation's areas or one call's limits. " + _TARGET,
    input_schema={
        "type": "object",
        "properties": {
            "org": {"type": "string"},
            "solicitation_id": {"type": ["string", "integer"]},
        },
        "additionalProperties": False,
    },
)
def geography_link_list(user, org=None, solicitation_id=None) -> dict:
    target_org, solicitation = _target(user, org, solicitation_id)
    caller = _da(user).caller
    allowed = (
        access.can_manage(caller, solicitation)
        if solicitation is not None
        else access.can_manage_org(caller, target_org)
    )
    if not allowed:
        raise MCPToolError(
            "PERMISSION_DENIED", "Only whoever manages the target (or platform support) can list its links"
        )
    links = geography.links_for(org=target_org, solicitation=solicitation)
    return {"links": [geography.serialize_link(link) for link in links]}


@register(
    name="geography_link_revoke",
    is_write=True,
    description="Revoke a geography link by its id (from geography_link_list). It stops working at once.",
    input_schema={
        "type": "object",
        "properties": {"link_id": {"type": "integer"}},
        "required": ["link_id"],
        "additionalProperties": False,
    },
)
def geography_link_revoke(user, link_id: int) -> dict:
    link = GeographyLink.objects.select_related("org", "solicitation").filter(pk=_coerce_id(link_id)).first()
    if link is None:
        raise MCPToolError("NOT_FOUND", f"No geography link {link_id}")
    try:
        geography.revoke_link(_da(user).caller, link, user=user)
    except PermissionDenied as exc:
        raise _mcp_error(exc) from exc
    return {"link": geography.serialize_link(link)}
