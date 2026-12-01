"""Audit reviews: follow-up tickets for entities a source report (KC Pulse) shows as yellow or red.

Real labs-DB tables (like pulse, benchmarks and supply_chain): the reviews are labs' own data.

What is stored, and what is derived
-----------------------------------
STORED, the inputs and the source of truth:

- ``AuditSource``  one per audit workflow: which report it follows and how it is set up.
- ``SourceRun``    a frozen copy of the figures from one saved run of that report.
- ``Decision``     what staff decided on a run's proposal: open a review, close one, or
                   set a proposal aside this week.
- ``TeamEvent``    an action or comment staff recorded on a review.
- ``Attachment``   a document staff attached to an action (e.g. the record of an escalation).
- ``CallNote``     staff notes for a call with an LLO, and its points (``CallNoteItem``), each
                   taken from a review (a comment, an action or a metric's figures).

DERIVED, rebuilt by ``service.recompute`` after every new run or decision, by replaying every
stored run through the rules (``engine.py``) with the stored decisions:

- ``Review``       one row per review, for lists and analytics.
- ``AuditWorld``   the page's whole answer, served as it is.

So a change to the rules applies to past weeks as well (decided 2026-11-23, while the rules are
still being iterated); only staff decisions and team events are kept as they were made.
"""

from django.conf import settings
from django.db import models

# Read once here: SettingsVersion has a field named `settings`, which hides the module inside its class body.
USER_MODEL = settings.AUTH_USER_MODEL


class AuditSource(models.Model):
    """One audit workflow and the report it follows."""

    MODE_TEST = "test"
    MODE_LIVE = "live"

    workflow_id = models.IntegerField(unique=True, help_text="The audit workflow's definition id.")
    opportunity_id = models.IntegerField(null=True, blank=True, help_text="The scope the workflows are read in.")
    program_id = models.IntegerField(null=True, blank=True)
    source_workflow_id = models.IntegerField(db_index=True, help_text="The report followed (KC Pulse).")
    go_live_run_id = models.IntegerField(
        null=True, blank=True, help_text="The first source run that can open reviews; earlier runs are history."
    )
    go_live_week = models.CharField(
        max_length=10,
        blank=True,
        help_text="The week of go_live_run_id, kept so go-live survives the report rebuilding that run.",
    )
    mode = models.CharField(max_length=10, default=MODE_TEST)
    program_name = models.CharField(max_length=200, blank=True)
    setup = models.JSONField(
        default=dict, blank=True, help_text="Registry set-up: pool, parents, supporting, known, registry."
    )
    settings = models.JSONField(default=dict, blank=True, help_text="Saved rule settings (engine.default_config).")
    legacy_run_id = models.IntegerField(
        null=True, blank=True, help_text="A run whose saved decisions must be imported before any new one is taken."
    )
    imported_from_run_id = models.IntegerField(
        null=True, blank=True, help_text="The workflow run whose saved decisions were imported, once."
    )
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "audit_reviews"
        db_table = "labs_audit_review_source"

    def __str__(self):
        return f"Audit reviews for workflow {self.workflow_id} (follows {self.source_workflow_id})"


class SourceRun(models.Model):
    """The figures the rules read from one completed run of the source report, frozen on first sight."""

    source = models.ForeignKey(AuditSource, on_delete=models.CASCADE, related_name="source_runs")
    run_id = models.IntegerField()
    period_start = models.CharField(max_length=10, blank=True)
    period_end = models.CharField(max_length=10, blank=True)
    completed_at = models.CharField(max_length=40, blank=True)
    data = models.JSONField(help_text="engine.from_kc_run's shape: programme, llo, opportunity, worker, measures.")
    ingested_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "audit_reviews"
        db_table = "labs_audit_review_source_run"
        constraints = [models.UniqueConstraint(fields=["source", "run_id"], name="audit_review_source_run_once")]
        ordering = ["period_end", "completed_at"]


class Decision(models.Model):
    """A person's decision on one entity's proposal in one source run."""

    OPEN = "open"
    CLOSE = "close"
    DISMISS = "dismiss"
    KINDS = [(OPEN, "Open a review"), (CLOSE, "Close a review"), (DISMISS, "Not this week")]

    source = models.ForeignKey(AuditSource, on_delete=models.CASCADE, related_name="decisions")
    kind = models.CharField(max_length=10, choices=KINDS)
    run_id = models.IntegerField(help_text="The source run the decision was made on.")
    week = models.CharField(
        max_length=10,
        blank=True,
        help_text="That run's week (as-of date). Decisions follow the week, so a rebuilt run keeps them.",
    )
    entity = models.CharField(max_length=300, help_text="program | llo:<name> | opp:<id> | flw:<username>")
    review_number = models.IntegerField(null=True, blank=True, help_text="For an open: the review's number.")
    status = models.CharField(max_length=30, blank=True, help_text="For a close: closed_improved and so on.")
    metrics = models.JSONField(
        default=list, blank=True, help_text="For an open: the metrics it was opened for, kept if the rules change."
    )
    closes_review = models.IntegerField(
        null=True, blank=True, help_text="For a close: the number of the review it closes, and no other."
    )
    note = models.TextField(blank=True)
    decided_by = models.CharField(max_length=200, blank=True, help_text="The name shown on the timeline.")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    decided_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    #: Undone ("put back in Triage"): kept for the record, no longer counted. Only a "Not this week" is undone.
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.CharField(max_length=200, blank=True)
    revoke_note = models.TextField(blank=True)

    class Meta:
        app_label = "audit_reviews"
        db_table = "labs_audit_review_decision"
        constraints = [
            models.UniqueConstraint(
                fields=["source", "kind", "run_id", "entity"],
                condition=models.Q(revoked_at__isnull=True),
                name="audit_review_decision_once",
            ),
            models.UniqueConstraint(
                fields=["source", "review_number"],
                condition=models.Q(review_number__isnull=False),
                name="audit_review_number_once",
            ),
        ]
        ordering = ["decided_at", "id"]


class TeamEvent(models.Model):
    """An action or comment staff recorded on a review."""

    source = models.ForeignKey(AuditSource, on_delete=models.CASCADE, related_name="team_events")
    event_id = models.CharField(max_length=60, help_text="Made by the page, so a retried save is not doubled.")
    review_key = models.CharField(max_length=320, help_text="<entity>@<run the review was opened in>")
    review_number = models.IntegerField(
        null=True, blank=True, help_text="The review it belongs to; unlike review_key, a rebuilt run keeps it."
    )
    type = models.CharField(max_length=30)
    payload = models.JSONField(default=dict, blank=True)
    created_by = models.CharField(max_length=200, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField()

    class Meta:
        app_label = "audit_reviews"
        db_table = "labs_audit_review_team_event"
        constraints = [models.UniqueConstraint(fields=["source", "event_id"], name="audit_review_event_once")]
        ordering = ["created_at", "id"]


class Attachment(models.Model):
    """A document staff uploaded for an action on a review: the file itself is in Labs' file store
    (private, ``default_storage``); an action's payload names it by id under ``attachments``."""

    source = models.ForeignKey(AuditSource, on_delete=models.CASCADE, related_name="attachments")
    storage_key = models.CharField(max_length=500)
    filename = models.CharField(max_length=200)
    content_type = models.CharField(max_length=100, blank=True)
    size_bytes = models.IntegerField()
    sha256 = models.CharField(max_length=64)
    uploaded_by = models.CharField(max_length=200, blank=True)
    user = models.ForeignKey(USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    uploaded_at = models.DateTimeField()

    class Meta:
        app_label = "audit_reviews"
        db_table = "labs_audit_review_attachment"
        ordering = ["uploaded_at", "id"]


class SettingsVersion(models.Model):
    """One saved version of an audit workflow's rule settings: who saved it, when, and why.

    ``AuditSource.settings`` is always the newest version's settings. Undo saves the previous
    version's settings again as a new version, so the history only grows.
    """

    source = models.ForeignKey(AuditSource, on_delete=models.CASCADE, related_name="settings_versions")
    number = models.IntegerField()
    settings = models.JSONField()
    note = models.CharField(max_length=300, blank=True)
    saved_by = models.CharField(max_length=200, blank=True)
    user = models.ForeignKey(USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    saved_at = models.DateTimeField()

    class Meta:
        app_label = "audit_reviews"
        db_table = "labs_audit_review_settings_version"
        constraints = [models.UniqueConstraint(fields=["source", "number"], name="audit_review_settings_version_once")]
        ordering = ["number"]


class Review(models.Model):
    """Derived: one review as the last recompute left it."""

    source = models.ForeignKey(AuditSource, on_delete=models.CASCADE, related_name="reviews")
    number = models.IntegerField()
    entity = models.CharField(max_length=300)
    entity_type = models.CharField(max_length=20)
    name = models.CharField(max_length=300, blank=True)
    llo = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=30)
    opened_run_id = models.IntegerField()
    opened_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    metrics = models.JSONField(default=list)
    previous_number = models.IntegerField(null=True, blank=True)
    team_event_count = models.IntegerField(default=0)
    last_action_at = models.DateTimeField(null=True, blank=True)
    last_action_type = models.CharField(max_length=40, blank=True)

    class Meta:
        app_label = "audit_reviews"
        db_table = "labs_audit_review"
        constraints = [models.UniqueConstraint(fields=["source", "number"], name="audit_review_one_per_number")]
        ordering = ["number"]


class AuditWorld(models.Model):
    """Derived: what the page shows, as the last recompute produced it."""

    source = models.OneToOneField(AuditSource, on_delete=models.CASCADE, related_name="world")
    engine_version = models.IntegerField()
    fingerprint = models.CharField(max_length=64, help_text="Of the inputs it was computed from.")
    payload = models.JSONField()
    computed_at = models.DateTimeField()

    class Meta:
        app_label = "audit_reviews"
        db_table = "labs_audit_review_world"


class CallNote(models.Model):
    """Staff notes for one call with an LLO: the points to raise (``CallNoteItem``), who was on it and
    what was said. Internal to Dimagi; nothing here is sent to the LLO. Any number of calls per LLO.

    Marking a call held records a Share feedback · Call with LLO action on each discussed item's review
    (a ``TeamEvent``); the note keeps the ids of the events it made."""

    STATUS_PLANNED = "planned"
    STATUS_HELD = "held"
    STATUSES = [(STATUS_PLANNED, "Planned"), (STATUS_HELD, "Held")]

    source = models.ForeignKey(AuditSource, on_delete=models.CASCADE, related_name="call_notes")
    number = models.IntegerField(help_text="Shown to staff: Call 1, 2... per audit workflow.")
    llo = models.CharField(max_length=300, help_text="The LLO's entity key: llo:<name>.")
    llo_name = models.CharField(max_length=200, blank=True)
    call_date = models.DateField(null=True, blank=True)
    title = models.CharField(max_length=200, blank=True)
    attendees = models.TextField(blank=True)
    notes = models.TextField(blank=True, help_text="Free notes, in the timeline's Markdown.")
    notes_doc_url = models.CharField(
        max_length=500,
        blank=True,
        help_text="The call's Gemini notes (a Google Doc). Only the link is kept: imports read it and keep nothing.",
    )
    status = models.CharField(max_length=10, choices=STATUSES, default=STATUS_PLANNED)
    held_at = models.DateTimeField(null=True, blank=True)
    held_by = models.CharField(max_length=200, blank=True)
    version = models.IntegerField(default=1, help_text="Bumped on every change: a stale save is refused.")
    created_by = models.CharField(max_length=200, blank=True)
    user = models.ForeignKey(USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField()
    updated_by = models.CharField(max_length=200, blank=True)
    updated_at = models.DateTimeField()

    class Meta:
        app_label = "audit_reviews"
        db_table = "labs_audit_review_call_note"
        constraints = [models.UniqueConstraint(fields=["source", "number"], name="audit_review_call_note_once")]
        ordering = ["-call_date", "-number"]


class CallNoteItem(models.Model):
    """One point to raise on a call: a team comment or action, a metric's figures, or a whole review (every
    metric under review and its latest action), from a review; or a point typed on the call.

    ``snapshot`` is a copy taken when the point was added (the comment's text, or the metrics' values and
    bands in that week), so the note reads the same after the review moves on."""

    KIND_EVENT = "event"
    KIND_METRIC = "metric"
    KIND_POINT = "point"
    KIND_REVIEW = "review"
    KINDS = [
        (KIND_EVENT, "Comment or action"),
        (KIND_METRIC, "Metric"),
        (KIND_POINT, "Point"),
        (KIND_REVIEW, "Whole review"),
    ]
    TO_DISCUSS = "to_discuss"
    DISCUSSED = "discussed"
    NOT_COVERED = "not_covered"
    STATUSES = [(TO_DISCUSS, "To discuss"), (DISCUSSED, "Discussed"), (NOT_COVERED, "Not covered")]

    note = models.ForeignKey(CallNote, on_delete=models.CASCADE, related_name="items")
    item_id = models.CharField(max_length=60, help_text="Made by the page, so a retried add is not doubled.")
    kind = models.CharField(max_length=10, choices=KINDS)
    review_number = models.IntegerField(null=True, blank=True)
    review_key = models.CharField(max_length=320, blank=True)
    entity = models.CharField(max_length=300, blank=True)
    entity_name = models.CharField(max_length=300, blank=True)
    entity_type = models.CharField(max_length=20, blank=True)
    event_id = models.CharField(max_length=60, blank=True, help_text="The comment or action (kind event).")
    metric = models.CharField(max_length=120, blank=True, help_text="The metric id (kind metric).")
    snapshot = models.JSONField(default=dict, blank=True)
    point = models.TextField(blank=True, help_text="What to raise, in staff's words.")
    status = models.CharField(max_length=12, choices=STATUSES, default=TO_DISCUSS)
    outcome = models.TextField(blank=True, help_text="What was said on the call.")
    position = models.IntegerField(default=0)
    carried_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="carried_to"
    )
    recorded_event_id = models.CharField(
        max_length=60, blank=True, help_text="The Call with LLO action this point was recorded in."
    )
    added_by = models.CharField(max_length=200, blank=True)
    user = models.ForeignKey(USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    added_at = models.DateTimeField()

    class Meta:
        app_label = "audit_reviews"
        db_table = "labs_audit_review_call_note_item"
        constraints = [models.UniqueConstraint(fields=["note", "item_id"], name="audit_review_call_item_once")]
        ordering = ["position", "id"]
