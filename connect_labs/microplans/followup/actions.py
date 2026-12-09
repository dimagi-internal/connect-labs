"""The follow-up study's fieldwork actions: issue a batch, assign it, draw back checks, assign those.

One code path for every door: the monitor workflow's buttons (``followup/action/`` views, through
the workflow sandbox, which asks the person before a ``run``) and the MCP tools. Each action is two
calls, like a workflow action: ``preview`` says exactly what would happen and changes nothing;
``run`` does it.

What is automatic and what is a hand-off. Labs keeps the study: issuing a batch, the work plan
(which enumerator visits which household on which day, with its distance checks) and the back-check
draw are all done here. Connect has no API to upload work areas or assign them to workers (its
microplanning views are session-authenticated web pages), so for those two steps an action PREPARES
the exact files (``work_areas_csv`` for Connect's upload; ``assignment_csv``, one row per work area
and username) and names the Connect page where a person uploads and assigns them
(``connect_pages``). ACE does the same two steps through Connect's web views itself
(ace ``playbook/integrations/connect-api.md`` § Work areas).
"""

from __future__ import annotations

from datetime import datetime

from connect_labs.microplans.followup import recurring as rec
from connect_labs.microplans.followup import service

ACTIONS = ("issue_batch", "assign", "draw_backchecks", "assign_backchecks", "close_fieldwork")

LABELS = {
    "issue_batch": "Issue the next batch",
    "assign": "Assign work areas to enumerators",
    "draw_backchecks": "Draw back checks",
    "assign_backchecks": "Assign back checks",
    "close_fieldwork": "Close fieldwork",
}


class ActionError(ValueError):
    pass


def connect_pages(block: dict, which: str) -> list[dict]:
    """The Connect pages a person uses for this step, as Labs links that redirect to Connect
    through the viewer's own organization (``workflow/connect_links.py``)."""
    connect = service.connect_config(block)
    opp = connect.get("backcheck_opportunity_id" if which == "backcheck" else "survey_opportunity_id")
    if not opp:
        return []
    base = f"/labs/workflow/connect/opportunity-page/?opportunity_id={int(opp)}&page="
    team = "back-check" if which == "backcheck" else "survey"
    return [
        {"label": f"Upload and assign work areas ({team} opportunity {opp})", "url": base + "work_areas"},
        {"label": f"Each worker's work areas ({team} opportunity {opp})", "url": base + "worker_work_areas"},
        {"label": f"Visits as they arrive ({team} opportunity {opp})", "url": base + "visits"},
    ]


def _names(raw) -> list[str] | None:
    if raw in (None, "", []):
        return None
    if isinstance(raw, str):
        raw = raw.replace("\n", ",").split(",")
    names = [str(n).strip() for n in raw if str(n).strip()]
    return names or None


def _summary_days(plan: dict) -> list[dict]:
    return [{k: d[k] for k in d if k != "path"} for d in plan["days"]]


def preview(plan, action: str, args: dict | None = None, *, visits_loader=None) -> dict:
    """What ``action`` would do now. Changes nothing."""
    args = args or {}
    if action not in ACTIONS:
        raise ActionError(f"Unknown action {action!r}; one of {', '.join(ACTIONS)}.")
    block = service.recurring_block(plan)
    out = {"action": action, "label": LABELS[action], "handoff": None}
    try:
        if action == "issue_batch":
            pending = [b for b in service.batches(block) if not b.get("issued_at")]
            if not pending:
                out["summary"] = "Every batch of this round is issued: the next one draws a new round."
                out["batch"] = None
            else:
                b = pending[0]
                rows = service.batch_key_rows(block, b)
                out["batch"] = int(b["number"])
                out["households"] = len(rows)
                out["summary"] = (
                    f"Issue batch {b['number']}: {len(rows)} households become work areas, "
                    "ready to upload to Connect."
                )
                out["handoff"] = "Upload the batch's work areas in Connect (file on the batch's download)."
                out["connect_pages"] = connect_pages(block, "survey")
        elif action == "assign":
            made = service.plan_assignment(plan, batch=args.get("batch"), enumerators=_names(args.get("enumerators")))
            p = made["plan"]
            out.update(
                {
                    "batch": made["batch"],
                    "enumerators": made["enumerators"],
                    "team": p["enumerators"],
                    "days": _summary_days(p),
                    "flagged_days": p["flagged_days"],
                    "review_days": p["review_days"],
                    "thresholds": p["thresholds"],
                    "threshold_source": p["threshold_source"],
                    "assignment_csv": service.assignment_csv(made["connect_rows"]),
                    "summary": (
                        f"Batch {made['batch']}: {len(made['connect_rows'])} work areas to "
                        f"{len(made['enumerators'])} enumerators over {max((d['day'] for d in p['days']), default=0)} "
                        f"field days; {p['flagged_days']} day(s) flagged, {p['review_days']} to review."
                    ),
                    "handoff": "Assign each work area to its username in Connect (assignment_csv).",
                    "connect_pages": connect_pages(block, "survey"),
                }
            )
        elif action == "draw_backchecks":
            share = rec.recurring_config(block["recurring"].get("config"))["backcheck_share"]
            visits = service.study_visits(plan, visits_loader)
            done = sum(
                1
                for v in rec.latest_visits(visits["survey"]).values()
                if (v.get("answers") or {}).get("reached") == "yes"
            )
            out.update(
                {
                    "share": share,
                    "completed": done,
                    "already_drawn": len(service.backcheck_rows(block)),
                    "summary": (
                        f"Draw back checks: a random {round(share * 100)}% of each batch's {done} completed "
                        "interviews, topping up what was drawn before."
                    ),
                    "handoff": "Upload the draw's work areas to the back-check opportunity in Connect.",
                    "connect_pages": connect_pages(block, "backcheck"),
                }
            )
        elif action == "assign_backchecks":
            made = service.plan_backcheck_assignment(
                plan, draw=args.get("draw"), backcheckers=_names(args.get("backcheckers"))
            )
            p = made["plan"]
            out.update(
                {
                    "draw": made["draw"],
                    "backcheckers": made["backcheckers"],
                    "team": p["enumerators"],
                    "days": _summary_days(p),
                    "conflicts": p["conflicts"],
                    "assignment_csv": service.assignment_csv(made["connect_rows"]),
                    "summary": (
                        f"Draw {made['draw']}: {len(made['connect_rows'])} back checks to "
                        f"{len(made['backcheckers'])} back-checkers"
                        + (f"; {len(p['conflicts'])} would go to the original enumerator" if p["conflicts"] else "")
                        + "."
                    ),
                    "handoff": "Assign each back check to its username in Connect (assignment_csv).",
                    "connect_pages": connect_pages(block, "backcheck"),
                }
            )
        elif action == "close_fieldwork":
            if (block.get("recurring") or {}).get("closed_at"):
                raise ActionError("Fieldwork is already closed.")
            pending = [b for b in service.batches(block) if not b.get("issued_at")]
            out["summary"] = "Close fieldwork: the dataset becomes final and no more batches are issued" + (
                f" ({len(pending)} batch(es) never issued)." if pending else "."
            )
            out["urls_after"] = "The final dataset and codebook download from the monitor."
    except service.FollowupFieldworkError as e:
        raise ActionError(str(e)) from e
    return out


def run(da, plan, action: str, args: dict | None = None, *, at: datetime | None = None, visits_loader=None) -> dict:
    """Do ``action``. ``at`` dates it (a labs-only simulation; the MCP tool checks that)."""
    args = args or {}
    shown = preview(plan, action, args, visits_loader=visits_loader)
    try:
        if action == "issue_batch":
            issued = service.issue_next_batch(da, plan, at=at)
            shown["done"] = bool(issued)
            shown["batch"] = int(issued["number"]) if issued else None
        elif action == "assign":
            made = service.plan_assignment(plan, batch=args.get("batch"), enumerators=_names(args.get("enumerators")))
            service.save_assignment(da, plan, made, at=at)
            shown["done"] = True
        elif action == "draw_backchecks":
            drawn = service.draw_backchecks(da, plan, visits_loader=visits_loader, at=at)
            shown["done"] = bool(drawn["rows"])
            shown["draw"] = drawn["draw"]
            shown["drawn"] = len(drawn["rows"])
        elif action == "assign_backchecks":
            made = service.plan_backcheck_assignment(
                plan, draw=args.get("draw"), backcheckers=_names(args.get("backcheckers"))
            )
            service.save_backcheck_assignment(da, plan, made, at=at)
            shown["done"] = True
        elif action == "close_fieldwork":
            shown.update(service.close_fieldwork(da, plan, at=at))
            shown["done"] = True
    except service.FollowupFieldworkError as e:
        raise ActionError(str(e)) from e
    return shown
