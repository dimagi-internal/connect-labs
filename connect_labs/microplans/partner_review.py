"""A partner's review of a plan: issue the private link, show the plan, take the answer.

The life of a review
--------------------
1. A planner issues a link (`issue_link`). A draft plan moves to *In review* with it.
2. The partner opens it with no login, comments on work areas, workers' areas or spots
   the plan misses, and answers (`decide`): approve, or ask for changes. That closes the
   comments made so far and moves the plan: *Approved*, or back to *Draft*.
3. After changes the planner sends the plan to review again; the same link then takes a
   second answer.

Labs-only programmes are read and moved live. A programme held in Connect can be read
only by someone signed in to Connect, which the person holding a link is not: such a link
shows the plan as it was when the link was issued, takes one answer, and a planner moves
the plan with one press (`review_state` says so with ``awaiting_planner``).

What a link shows is `public_plan`, built field by field: outlines, counts and worker
codes of one plan. Audit entries, emails, other plans and the programme stay out of it.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from connect_labs.microplans.core import feasibility
from connect_labs.microplans.core import plan as plan_lib
from connect_labs.microplans.review_models import (
    DECISION_APPROVE,
    DECISION_CHANGES,
    KIND_AREA,
    KIND_PLACE,
    KIND_WORKER,
    REASONS,
    PlanReviewComment,
    PlanReviewDecision,
    PlanReviewLink,
)
from connect_labs.supply_chain.update_links import tokens as _tokens

DEFAULT_DAYS = 30
MAX_DAYS = 90
MAX_LABEL = 255
MAX_NAME = 120
MAX_NOTE = 1000
MAX_OPEN_COMMENTS = 500
# A spot the map misses must still be somewhere near the plan.
MAX_PLACE_KM = 50

# A worker's code is shown as it is only when it is plainly a code (BAI-07, chw-3).
# Anything else may be a username, a phone number or an email address.
_WORKER_CODE = re.compile(r"^[A-Za-z]{1,8}[-_ ]?\d{1,4}$")


class ReviewError(ValidationError):
    """Something the person can put right; the message is written for them."""


class ReviewClosed(ReviewError):
    """The plan is not open for an answer."""


class PlanChanged(ReviewError):
    """The plan was redrawn after the page was opened."""


# -- links ---------------------------------------------------------------------------


def hash_token(raw: str) -> str:
    """A keyed hash in its own key context, so no other link's token can ever match."""
    key = f"microplan-review-link:{settings.SECRET_KEY}".encode()
    return hmac.new(key, raw.encode(), hashlib.sha256).hexdigest()


def find_usable_link(raw) -> PlanReviewLink | None:
    """The link if it can still be used. One answer (None) for unknown, expired and revoked."""
    if not raw or not isinstance(raw, str) or len(raw) > _tokens.MAX_TOKEN_LENGTH:
        return None
    digest = hash_token(raw)
    link = PlanReviewLink.objects.filter(token_hash=digest).first()
    if link is None or not hmac.compare_digest(link.token_hash, digest) or not link.is_usable:
        return None
    return link


def link_url(request_or_none, raw: str) -> str:
    path = reverse("microplans:plan_review_link", kwargs={"token": raw})
    if request_or_none is not None:
        return request_or_none.build_absolute_uri(path)
    return f"{(getattr(settings, 'LABS_PUBLIC_URL', '') or '').rstrip('/')}{path}"


def _is_labs_only(program_id) -> bool:
    from connect_labs.labs.synthetic.local_records_backend import is_labs_only_program_id

    return is_labs_only_program_id(int(program_id))


def _live_access(program_id):
    """The plan store for a labs-only programme, for a person with no login. The link is
    the permission, and it was issued by someone who has access."""
    from connect_labs.microplans.core.data_access import ProgramPlanDataAccess

    return ProgramPlanDataAccess(int(program_id), access_token="labs-local")


def issue_link(da, plan_id: int, *, label: str = "", days: int | None = None, user=None):
    """``(link, raw token, plan)``. The raw token exists only here.

    ``da`` is the caller's own ``ProgramPlanDataAccess``, so who may issue a link is who
    may open the plan to change it."""
    label = (label or "").strip()
    if len(label) > MAX_LABEL:
        raise ReviewError(f"Keep the name under {MAX_LABEL} characters.")
    days = DEFAULT_DAYS if days is None else days
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        raise ReviewError(f"A link lasts between 1 and {MAX_DAYS} days.")
    plan = da.get_plan(int(plan_id))
    if plan is None:
        raise ReviewError("That plan is not in this program.")
    if plan.mode != "coverage" or not plan.work_areas:
        raise ReviewError("Only a coverage plan with work areas can be sent for review.")
    if plan.status not in (plan_lib.PLAN_DRAFT, plan_lib.PLAN_IN_REVIEW):
        label_now = plan_lib.PLAN_STATUS_LABELS.get(plan.status, plan.status).lower()
        raise ReviewError(f"This plan is {label_now}. Move it back to review before sending it to a partner.")
    if plan.status == plan_lib.PLAN_DRAFT:
        actor = user.get_username() if user is not None else "system"
        plan = da.transition_plan(int(plan_id), plan_lib.PLAN_IN_REVIEW, actor)
    raw = _tokens.new_token()
    link = PlanReviewLink.objects.create(
        program_id=int(da.program_id),
        plan_id=int(plan_id),
        label=label,
        token_hash=hash_token(raw),
        token_hint=_tokens.hint(raw),
        snapshot=(
            None
            if _is_labs_only(da.program_id)
            else {"page": public_plan(plan), "workers": worker_labels(plan.work_areas)}
        ),
        expires_at=timezone.now() + timedelta(days=days),
        issued_by=user,
    )
    return link, raw, plan


def revoke_link(link: PlanReviewLink, *, user=None) -> PlanReviewLink:
    if link.revoked_at is None:
        link.revoked_at = timezone.now()
        link.revoked_by = user
        link.save(update_fields=["revoked_at", "revoked_by"])
    return link


def links_for(program_id, plan_id):
    return PlanReviewLink.objects.filter(program_id=int(program_id), plan_id=int(plan_id))


def serialize_link(link: PlanReviewLink) -> dict:
    return {
        "id": link.pk,
        "plan_id": link.plan_id,
        "label": link.label,
        "token_hint": link.token_hint,
        "state": link.state,
        "created_at": link.created_at.isoformat(),
        "expires_at": link.expires_at.isoformat(),
        "revoked_at": link.revoked_at.isoformat() if link.revoked_at else None,
        "last_used_at": link.last_used_at.isoformat() if link.last_used_at else None,
        "shows": "the plan as it was when the link was made" if link.snapshot else "the plan as it is now",
    }


# -- what a link shows ---------------------------------------------------------------


def worker_labels(work_areas) -> dict[str, str]:
    """{stored worker: what the partner's page calls them}."""
    workers = sorted({str(w["opportunity_access"]) for w in work_areas if w.get("opportunity_access")})
    if all(_WORKER_CODE.match(w) for w in workers):
        return {w: w for w in workers}
    return {w: f"Worker {i}" for i, w in enumerate(workers, 1)}


def _count(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def public_plan(plan) -> dict:
    """Everything a partner's page is given about the plan, and nothing else."""
    from connect_labs.microplans.serialization import slim_work_areas

    labels = worker_labels(plan.work_areas)
    measured = feasibility.measure(plan.work_areas, plan.data.get("feasibility_settings"))
    by_worker = {}
    if measured["dimension"] == "worker":
        by_worker = {r["name"]: r for r in measured["workers"]}
    areas = [
        {
            "id": str(w.get("id")),
            "geometry": w.get("geometry"),
            "centroid": [round(float(c), 6) for c in (w.get("centroid") or [])[:2]],
            "buildings": _count(w.get("building_count")),
            "visits": _count(w.get("expected_visit_count")),
            "worker": labels.get(str(w.get("opportunity_access") or ""), ""),
            "left_out": w.get("status") == plan_lib.STATUS_EXCLUDED,
        }
        for w in slim_work_areas(plan.work_areas)
    ]
    fields = ("work_areas", "settlements", "visits", "buildings", "visits_per_day", "walk_km_per_day", "gap_km")
    return {
        "name": plan.name or plan.region or "Plan",
        "revision": int(plan.data.get("revision", 0)),
        "status": plan.status,
        "areas": areas,
        "workers": [
            {"name": labels[name], **{f: by_worker.get(name, {}).get(f) for f in fields}} for name in sorted(labels)
        ],
        "totals": {
            k: measured.get("plan", {}).get(k)
            for k in ("work_areas", "workers", "visits", "buildings", "settlements", "left_out_buildings")
        },
        "campaign_days": measured["limits"]["campaign_days"]["value"],
    }


def serialize_comment(comment, *, labels: dict | None = None, planner: bool = False) -> dict:
    """``labels`` turns a stored worker into what the partner's page calls them."""
    target = comment.target
    if comment.kind == KIND_WORKER and not planner:
        target = (labels or {}).get(target, "A worker no longer in the plan")
    out = {
        "id": comment.pk,
        "kind": comment.kind,
        "target": target,
        "lon": comment.lon,
        "lat": comment.lat,
        "reason": comment.reason,
        "reason_label": comment.get_reason_display(),
        "note": comment.note,
        "name": comment.author_name,
        "at": comment.created_at.isoformat(),
        "answered": comment.decision_id is not None,
    }
    if planner:
        out["link_id"] = comment.link_id
        out["decision_id"] = comment.decision_id
    return out


def serialize_decision(decision) -> dict:
    return {
        "id": decision.pk,
        "decision": decision.decision,
        "label": decision.get_decision_display(),
        "name": decision.author_name,
        "note": decision.note,
        "at": decision.created_at.isoformat(),
        "plan_revision": decision.plan_revision,
        "applied": decision.applied,
    }


def comments_for(program_id, plan_id):
    return PlanReviewComment.objects.filter(
        program_id=int(program_id), plan_id=int(plan_id), withdrawn_at__isnull=True
    )


def decisions_for(program_id, plan_id):
    return PlanReviewDecision.objects.filter(program_id=int(program_id), plan_id=int(plan_id))


class LinkedPlan:
    """The plan behind a link, read live or from the link's snapshot."""

    def __init__(self, link: PlanReviewLink):
        self.link = link
        self.live = link.snapshot is None
        self.plan = None
        if self.live:
            da = _live_access(link.program_id)
            try:
                self.plan = da.get_plan(link.plan_id)
            finally:
                da.close()
        self.found = not self.live or self.plan is not None

    @property
    def open(self) -> bool:
        """Can comments and an answer be given now?"""
        if self.live:
            return self.plan is not None and self.plan.status == plan_lib.PLAN_IN_REVIEW
        return not self.link.decisions.exists()

    def public(self) -> dict:
        return public_plan(self.plan) if self.live else self.link.snapshot["page"]

    @property
    def labels(self) -> dict[str, str]:
        """{stored worker: name on the page}. Never part of `public`."""
        if self.live:
            return worker_labels(self.plan.work_areas) if self.plan is not None else {}
        return self.link.snapshot["workers"]

    def state(self) -> dict:
        """The part of the page that changes as people comment and answer."""
        labels = self.labels
        comments = comments_for(self.link.program_id, self.link.plan_id)
        decision = decisions_for(self.link.program_id, self.link.plan_id).first()
        return {
            "open": self.open,
            "comments": [serialize_comment(c, labels=labels) for c in comments],
            "decision": serialize_decision(decision) if decision else None,
        }


# -- taking comments and the answer ---------------------------------------------------


def _clean_name(raw) -> str:
    name = " ".join(str(raw or "").split())
    if not name:
        raise ReviewError("Please give your name first.")
    if len(name) > MAX_NAME:
        raise ReviewError(f"Keep your name under {MAX_NAME} characters.")
    return name


def _clean_note(raw) -> str:
    note = str(raw or "").replace("\x00", "").strip()
    if len(note) > MAX_NOTE:
        raise ReviewError(f"Keep it under {MAX_NOTE} characters.")
    return note


def _km(a, b) -> float:
    lat = math.radians((a[1] + b[1]) / 2)
    return math.hypot((a[0] - b[0]) * 111.32 * math.cos(lat), (a[1] - b[1]) * 110.57)


def _number(raw) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        raise ReviewError("Tap the place on the map again.")
    return float(raw)


def _where(linked: LinkedPlan, data) -> tuple[str, str, float | None, float | None]:
    """The comment's (kind, target, lon, lat), checked against this plan and no other."""
    kind = data.get("kind")
    public = linked.public()
    if kind == KIND_AREA:
        wanted = str(data.get("target") or "")
        area = next((a for a in public["areas"] if a["id"] == wanted), None)
        if area is None:
            raise ReviewError("That work area is not in this plan.")
        lon, lat = area["centroid"] if len(area["centroid"]) == 2 else (None, None)
        return kind, wanted, lon, lat
    if kind == KIND_WORKER:
        wanted = str(data.get("target") or "")
        stored = {v: k for k, v in linked.labels.items()}
        if wanted not in stored:
            raise ReviewError("That worker is not in this plan.")
        spots = [a["centroid"] for a in public["areas"] if a["worker"] == wanted and len(a["centroid"]) == 2]
        lon = sum(c[0] for c in spots) / len(spots) if spots else None
        lat = sum(c[1] for c in spots) / len(spots) if spots else None
        return kind, stored[wanted], lon, lat
    if kind == KIND_PLACE:
        spot = (_number(data.get("lon")), _number(data.get("lat")))
        spots = [a["centroid"] for a in public["areas"] if len(a["centroid"]) == 2]
        if not -90 <= spot[1] <= 90 or not any(_km(spot, c) <= MAX_PLACE_KM for c in spots):
            raise ReviewError("That spot is too far from this plan.")
        return kind, "", spot[0], spot[1]
    raise ReviewError("Pick a place on the map first.")


def _usable(link: PlanReviewLink) -> PlanReviewLink:
    """The link, locked, still usable: a revoke wins over an answer already on its way."""
    link = PlanReviewLink.objects.select_for_update().get(pk=link.pk)
    if not link.is_usable:
        raise ReviewClosed("This link can no longer be used.")
    link.last_used_at = timezone.now()
    link.save(update_fields=["last_used_at"])
    return link


_CLOSED = "This plan is not open for comments at the moment."


@transaction.atomic
def add_comment(link: PlanReviewLink, data: dict) -> PlanReviewComment:
    link = _usable(link)
    linked = LinkedPlan(link)
    if not linked.open:
        raise ReviewClosed(_CLOSED)
    name = _clean_name(data.get("name"))
    note = _clean_note(data.get("note"))
    reason = data.get("reason")
    if reason not in dict(REASONS):
        raise ReviewError("Choose a reason.")
    if reason == "other" and not note:
        raise ReviewError("Say what is wrong in a few words.")
    kind, target, lon, lat = _where(linked, data)
    if comments_for(link.program_id, link.plan_id).filter(decision=None).count() >= MAX_OPEN_COMMENTS:
        raise ReviewError("This plan has as many comments as it can hold. Send your answer.")
    return PlanReviewComment.objects.create(
        program_id=link.program_id,
        plan_id=link.plan_id,
        link=link,
        kind=kind,
        target=target,
        lon=lon,
        lat=lat,
        reason=reason,
        note=note,
        author_name=name,
    )


@transaction.atomic
def withdraw_comment(link: PlanReviewLink, comment_id) -> None:
    """Take back a comment made through this link and not yet sent with an answer."""
    link = _usable(link)
    if not LinkedPlan(link).open:
        raise ReviewClosed(_CLOSED)
    try:
        comment_id = int(comment_id)
    except (TypeError, ValueError):
        raise ReviewError("That comment is not there.") from None
    done = link.comments.filter(pk=comment_id, decision=None, withdrawn_at=None).update(withdrawn_at=timezone.now())
    if not done:
        raise ReviewError("That comment can't be removed.")


@transaction.atomic
def decide(link: PlanReviewLink, data: dict) -> PlanReviewDecision:
    """Record the partner's answer and, for a labs-only programme, move the plan."""
    from connect_labs.microplans.core.data_access import StalePlanError

    link = _usable(link)
    linked = LinkedPlan(link)
    if not linked.open:
        raise ReviewClosed("This plan is not open for an answer at the moment.")
    choice = data.get("decision")
    if choice not in (DECISION_APPROVE, DECISION_CHANGES):
        raise ReviewError("Choose approve, or ask for changes.")
    name = _clean_name(data.get("name"))
    note = _clean_note(data.get("note"))
    revision = data.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int):
        raise ReviewError("Open the page again, then answer.")
    waiting = comments_for(link.program_id, link.plan_id).filter(decision=None)
    if choice == DECISION_CHANGES and not note and not waiting.exists():
        raise ReviewError("Say what should change: comment on the map, or write it here.")
    changed = "The plan was changed after you opened this page. Open it again to see the new one."
    if linked.live and revision != int(linked.plan.data.get("revision", 0)):
        raise PlanChanged(changed)
    decision = PlanReviewDecision.objects.create(
        program_id=link.program_id,
        plan_id=link.plan_id,
        link=link,
        decision=choice,
        author_name=name,
        note=note,
        plan_revision=revision if linked.live else int(link.snapshot["page"]["revision"]),
        applied=linked.live,
    )
    waiting.update(decision=decision)
    if linked.live:
        da = _live_access(link.program_id)
        try:
            da.record_partner_decision(
                link.plan_id,
                to=plan_lib.PLAN_APPROVED if choice == DECISION_APPROVE else plan_lib.PLAN_DRAFT,
                decision=serialize_decision(decision) | {"comments": decision.comments.count()},
                base_revision=revision,
            )
        except StalePlanError:
            raise PlanChanged(changed) from None
        finally:
            da.close()
    return decision


# -- what planners see ----------------------------------------------------------------


def review_state(program_id, plan) -> dict:
    """Links, comments and answers for one plan, for the plan page and the MCP tools."""
    here = {str(w.get("id")) for w in plan.work_areas}
    workers = {str(w.get("opportunity_access")) for w in plan.work_areas if w.get("opportunity_access")}
    comments = []
    for c in comments_for(program_id, plan.id):
        row = serialize_comment(c, planner=True)
        row["still_in_plan"] = (
            c.target in here if c.kind == KIND_AREA else c.target in workers if c.kind == KIND_WORKER else True
        )
        comments.append(row)
    decisions = [serialize_decision(d) for d in decisions_for(program_id, plan.id)]
    last = decisions[0] if decisions else None
    return {
        "plan_status": plan.status,
        "plan_status_label": plan_lib.PLAN_STATUS_LABELS.get(plan.status, plan.status),
        "links": [serialize_link(link) for link in links_for(program_id, plan.id)],
        "comments": comments,
        "open_comments": sum(1 for c in comments if not c["answered"]),
        "decisions": decisions,
        # An answer labs could not act on itself: a planner still has to move the plan.
        "awaiting_planner": (
            ("approved" if last["decision"] == DECISION_APPROVE else "draft")
            if last and not last["applied"] and plan.status == plan_lib.PLAN_IN_REVIEW
            else None
        ),
    }
