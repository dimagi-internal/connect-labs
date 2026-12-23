"""Step 2 of a transplant job: one labs-only clone per ``transplant.clones`` entry.

Step 1 is the ordinary profile (``clone_from_prod.profile_cohort``): every source
opportunity measured into a bundle. Here each clone takes its source's bundle,
``transplant.apply_transplant`` rebuilds the manifest for the target app, places and
size, the generator makes the fixtures, and the clone is registered with its
provenance written beside the fixtures and into its description. Like the rest of
step 2 it makes no production call.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from django.db.models import Q

from ..progress import NULL_PROGRESS, safe_call
from . import campaign_steps_apply
from .bundle import make_bundle_store
from .campaign_steps import apply_steps, parse_steps
from .cohort import CohortSpec
from .form_logic import apply_form_logic
from .generator.fixtures.engine import generate as _generate
from .generator.fixtures.manifest import Manifest
from .generator.fixtures.user_data import build_user_data
from .generator.fixtures.works import build_works_and_modules
from .generator.io.uploader import upload_fixtures
from .invalidation import invalidate_synthetic_caches
from .models import SyntheticOpportunity
from .plan_walk import walk_the_plan
from .provenance import mark_generated
from .provisioning import allocate_shared_program_id, register_labs_only_opp
from .transplant import (
    apply_transplant,
    coverage_check,
    day_load,
    enforce_daily_cap,
    fidelity_summary,
    parse_spec,
    provenance_sentence,
)

logger = logging.getLogger(__name__)

PROVENANCE_FILE = "transplant_provenance.json"


@dataclass
class TransplantResult:
    name: str
    source_opportunity_id: int
    opportunity_id: int
    gdrive_folder_id: str
    visit_count: int
    report: dict = field(default_factory=dict)
    skipped: bool = False


def _existing(program_id: int, label: str) -> int | None:
    # An opp with no program_id IS its own program (models.SyntheticOpportunity.program_id), so
    # the one a programme was first created with carries no program_id to match on. Missing it
    # gave the Somalia programme a second IDIL opportunity on a rebuild, and left the first empty.
    row = (
        SyntheticOpportunity.objects.filter(
            Q(program_id=program_id) | Q(program_id__isnull=True, opportunity_id=program_id), label=label
        )
        .order_by("id")
        .first()
    )
    return row.opportunity_id if row else None


def _opportunity_detail(source_detail: dict, *, opportunity_id: int, name: str, description: str) -> dict:
    """The clone's opportunity: the source's payment set-up (units, budget), its own name and words."""
    detail = {
        k: v
        for k, v in (source_detail or {}).items()
        if k
        in (
            "currency",
            "max_visits_per_user",
            "daily_max_visits_per_user",
            "budget_per_visit",
            "payment_units",
            "deliver_units",
        )
    }
    detail.update({"id": opportunity_id, "name": name, "description": description, "organization": "", "program": ""})
    return detail


def build_one(
    *,
    bundle,
    spec,
    clone,
    clone_index: int,
    resolved: dict,
    measured_at: str,
    opportunity_id: int,
) -> tuple[dict, dict, Manifest]:
    """Fixtures and report for one clone. Touches no database and no network."""
    manifest = Manifest.from_yaml(bundle.manifest_yaml)
    target_app = resolved["app_structure"]
    areas = resolved["clones"][clone_index]["areas"]
    manifest, schema, report = apply_transplant(
        manifest,
        spec=spec,
        clone=clone,
        clone_index=clone_index,
        source_app_structure=bundle.app_structure,
        target_app_structure=target_app,
        areas=areas,
    )
    manifest = manifest.model_copy(update={"opportunity_id": opportunity_id})
    source = {"id": bundle.source_opp_id, "name": (bundle.opportunity or {}).get("name", "")}
    report["source_opportunity"] = source
    report["measured_at"] = measured_at
    report["target_app"] = resolved["app_meta"]
    sentence = provenance_sentence(
        source=source, measured_at=measured_at, app_meta=resolved["app_meta"], report=report
    )
    fixtures = _generate(
        manifest=manifest,
        opportunity_detail=_opportunity_detail(
            bundle.opportunity, opportunity_id=opportunity_id, name=clone.label, description=sentence
        ),
        form_schema=schema,
        app_structure=target_app,
    )
    visits = fixtures["user_visits"]
    report["form_logic"] = apply_form_logic(visits, manifest, target_app, seed=manifest.random_seed)
    cap = clone.size.max_visits_per_worker_day if clone.size else None
    if cap:
        tl = manifest.timeline
        report["day_cap"] = {
            "max_visits_per_worker_day": cap,
            **enforce_daily_cap(visits, cap=cap, start=tl.start_date, end=tl.end_date),
        }
        works, modules = build_works_and_modules(visits, fixtures["opportunity"].get("payment_units") or [])
        fixtures["completed_works"], fixtures["completed_module"] = works, modules
        fixtures["user_data"] = build_user_data(manifest.flw_personas, visits)
    # After the day cap, which moves visits between days: a worker walks their areas in day order.
    walked = walk_the_plan(visits, manifest, areas, seed=manifest.random_seed)
    if walked:
        report["plan_walk"] = walked
    report["generated"] = {
        "visits": len(visits),
        "workers": len(manifest.flw_personas),
        "beneficiaries_declared": clone.size.beneficiaries if clone.size else None,
        "visits_per_worker_day": day_load(visits),
        "first_day": min((v["visit_date"] for v in visits), default=None),
        "last_day": max((v["visit_date"] for v in visits), default=None),
    }
    report["coverage"] = coverage_check(visits, manifest, areas)
    report["fidelity"] = fidelity_summary(manifest, visits, report)
    report["description"] = sentence
    fixtures.pop("image_stats", None)
    return fixtures, report, manifest


def _with_steps(fixtures, report, *, spec, clone, program_id, opp_id, areas, seed) -> dict | None:
    """The clone's declared campaign steps, applied to its new visits. None when it declares none."""
    steps = parse_steps(clone.steps)
    if not steps.any:
        return None
    supplies = campaign_steps_apply.supplies_for(program_id, opp_id) if steps.stock_outs else None
    skipped = steps.stock_outs is not None and not supplies
    if skipped:  # a first build has no supply chain yet: say so rather than fail the clone
        steps = steps.model_copy(update={"stock_outs": None})
    result = apply_steps(
        fixtures,
        steps,
        seed=seed,
        areas=areas,
        supplies=supplies,
        names=campaign_steps_apply.names_config(spec, clone),
    )
    if skipped:
        result.report["stock_outs"] = {"skipped": "no stock has been handed to this opportunity's workers yet"}
    report["steps"] = result.report
    report["generated"]["visits"] = len(fixtures["user_visits"])
    report["generated"]["last_day"] = max(v["visit_date"] for v in fixtures["user_visits"])
    return result.state


def generate_transplant_cohort(
    spec: CohortSpec,
    *,
    drive,
    resolved: dict,
    regenerate: bool = False,
    authorize=None,
    created_by=None,
    progress=NULL_PROGRESS,
    failures: list | None = None,
) -> tuple[CohortSpec, list[TransplantResult]]:
    """Step 2 for a cohort spec with a ``transplant`` block: one clone per declared clone."""
    from .clone_from_prod import _note_failure
    from .generator.fixtures.manifest import ManifestValidationError
    from .transplant import TransplantError

    tspec = parse_spec(spec.transplant, opportunity_ids=spec.opportunity_ids)
    if spec.program_id is None:
        spec.program_id = allocate_shared_program_id()
    store = make_bundle_store(spec.bundle_root, drive=drive)
    handles = dict(store.list_bundles())
    bundles: dict[int, Any] = {}
    measured_at = dt.datetime.now(dt.UTC).isoformat()
    results: list[TransplantResult] = []
    total = len(tspec.clones)
    next_new: int | None = None
    for i, clone in enumerate(tspec.clones):
        source = clone.source_opportunity_id or spec.opportunity_ids[0]
        safe_call(progress, i, total, f"transplanting {clone.label} ({i + 1}/{total})")
        try:
            if source not in handles:
                raise ValueError(f"no profile of opportunity {source} was made in step 1")
            if source not in bundles:
                bundles[source] = store.read(handles[source])
            opp_id = _existing(spec.program_id, clone.label) if regenerate else None
            pre_existing = opp_id is not None
            if opp_id is None:
                if next_new is None:
                    next_new = max(SyntheticOpportunity.next_labs_only_opp_id(), spec.program_id + 1)
                opp_id = next_new
            if authorize is not None and pre_existing:
                authorize(opp_id)
            fixtures, report, _manifest = build_one(
                bundle=bundles[source],
                spec=tspec,
                clone=clone,
                clone_index=i,
                resolved=resolved,
                measured_at=measured_at,
                opportunity_id=opp_id,
            )
            if not pre_existing:
                next_new = opp_id + 1
            state = _with_steps(
                fixtures,
                report,
                spec=tspec,
                clone=clone,
                program_id=spec.program_id,
                opp_id=opp_id,
                areas=resolved["clones"][i]["areas"],
                seed=_manifest.random_seed,
            )
            upload = upload_fixtures(drive=drive, opportunity_id=opp_id, fixtures=fixtures)
            if state:
                campaign_steps_apply.write_extras(drive, upload.folder_id, fixtures, state)
            report["opportunity_id"] = opp_id
            drive.upload_file(upload.folder_id, PROVENANCE_FILE, json.dumps(report, indent=2, default=str).encode())
            row = register_labs_only_opp(
                opportunity_id=opp_id,
                label=clone.label,
                gdrive_folder_id=upload.folder_id,
                org_name=spec.org_name,
                program_name=spec.program_name,
                program_id=spec.program_id,
                allowed_domains=None,
                cloned_from=source,
                created_by=None if pre_existing else created_by,
            )
            SyntheticOpportunity.objects.filter(opportunity_id=row.opportunity_id).update(
                visit_count=len(fixtures["user_visits"])
            )
            mark_generated(row.opportunity_id, upload.folder_id)
            invalidate_synthetic_caches(row.opportunity_id)
            results.append(
                TransplantResult(
                    name=clone.label,
                    source_opportunity_id=source,
                    opportunity_id=opp_id,
                    gdrive_folder_id=upload.folder_id,
                    visit_count=len(fixtures["user_visits"]),
                    report=report,
                )
            )
        except (TransplantError, ManifestValidationError, ValueError, PermissionError) as exc:
            logger.warning("transplant %s failed: %s", clone.label, exc)
            _note_failure(failures, source, "generate", exc)
        except Exception as exc:  # noqa: BLE001 -- one clone failing never stops the others
            logger.exception("transplant %s failed", clone.label)
            _note_failure(failures, source, "generate", exc)
    safe_call(progress, total, total, f"transplanted {len(results)} of {total}")
    return spec, results


def report_summary(report: dict) -> dict:
    """The part of a clone's report the programme's settings keep (the whole one is in Drive)."""
    return {
        "opportunity_id": report.get("opportunity_id"),
        "source_opportunity": report.get("source_opportunity"),
        "measured_at": report.get("measured_at"),
        "target_app": {
            k: report.get("target_app", {}).get(k) for k in ("name", "domain", "app_id", "version", "source")
        },
        "places": [
            {"area": g["area"], "source": g["source"], "workers": g["workers"]} for g in report.get("geography", [])
        ],
        "fields": report.get("counts"),
        "generated": report.get("generated"),
        "form_logic": report.get("form_logic"),
        "plan_walk": report.get("plan_walk"),
        "steps": report.get("steps"),
        "coverage_inside_areas": (report.get("coverage") or {}).get("share_inside_worker_area"),
        "fidelity_mean_tvd": (report.get("fidelity") or {}).get("mean_tvd"),
        "description": report.get("description"),
    }
