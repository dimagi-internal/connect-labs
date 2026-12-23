"""Microplans tools: a partner's review of a plan, and "Can this be walked?".

Every tool goes through the caller's own access to the program, as the plan page does.
A raw review link is returned once, by the call that issues it.
"""

from __future__ import annotations

from ..tool_registry import MCPToolError, register
from .microplans import _data_access, _require_program_access

_PLAN = {"program_id": {"type": "integer"}, "plan_id": {"type": "integer"}}


def _open(user, program_id, plan_id):
    _require_program_access(user, program_id)
    da = _data_access(user, program_id)
    plan = da.get_plan(int(plan_id))
    if plan is None:
        da.close()
        raise MCPToolError("NOT_FOUND", f"plan {plan_id} is not in program {program_id}")
    return da, plan


@register(
    name="microplans_review_link_issue",
    is_write=True,
    description=(
        "Issue a private link that lets the partner organisation a coverage plan was drawn for see it on a map, "
        "comment on work areas, and approve it or ask for changes, WITHOUT a labs login. A draft plan moves to "
        "in_review. Their answer moves it to approved, or back to draft (a program held in Connect: a planner "
        "moves it with microplans_transition_plan). The URL is returned once and never again: send it to the "
        "partner. Default 30 days, at most 90; revoke with microplans_review_link_revoke."
    ),
    input_schema={
        "type": "object",
        "properties": {
            **_PLAN,
            "label": {"type": "string", "description": "Who the link is for. Shown on the page and the links list."},
            "days": {"type": "integer", "minimum": 1, "maximum": 90},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
)
def microplans_review_link_issue(user, *, program_id, plan_id, label="", days=None):
    from connect_labs.microplans import partner_review

    da, _plan = _open(user, program_id, plan_id)
    try:
        link, raw, plan = partner_review.issue_link(da, int(plan_id), label=label, days=days, user=user)
        return {
            "url": partner_review.link_url(None, raw),
            "link": partner_review.serialize_link(link),
            "plan_status": plan.status,
        }
    except partner_review.ReviewError as exc:
        raise MCPToolError("INVALID_ARGUMENT", exc.messages[0]) from exc
    finally:
        da.close()


@register(
    name="microplans_review_links",
    description=(
        "A plan's partner review: the links issued for it (never the URLs), every comment with its place, reason, "
        "note, name and time, and each answer (approve, or ask for changes). `open_comments` counts those not yet "
        "sent with an answer; `awaiting_planner` names the status an answer still needs a planner to set."
    ),
    input_schema={
        "type": "object",
        "properties": _PLAN,
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
)
def microplans_review_links(user, *, program_id, plan_id):
    from connect_labs.microplans import partner_review

    da, plan = _open(user, program_id, plan_id)
    da.close()
    return {
        "program_id": int(program_id),
        "plan_id": int(plan_id),
        **partner_review.review_state(program_id, plan),
    }


@register(
    name="microplans_review_link_revoke",
    is_write=True,
    description="Revoke a plan review link by its id (from microplans_review_links). It stops working at once.",
    input_schema={
        "type": "object",
        "properties": {**_PLAN, "link_id": {"type": "integer"}},
        "required": ["program_id", "plan_id", "link_id"],
        "additionalProperties": False,
    },
)
def microplans_review_link_revoke(user, *, program_id, plan_id, link_id):
    from connect_labs.microplans import partner_review

    da, _plan = _open(user, program_id, plan_id)
    da.close()
    link = partner_review.links_for(program_id, plan_id).filter(pk=int(link_id)).first()
    if link is None:
        raise MCPToolError("NOT_FOUND", f"No review link {link_id} on plan {plan_id}")
    return {"link": partner_review.serialize_link(partner_review.revoke_link(link, user=user))}


_SETTINGS = {
    "type": "object",
    "description": (
        "Limits by name: campaign_days, max_visits_per_day, max_walk_km_per_day, max_gap_km, "
        "max_small_settlement_pct, max_left_out_pct. null puts one back to its default."
    ),
    "additionalProperties": {"type": ["number", "null"]},
}


@register(
    name="microplans_feasibility",
    description=(
        "Can this coverage plan be walked? Measured per worker (or per group before workers are assigned): visits a "
        "working day, km walked on a full day, the longest gap between their settlements; and for the plan: very "
        "small settlements, buildings left out, metres walked per visit. Each figure is compared with a limit that "
        "carries its source, URL and evidence class (published, rule, ours). `flags` name what is over a limit; "
        "`areas` the work areas behind it. Density is reported without a limit: no published one was found. "
        "`settings` tries other limits without saving them (microplans_feasibility_set saves)."
    ),
    input_schema={
        "type": "object",
        "properties": {**_PLAN, "settings": _SETTINGS},
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
)
def microplans_feasibility(user, *, program_id, plan_id, settings=None):
    from connect_labs.microplans.core import feasibility

    da, plan = _open(user, program_id, plan_id)
    da.close()
    if plan.mode != "coverage":
        raise MCPToolError("INVALID_ARGUMENT", "walking figures are for coverage plans")
    try:
        tried = feasibility.clean_settings(settings or {})
    except ValueError as exc:
        raise MCPToolError("INVALID_ARGUMENT", str(exc)) from exc
    saved = plan.data.get("feasibility_settings") or {}
    return {
        "program_id": int(program_id),
        "plan_id": int(plan_id),
        **feasibility.measure(plan.work_areas, {**saved, **tried}),
    }


@register(
    name="microplans_feasibility_set",
    is_write=True,
    description=(
        "Save this plan's own limits for microplans_feasibility, most usefully campaign_days (the real number of "
        "working days). Keys not given are kept; null puts one back to its default. Work areas are not touched."
    ),
    input_schema={
        "type": "object",
        "properties": {**_PLAN, "settings": _SETTINGS},
        "required": ["program_id", "plan_id", "settings"],
        "additionalProperties": False,
    },
)
def microplans_feasibility_set(user, *, program_id, plan_id, settings):
    from connect_labs.microplans.core import feasibility

    da, _plan = _open(user, program_id, plan_id)
    try:
        plan = da.set_feasibility_settings(int(plan_id), settings)
    except ValueError as exc:
        raise MCPToolError("INVALID_ARGUMENT", str(exc)) from exc
    finally:
        da.close()
    return {
        "program_id": int(program_id),
        "plan_id": int(plan_id),
        "limits": feasibility.limits_for(plan.data.get("feasibility_settings")),
    }
