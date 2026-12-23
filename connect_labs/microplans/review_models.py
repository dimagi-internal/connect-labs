"""The partner's review of a microplan: private links, comments, and the answer.

A **plan review link** lets the organisation a plan was drawn for open that one plan,
comment on it and answer it, without signing in. It follows the area link in
``solicitations/geography_models.py``: only a keyed hash of the token is stored, the
raw token is shown once to whoever issued it, and a link expires and can be revoked.

Comments and answers live here rather than inside the plan record because the plan is
one JSON document every editor save rewrites whole: a comment arriving while a planner
regroups must not be lost, nor cost the planner their save.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

KIND_AREA = "area"
KIND_WORKER = "worker"
KIND_PLACE = "place"
KINDS = (
    (KIND_AREA, "A work area"),
    (KIND_WORKER, "One worker's whole area"),
    (KIND_PLACE, "A spot on the map outside the plan"),
)

REASONS = (
    ("nobody_lives_here", "Nobody lives here"),
    ("not_safe", "Not safe"),
    ("families_missing", "Families missing from the map"),
    ("too_far", "Too far for one worker"),
    ("other", "Something else"),
)

DECISION_APPROVE = "approve"
DECISION_CHANGES = "changes"
DECISIONS = (
    (DECISION_APPROVE, "Approved"),
    (DECISION_CHANGES, "Changes asked for"),
)


class PlanReviewLink(models.Model):
    """A private link to review one microplan."""

    program_id = models.IntegerField()
    plan_id = models.IntegerField()
    # Who the link is for ("the organisation's name"); shown on the page and the links list.
    label = models.CharField(max_length=255, blank=True, default="")

    token_hash = models.CharField(max_length=64, unique=True)
    token_hint = models.CharField(max_length=8, blank=True, default="")

    # Only for a program held in Connect: the page as it was when the link was issued
    # (``page``) and which stored worker each name on it is (``workers``, never shown).
    # Such a plan can be read only with a Connect sign-in, which the person holding the
    # link does not have. NULL for a labs-only program, whose plan is read live.
    snapshot = models.JSONField(null=True, blank=True)

    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["program_id", "plan_id"], name="plan_review_link_plan")]

    def __str__(self) -> str:
        return self.label or f"plan review link {self.pk}"

    @property
    def is_usable(self) -> bool:
        return self.revoked_at is None and self.expires_at > timezone.now()

    @property
    def state(self) -> str:
        if self.revoked_at is not None:
            return "revoked"
        return "active" if self.expires_at > timezone.now() else "expired"


class PlanReviewDecision(models.Model):
    """One answer to a plan: approved, or changes asked for."""

    program_id = models.IntegerField()
    plan_id = models.IntegerField()
    link = models.ForeignKey(PlanReviewLink, null=True, on_delete=models.SET_NULL, related_name="decisions")
    decision = models.CharField(max_length=8, choices=DECISIONS)
    author_name = models.CharField(max_length=120)
    note = models.TextField(blank=True, default="")
    # The version of the plan that was answered.
    plan_revision = models.IntegerField(default=0)
    # Whether the answer moved the plan's status. False for a program held in Connect,
    # where a planner moves it (see PlanReviewLink.snapshot).
    applied = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["program_id", "plan_id"], name="plan_review_decision_plan")]

    def __str__(self) -> str:
        return f"plan {self.plan_id}: {self.decision}"


class PlanReviewComment(models.Model):
    """One comment on a work area, a worker's whole area, or a spot outside the plan."""

    program_id = models.IntegerField()
    plan_id = models.IntegerField()
    link = models.ForeignKey(PlanReviewLink, null=True, on_delete=models.SET_NULL, related_name="comments")
    kind = models.CharField(max_length=8, choices=KINDS)
    # The work area's id or the worker's code; blank for a spot on the map.
    target = models.CharField(max_length=255, blank=True, default="")
    # Where it is, kept so the comment still has a place after the plan is redrawn.
    lon = models.FloatField(null=True, blank=True)
    lat = models.FloatField(null=True, blank=True)
    reason = models.CharField(max_length=24, choices=REASONS)
    note = models.TextField(blank=True, default="")
    author_name = models.CharField(max_length=120)
    created_at = models.DateTimeField(default=timezone.now)
    # Taken back by the person who wrote it, before they answered.
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    # The answer it was sent with; NULL while the review is still open.
    decision = models.ForeignKey(
        PlanReviewDecision, null=True, blank=True, on_delete=models.SET_NULL, related_name="comments"
    )

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["program_id", "plan_id"], name="plan_review_comment_plan")]

    def __str__(self) -> str:
        return f"plan {self.plan_id} {self.kind} {self.target}: {self.reason}"
