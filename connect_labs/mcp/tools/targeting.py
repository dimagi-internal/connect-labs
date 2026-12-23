"""Targeting tools: where an organisation says it could run a programme, area by area, graded.

Every tool runs as the caller through `solicitations/targeting.py`: an
organisation's members, platform support and Dimagi staff read and write its
submissions. A submission is never edited; a new one supersedes the current one,
and the history stays readable (`targeting_history`, `targeting_compare`).
`org_service_areas_get` keeps answering "where does it work", now derived from
these submissions.
"""

from __future__ import annotations

from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError

from connect_labs.solicitations import targeting
from connect_labs.solicitations.local_models import SolicitationResponse
from connect_labs.solicitations.targeting_models import SOURCES, TargetingSubmission

from ..tool_registry import MCPToolError, register
from .geography import _call, _org
from .solicitations import _AREA_DESCRIPTOR, _coerce_id, _da, _mcp_error

_GRADED_AREA = {
    "type": "object",
    "description": (
        "An admin area exactly as solicitation_area_search returns it, plus `grade` (a key from "
        'targeting_vocabulary), and optionally `note` and `evidence` (e.g. {"population": 52000, '
        '"access": "road, dry season only"}).'
    ),
    "properties": {
        **_AREA_DESCRIPTOR["properties"],
        "grade": {"type": "string"},
        "note": {"type": "string"},
        "evidence": {"type": "object"},
    },
    "required": [*_AREA_DESCRIPTOR["required"], "grade"],
}


def _caller(user):
    return _da(user).caller


def _submission(user, submission_id) -> TargetingSubmission:
    sub = (
        TargetingSubmission.objects.select_related("org", "solicitation", "supersedes")
        .filter(pk=_coerce_id(submission_id))
        .first()
    )
    if sub is None:
        raise MCPToolError("NOT_FOUND", f"No targeting submission {submission_id}")
    if not targeting.may_read(_caller(user), sub.org):
        raise MCPToolError("NOT_FOUND", f"No targeting submission {submission_id}")
    return sub


@register(
    name="targeting_vocabulary",
    description=(
        "The grades an organisation can give an area (best first, each with `works_here`: whether it counts as "
        "where the organisation works) and the programmes it can grade areas for. Pass `solicitation_id` for the "
        "vocabulary of that call's owner."
    ),
    input_schema={
        "type": "object",
        "properties": {"solicitation_id": {"type": ["string", "integer"]}},
        "additionalProperties": False,
    },
)
def targeting_vocabulary(user, solicitation_id=None) -> dict:
    owner = _call(user, solicitation_id).owner_org if solicitation_id not in (None, "") else None
    return {**targeting.vocabulary(owner), "sources": [{"key": k, "label": v} for k, v in SOURCES]}


def _submission_call(user, solicitation_id, response):
    """The call a submission answers: a labs call, or a directory (EOI) round, which `_call` leaves out.

    A round is linked by its public id like any call; a caller who may read it (its owner, platform
    support or Dimagi staff, who run the rounds) may link it. With a response the call defaults to the
    response's own, and must be it.
    """
    if solicitation_id in (None, ""):
        return None
    from connect_labs.solicitations import geography
    from connect_labs.solicitations.data_access import by_public_id
    from connect_labs.solicitations.local_models import SOURCE_DIRECTORY, Solicitation

    found = by_public_id(Solicitation.objects.select_related("owner_org"), solicitation_id)
    caller = _caller(user)
    if found is None or not (
        (response is not None and response.solicitation_id == found.pk)
        or _da(user).get_solicitation_by_id(_coerce_id(solicitation_id)) is not None
        or (found.source == SOURCE_DIRECTORY and geography.may_ask_many(caller))
    ):
        raise MCPToolError("NOT_FOUND", f"Solicitation {solicitation_id} not found")
    if response is not None and response.solicitation_id != found.pk:
        raise MCPToolError("INVALID_ARGUMENT", f"Response {response.pk} answers another call, not {solicitation_id}")
    return found


@register(
    name="targeting_submit",
    is_write=True,
    description=(
        "Record what an organisation said about where it could run one programme: every area it named, each "
        "with a grade (targeting_vocabulary). Never edits: it supersedes the current submission for that "
        "organisation and programme, which stays in the history. `carry_forward` copies the areas the current "
        "submission graded and this one does not mention. `source` says where it came from; link it to the "
        "call or response it answers. `synthetic` for a simulation: kept on its own chain and never counted as "
        "where the organisation works. Members of the organisation, platform support or Dimagi staff."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "org": {"type": "string", "description": "Organisation slug, Connect slug or id."},
            "programme": {"type": "string", "description": "A programme key (targeting_vocabulary); '' for none."},
            "source": {"type": "string", "enum": [k for k, _ in SOURCES]},
            "areas": {"type": "array", "items": _GRADED_AREA, "minItems": 1},
            "solicitation_id": {"type": ["string", "integer"]},
            "response_id": {"type": ["string", "integer"]},
            "submitted_by_name": {"type": "string", "description": "Who said it, if not the signed-in caller."},
            "submitted_at": {"type": "string", "description": "ISO time it was said (default now; not future)."},
            "note": {"type": "string"},
            "carry_forward": {"type": "boolean", "default": False},
            "synthetic": {"type": "boolean", "default": False},
        },
        "required": ["org", "programme", "source", "areas"],
        "additionalProperties": False,
    },
)
def targeting_submit(
    user,
    org: str,
    programme: str,
    source: str,
    areas: list,
    solicitation_id=None,
    response_id=None,
    submitted_by_name: str = "",
    submitted_at: str | None = None,
    note: str = "",
    carry_forward: bool = False,
    synthetic: bool = False,
) -> dict:
    target = _org(org)
    response = None
    if response_id not in (None, ""):
        response = (
            SolicitationResponse.objects.select_related("solicitation").filter(pk=_coerce_id(response_id)).first()
        )
        if response is None:
            raise MCPToolError("NOT_FOUND", f"No response {response_id}")
    solicitation = _submission_call(user, solicitation_id, response)
    when = None
    if submitted_at:
        try:
            when = datetime.fromisoformat(submitted_at)
        except ValueError as exc:
            raise MCPToolError("INVALID_ARGUMENT", "submitted_at must be an ISO date-time") from exc
        if when.tzinfo is None:
            raise MCPToolError("INVALID_ARGUMENT", "submitted_at needs a time zone, e.g. 2026-12-01T09:00:00+03:00")
    try:
        sub = targeting.submit(
            _caller(user),
            target,
            programme=programme,
            source=source,
            areas=areas,
            solicitation=solicitation,
            response=response,
            submitted_by_name=submitted_by_name,
            submitted_at=when,
            note=note,
            carry_forward=carry_forward,
            synthetic=synthetic,
            user=user,
        )
    except (ValidationError, PermissionDenied) as exc:
        raise _mcp_error(exc) from exc
    out = targeting.serialize(sub)
    if sub.supersedes_id:
        out["changes"] = targeting.compare(sub.supersedes, sub)
    return out


@register(
    name="targeting_history",
    description=(
        "Every targeting submission of an organisation (one programme, or all), newest first per programme, "
        "with each one's areas and grades. `include_synthetic` adds simulated ones (marked)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "org": {"type": "string"},
            "programme": {"type": "string"},
            "include_synthetic": {"type": "boolean", "default": False},
            "areas": {"type": "boolean", "default": True, "description": "False for counts only."},
        },
        "required": ["org"],
        "additionalProperties": False,
    },
)
def targeting_history(user, org: str, programme=None, include_synthetic: bool = False, areas: bool = True) -> dict:
    target = _org(org)
    try:
        targeting.require_read(_caller(user), target)
    except PermissionDenied as exc:
        raise _mcp_error(exc) from exc
    subs = targeting.history(target, programme, synthetic=None if include_synthetic else False)
    return {"org": target.slug, "submissions": [targeting.serialize(s, areas=areas) for s in subs]}


@register(
    name="targeting_current",
    description=(
        "The current targeting view, one per organisation and programme (its newest submission): for one "
        "organisation (`org`), or for every organisation that responded to a call (`solicitation_id`). "
        "`geometry` adds each area's outline (for a map or a microplan). `synthetic` reads the simulated chain. "
        "`map_url` is the signed-in page that maps these areas coloured by grade."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "org": {"type": "string"},
            "solicitation_id": {"type": ["string", "integer"]},
            "programme": {"type": "string"},
            "synthetic": {"type": "boolean", "default": False},
            "geometry": {"type": "boolean", "default": False},
        },
        "additionalProperties": False,
    },
)
def targeting_current(
    user, org=None, solicitation_id=None, programme=None, synthetic: bool = False, geometry: bool = False
) -> dict:
    if (org in (None, "")) == (solicitation_id in (None, "")):
        raise MCPToolError("INVALID_ARGUMENT", "Name exactly one of `org` or `solicitation_id`.")
    caller = _caller(user)
    if org not in (None, ""):
        target = _org(org)
        try:
            targeting.require_read(caller, target)
        except PermissionDenied as exc:
            raise _mcp_error(exc) from exc
        subs = targeting.current_views(orgs=[target], programme=programme, synthetic=synthetic)
        url = targeting.map_url([target], programme, synthetic=synthetic)
    else:
        call = _call(user, solicitation_id)
        subs = [
            s
            for s in targeting.current_views(solicitation=call, programme=programme, synthetic=synthetic)
            if targeting.may_read(caller, s.org)
        ]
        url = targeting.map_url([], programme, synthetic=synthetic, solicitation=call)
    return {
        "current": [targeting.serialize(s, geometry=geometry) for s in subs],
        "map_url": url,
    }


@register(
    name="targeting_compare",
    description=(
        "What changed, area by area, between two submissions of one organisation and programme: areas added, "
        "removed, and regraded (better or worse). By default compares a submission with the one it superseded."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "submission_id": {"type": "integer"},
            "against_id": {"type": "integer", "description": "The older submission (default: the one superseded)."},
        },
        "required": ["submission_id"],
        "additionalProperties": False,
    },
)
def targeting_compare(user, submission_id: int, against_id=None) -> dict:
    newer = _submission(user, submission_id)
    older = _submission(user, against_id) if against_id not in (None, "") else newer.supersedes
    try:
        return targeting.compare(older, newer)
    except ValidationError as exc:
        raise _mcp_error(exc) from exc


@register(
    name="targeting_call_answers",
    description=(
        "What every organisation answered one call about where it could work, as one table: each place, its rank on "
        "the call's need map, and each organisation's grade there, with how many could work there (every grade but "
        "no_access and unsafe). Reads the "
        "newest answer each organisation gave THIS call (targeting_submit with solicitation_id, or a "
        "geography_link_issue link with answers_solicitation_id). `page_url` is the same table with a map; "
        "`form_url` is the page an organisation fills in, to look at."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "solicitation_id": {"type": ["string", "integer"]},
            "synthetic": {"type": "boolean", "default": False},
        },
        "required": ["solicitation_id"],
        "additionalProperties": False,
    },
)
def targeting_call_answers(user, solicitation_id, synthetic: bool = False) -> dict:
    from connect_labs.map_views.service import need_layer

    call = _call(user, solicitation_id)
    caller = _caller(user)
    subs = [s for s in targeting.for_call(call, synthetic=synthetic) if targeting.may_read(caller, s.org)]
    table = targeting.answers_table(subs, need_layer(call.need_map))
    base = targeting.call_answers_url(call)
    return {
        "organisations": [o.name for o in table["orgs"]],
        "places": [
            {
                "name": r["name"],
                "parent_name": r["parent_name"],
                "need_rank": r["need"]["rank"] if r["need"] else None,
                "need": r["need"]["value"] if r["need"] else None,
                "grades": [c["grade"].get("key") if c else None for c in r["cells"]],
                "could_work": r["could_work"],
            }
            for r in table["rows"] + table["nobody"]
        ],
        "need_map": call.need_map,
        "page_url": base,
        "form_url": f"{base}form/",
    }


@register(
    name="targeting_call_need_map_set",
    is_write=True,
    description=(
        "Set the map of need a call shows to the organisations saying where they could work, and beside their "
        "answers: `need_map` is '<map view slug>:<layer id>' (map_view_set), a real or simulated choropleth of admin "
        "areas that is not internal and not on a private map. '' removes it. The call's managers only."
    ),
    input_schema={
        "type": "object",
        "properties": {"solicitation_id": {"type": ["string", "integer"]}, "need_map": {"type": "string"}},
        "required": ["solicitation_id", "need_map"],
        "additionalProperties": False,
    },
)
def targeting_call_need_map_set(user, solicitation_id, need_map: str) -> dict:
    call = _call(user, solicitation_id)
    try:
        targeting.set_need_map(_caller(user), call, need_map)
    except (ValidationError, PermissionDenied) as exc:
        raise _mcp_error(exc) from exc
    return {"solicitation_id": call.public_id, "need_map": call.need_map}
