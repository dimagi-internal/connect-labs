"""What the follow-up monitor shows, as plain JSON.

One builder for three readers, so they cannot drift apart:

* the monitor page (``ProgramFollowupMonitorView``) renders it as HTML;
* ``followup/monitor/data/`` returns it as JSON (a workflow page reads it live);
* the ``followup_monitor`` workflow template's ``build_snapshot`` hook freezes it into a saved run,
  which is how an earlier moment is kept: a completed run is immutable and reopens with ``?run_id=``.
"""

from __future__ import annotations

GROUP_LABELS = {
    "treated": ("Treated", "Children the programme referred for treatment"),
    "screened_not_treated": ("Screened, not treated", "Screened children with no treatment indicated"),
    "intervention_area": ("Intervention ward", "Rooftop sample where the programme worked"),
    "comparison_area": ("Comparison ward", "Rooftop sample in a bordering ward"),
}


def _reach(by_group: dict) -> list[dict]:
    """Programme reach, like with like: the two rooftop samples, same method in both wards."""
    inter, comp = by_group.get("intervention_area"), by_group.get("comparison_area")
    out = []
    if not (inter and comp):
        return out
    for a, b in zip(inter["headline"], comp["headline"]):
        if a["question"] == "reached":
            continue
        diff = None if a["share"] is None or b["share"] is None else a["share"] - b["share"]
        out.append(
            {
                "label": a["label"],
                "intervention": a["share"],
                "comparison": b["share"],
                "diff": diff,
                "few": a["few"] or b["few"],
            }
        )
    return out


def _labelled(fieldwork: dict | None) -> dict | None:
    if not fieldwork:
        return fieldwork
    for g in fieldwork.get("groups") or []:
        g["label"] = GROUP_LABELS.get(g["group"], (g["group"], ""))[0]
    return fieldwork


def _connect_pages(followup: dict) -> dict:
    from connect_labs.microplans.followup import actions

    return {
        "survey": actions.connect_pages(followup, "survey"),
        "backcheck": actions.connect_pages(followup, "backcheck"),
    }


def monitor_context(program_id: int, plan, result: dict) -> dict:
    """The monitor's content for ``plan`` from ``service.owner_monitor``'s ``result``. JSON-safe."""
    from django.urls import reverse

    program_id, plan_id = int(program_id), int(plan.id)
    groups = []
    for group in result["groups"]:
        label, blurb = GROUP_LABELS.get(group["group"], (group["group"], ""))
        groups.append({**group, "label": label, "blurb": blurb})
    followup = (plan.data or {}).get("followup") or {}
    wards = (followup.get("summary") or {}).get("wards") or []

    def download(which):
        return reverse("microplans:program_followup_download", args=[program_id, plan_id, which])

    return {
        "program_id": program_id,
        "plan": {"id": plan_id, "name": getattr(plan, "name", "") or f"Plan {plan_id}"},
        "monitor": result,
        "groups": groups,
        "reach": _reach({g["group"]: g for g in result["groups"]}),
        "wards": wards,
        "recurring": bool(result.get("recurring")),
        "months": result.get("months") or [],
        "backchecks": result.get("backchecks") or {},
        "rolling_batches": (result.get("rolling") or {}).get("batches") or [],
        "monitor_source": result.get("source") or "labs",
        "monitor_errors": result.get("errors") or [],
        "connect": result.get("connect") or {},
        "cadence": result.get("cadence") or "month",
        "analysis": result.get("analysis"),
        "fieldwork": _labelled(result.get("fieldwork")),
        "map_wards": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": a.get("geometry"),
                    "properties": {"ward": a.get("name") or "", "arm": a.get("arm") or ""},
                }
                for a in (plan.data or {}).get("input_areas") or []
                if a.get("geometry")
            ],
        },
        "connect_pages": _connect_pages(followup),
        "urls": {
            "monitor": reverse("microplans:program_followup_monitor", args=[program_id, plan_id]),
            "review": reverse("microplans:program_review", args=[program_id, plan_id]),
            "key": download("key"),
            "firm": download("firm"),
            "backcheck_key": download("backcheck_key"),
            "final_dataset": reverse(
                "microplans:program_followup_final_download", args=[program_id, plan_id, "dataset"]
            ),
            "final_codebook": reverse(
                "microplans:program_followup_final_download", args=[program_id, plan_id, "codebook"]
            ),
            "call": (
                reverse("solicitations:public_detail", kwargs={"pk": result["firm"]["solicitation_id"]})
                if result.get("firm")
                else ""
            ),
        },
    }


def visits_loader_for(*, request=None, access_token=None, user=None, refresh=False):
    """Read a Connect opportunity's visits as the viewer: from the web session, or a token."""

    def load(opportunity_id):
        from connect_labs.microplans.tasks import load_opportunity_visits

        token = access_token
        viewer = user
        if request is not None:
            token = token or (request.session.get("labs_oauth") or {}).get("access_token")
            viewer = viewer or request.user
        if not token:
            raise ValueError("sign in to Connect again")
        return load_opportunity_visits(int(opportunity_id), token, viewer, force_refresh=refresh)

    return load


def connect_access_for(request, program_id: int):
    """How a fieldwork action acts in Connect as the viewer: their web session's Connect token."""
    from connect_labs.labs.synthetic.local_records_backend import is_labs_only_program_id
    from connect_labs.microplans.followup.actions import ConnectAccess

    def token():
        value = (request.session.get("labs_oauth") or {}).get("access_token")
        if not value:
            raise ValueError("sign in to Connect again")
        return value

    return ConnectAccess(token=token, labs_only=is_labs_only_program_id(int(program_id)))
