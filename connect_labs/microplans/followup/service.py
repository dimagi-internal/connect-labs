"""Labs-side glue for a follow-up study's fieldwork: the awarded firm, its visits, the monitor.

``survey.py`` is pure; this module reads and writes the database. Callers check plan access
first (``ProgramPlanDataAccess`` does it): every function here takes an already-loaded plan.
"""

from __future__ import annotations

from datetime import datetime

from django.db import transaction
from django.utils.dateparse import parse_datetime

from connect_labs.microplans.followup import survey


class FollowupFieldworkError(ValueError):
    """Fieldwork that cannot go ahead, with a reason the owner can act on."""


def generated_block(plan) -> dict:
    """The plan's generated follow-up block (firm list + key), or ``FollowupFieldworkError``."""
    block = ((plan.data or {}).get("followup") or {}) if plan is not None else {}
    if plan is None or (plan.data or {}).get("mode") != "followup" or "key" not in block:
        raise FollowupFieldworkError("This plan is not a generated follow-up study.")
    return block


def awarded_firm(plan_id: int):
    """``(solicitation, response)`` for the awarded response on a call made from this plan, else None.

    The call is the one whose ``source_plan_ids`` names the plan; the newest awarded response wins."""
    from connect_labs.solicitations.local_models import Solicitation, SolicitationResponse

    calls = Solicitation.objects.filter(source_plan_ids__contains=[int(plan_id)]).order_by("-pk")
    for call in calls:
        awarded = [r for r in SolicitationResponse.objects.filter(solicitation=call).order_by("-pk") if r.is_awarded]
        if awarded:
            return call, awarded[0]
    return None


def firm_slug(response) -> str:
    org = getattr(response, "llo_entity", None)
    return getattr(org, "slug", "") or (response.llo_entity_name or response.org_name or "")


def plan_visits(plan_id: int) -> list[dict]:
    from connect_labs.microplans.models import FollowupVisit

    return [v.as_dict() for v in FollowupVisit.objects.filter(plan_id=int(plan_id)).order_by("visited_at", "pk")]


def record_visits(*, program_id: int, plan, firm: str, visits: list[dict], synthetic: bool) -> dict:
    """Record the firm's visits (one per household id; a repeat replaces the earlier one).

    Each visit is checked against the firm's own list, never the key. Returns
    ``{recorded, refused: [{household_id, reason}]}``."""
    from connect_labs.microplans.models import FollowupVisit

    block = generated_block(plan)
    firm_ids = [row["id"] for row in block["firm"]]
    recorded, refused = 0, []
    with transaction.atomic():
        for visit in visits:
            hid = str(visit.get("household_id") or "")
            try:
                answers = survey.validate_visit(firm_ids, hid, visit.get("answers") or {})
            except survey.VisitError as e:
                refused.append({"household_id": hid, "reason": str(e)})
                continue
            when = visit.get("visited_at")
            if isinstance(when, str):
                when = parse_datetime(when)
            if not isinstance(when, datetime):
                refused.append({"household_id": hid, "reason": "visited_at must be an ISO date-time"})
                continue
            FollowupVisit.objects.update_or_create(
                plan_id=int(plan.id),
                household_id=hid,
                defaults={
                    "program_id": int(program_id),
                    "firm": firm[:200],
                    "lat": visit.get("lat"),
                    "lon": visit.get("lon"),
                    "visited_at": when,
                    "answers": answers,
                    "synthetic": bool(synthetic),
                },
            )
            recorded += 1
    return {"recorded": recorded, "refused": refused}


def firm_view(plan) -> dict:
    """What the firm sees of its own work: its list and which ids are done. No key."""
    block = generated_block(plan)
    return survey.firm_progress(block["firm"], plan_visits(plan.id))


def owner_monitor(plan) -> dict:
    """The owner's monitor: the firm's visits joined to the key, per group."""
    block = generated_block(plan)
    result = survey.monitor(block["key"], plan_visits(plan.id))
    award = awarded_firm(plan.id)
    if award:
        call, response = award
        result["firm"] = {
            "name": getattr(response.llo_entity, "name", "")
            or response.llo_entity_name
            or response.org_name
            or firm_slug(response),
            "solicitation_id": call.public_id,
            "response_id": response.pk,
            "demonstration_award": bool(getattr(response, "demonstration_award", False)),
        }
    else:
        result["firm"] = None
    return result
