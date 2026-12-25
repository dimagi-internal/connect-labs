"""Apply a campaign's steps (``campaign_steps``) to an opportunity that is already generated, in place.

Everything the pure module needs from outside is gathered here: the stored fixtures, the microplan's
work areas, what the supply chain says each worker was handed, and the programme's saved definition,
which keeps the steps so that a regeneration applies them again.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Any

from .campaign_steps import CampaignSteps, ItemSupply, apply_steps
from .generator.fixtures.person_names import PersonNamesConfig
from .invalidation import invalidate_synthetic_caches
from .models import SyntheticOpportunity
from .transplant import parse_spec

logger = logging.getLogger(__name__)

STATE_FILE = "campaign_steps.json"
#: Endpoint -> file, for everything a step may change.
FILES = {
    "opportunity": "opportunity.json",
    "user_visits": "user_visits.json",
    "user_data": "user_data.json",
    "completed_works": "completed_works.json",
    "completed_module": "completed_module.json",
    "assessment": "assessment.json",
    "payment": "payment.json",
}
#: Kinds that hand stock to a worker.
HANDED = ("issue", "transfer", "distribution", "receipt")


def names_config(spec, clone) -> PersonNamesConfig | None:
    """Where a clone's invented child names go, as its first build wrote them."""
    if not (spec.person_names and clone.person_names_locale):
        return None
    return PersonNamesConfig(
        locale=clone.person_names_locale,
        child_paths=spec.person_names.child,
        mother_paths=spec.person_names.mother,
        sex_paths=spec.person_names.sex,
    )


def supplies_for(program_id: int, opportunity_id: int) -> list[ItemSupply]:
    """Each item with a dispensing rule: what every worker was handed, and what one visit uses."""
    from connect_labs.supply_chain.models import DispensingRule, Movement
    from connect_labs.supply_chain.stock.services import dispensing, ledger
    from connect_labs.supply_chain.values import Unconfirmed

    out = []
    rules = DispensingRule.objects.filter(
        program_id=program_id, opportunity_id=opportunity_id, status="active"
    ).select_related("item__commodity")
    for rule in rules.order_by("pk"):
        unit = dispensing.base_unit(rule.item)
        handed: dict[str, list] = {}
        rows = (
            Movement.objects.filter(
                program_id=program_id,
                item=rule.item,
                kind__in=HANDED,
                to_supply_point__kind="user_held",
                to_supply_point__opportunity_id=opportunity_id,
            )
            .standing()
            .select_related("to_supply_point")
            .order_by("occurred_on", "pk")
        )
        for m in rows:
            amount = ledger.convert(m.quantity, m.quantity_unit, unit, rule.item)
            if not isinstance(amount, Unconfirmed) and m.to_supply_point.connect_username:
                handed.setdefault(m.to_supply_point.connect_username, []).append((m.occurred_on, amount.amount))
        if handed:
            out.append(ItemSupply(rule.item_id, rule.item.name, handed, _used_by(rule, dispensing)))
    return out


def _used_by(rule, dispensing):
    forms = tuple(rule.forms or ())

    def used(form_json: dict) -> Decimal:
        return dispensing.evaluate(rule.lines, form_json, rule.item, rule_forms=forms).quantity

    return used


def write_extras(drive, folder_id: str, fixtures: dict, state: dict) -> None:
    """The files the generator's own upload does not write."""
    for endpoint in ("assessment", "payment"):
        drive.upload_file(folder_id, FILES[endpoint], json.dumps(fixtures.get(endpoint) or []).encode())
    drive.upload_file(folder_id, STATE_FILE, json.dumps(state).encode())


def apply_to_opportunity(
    user, row: SyntheticOpportunity, steps: CampaignSteps, *, drive, dry_run: bool, caller, via: str
) -> dict[str, Any]:
    """Apply ``steps`` to one generated opportunity; a dry run says what would change and writes nothing."""
    from . import definitions

    # A copy made without its own folder serves the very same files (synthetic_clone_to_labs_only).
    same = SyntheticOpportunity.objects.filter(gdrive_folder_id=row.gdrive_folder_id).exclude(pk=row.pk)
    if not dry_run and (others := sorted(same.values_list("opportunity_id", flat=True))):
        raise ValueError(
            f"opportunity {row.opportunity_id} shares its data with {', '.join(map(str, others))}, which would change "
            "too. Make a copy with its own data: synthetic_clone_to_labs_only(..., own_data=true)"
        )
    program_id = int(row.program_id or row.opportunity_id)
    stored = definitions.stored(program_id)
    clone_at, spec, clone = _clone_of(stored.get("definition") or {}, row.label)
    areas: list[dict] = []
    if steps.second_pass:
        if clone is None:
            raise ValueError(
                "second_pass needs the microplan this opportunity was generated into, which its programme's saved "
                "definition does not name (a transplant clone with a microplan area)"
            )
        from .transplant_resolve import resolve_area

        for area in clone.areas:
            if area.microplan is not None:
                areas.extend(resolve_area(user, area))
    supplies = supplies_for(program_id, row.opportunity_id) if steps.stock_outs else None

    folder = drive.list_folder(row.gdrive_folder_id)
    if FILES["user_visits"] not in folder:
        raise ValueError(f"opportunity {row.opportunity_id}'s fixture folder has no user_visits.json")
    fixtures: dict[str, Any] = {
        endpoint: json.loads(drive.download_file(folder[name])) if name in folder else []
        for endpoint, name in FILES.items()
        if endpoint in ("opportunity", "user_visits", "user_data")
    }
    state = json.loads(drive.download_file(folder[STATE_FILE])) if STATE_FILE in folder else None
    before = {str(v["id"]) for v in fixtures["user_visits"]}
    dated = {str(v["id"]): (v["visit_date"], v["username"]) for v in fixtures["user_visits"]}
    result = apply_steps(
        fixtures,
        steps,
        # One seed per opportunity: applying the same steps again gives the same visits.
        seed=row.opportunity_id,
        areas=areas,
        supplies=supplies,
        names=names_config(spec, clone) if clone is not None else None,
        state=state,
    )
    after = {str(v["id"]) for v in fixtures["user_visits"]}
    outcome = {
        "opportunity_id": row.opportunity_id,
        "dry_run": dry_run,
        "visits_before": len(before),
        "visits_after": len(after),
        "steps": result.report,
    }
    if dry_run:
        return outcome
    # These two first: they are where the caller may be refused, and a refusal must change no visit.
    if clone is not None:
        _remember(program_id, stored, clone_at, row.opportunity_id, steps, result.report, caller, via)
    outcome["stock_taken_back"] = _take_back_stock(program_id, row.opportunity_id, before - after, caller)
    changed = {
        str(v["id"])
        for v in fixtures["user_visits"]
        if dated.get(str(v["id"])) not in (None, (v["visit_date"], v["username"]))
    }
    if booked := _stock_booked(program_id, row.opportunity_id, changed):
        outcome["stock_to_read_again"] = {
            "movements": booked,
            "why": "These visits now have another day or worker, and the stock ledger still has the old one. "
            "Run supply_chain_visit_consumption_reread for this opportunity.",
        }
    for endpoint, name in {**FILES, None: STATE_FILE}.items():
        if endpoint is not None and endpoint not in fixtures:
            continue  # never written and not part of these steps
        content = json.dumps(result.state if endpoint is None else fixtures[endpoint]).encode()
        if name in folder:
            drive.update_file(folder[name], content)
        else:
            drive.upload_file(row.gdrive_folder_id, name, content)
    SyntheticOpportunity.objects.filter(pk=row.pk).update(visit_count=len(after))
    invalidate_synthetic_caches(row.opportunity_id)
    return outcome


def _clone_of(definition: dict, label: str):
    """``(index, spec, clone)`` of the clone an opportunity was built from, by the name it was given."""
    if not definition.get("transplant"):
        return None, None, None
    spec = parse_spec(definition["transplant"])
    for i, clone in enumerate(spec.clones):
        if clone.label == label:
            return i, spec, clone
    return None, spec, None


def _take_back_stock(program_id: int, opportunity_id: int, gone: set[str], caller) -> int:
    """Remove from the ledger what visits that no longer exist had used, and forget the reader ever read them."""
    if not gone:
        return 0
    from connect_labs.supply_chain.data_access import SupplyDataAccess
    from connect_labs.supply_chain.models import Movement
    from connect_labs.supply_chain.operations import call_operation

    access = SupplyDataAccess(access_token="", program_id=program_id, caller=caller)
    standing = Movement.objects.filter(program_id=program_id, opportunity_id=opportunity_id, visit_id__in=gone)
    ids = list(standing.standing_consumption().values_list("pk", flat=True))
    for pk in ids:
        call_operation(
            "movement_remove",
            access,
            {"movement_id": pk, "reason": "The simulated visit that used this was removed by a campaign step."},
        )
    return len(ids)


def _stock_booked(program_id: int, opportunity_id: int, visit_ids: set[str]) -> int:
    """How many stock movements were read from these visits."""
    if not visit_ids:
        return 0
    from connect_labs.supply_chain.models import Movement

    rows = Movement.objects.filter(program_id=program_id, opportunity_id=opportunity_id, visit_id__in=visit_ids)
    return rows.standing_consumption().count()


def _remember(program_id, stored, clone_at, opportunity_id, steps, report, caller, via) -> None:
    """Keep the steps in the programme's definition, and their counts beside its last generation."""
    from . import definitions

    definition = json.loads(json.dumps(stored["definition"]))
    declared = steps.model_dump(mode="json", exclude_none=True)
    clone = definition["transplant"]["clones"][clone_at]
    if declared:
        clone["steps"] = declared
    else:
        clone.pop("steps", None)
    definitions.save_definition(program_id, definition, caller, via=via)
    last = stored.get("last_generation") or {}
    for entry in last.get("transplant") or []:
        if isinstance(entry, dict) and entry.get("opportunity_id") == opportunity_id:
            entry["steps"] = report or None
            definitions.record_generation(program_id, last)
            break
