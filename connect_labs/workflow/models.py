"""The workflow app's tables: a record of each workflow action that was run, and the
coaching charts its previews froze.

Everything else a workflow owns lives in Connect's LabsRecord API. An action's
EFFECTS are written where they always are (tasks as LabsRecords, conversations in
OCS); this row is the labs-side record of the run itself — who asked, through which
door (a button on the page, the labs MCP, canopy acting as the visitor), for which
workers, and what happened to each. It is read while the action runs (a page or an
agent polling its progress) and afterwards as its audit trail. It names workers by
username and carries the prompt text, and no patient data.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models


class WorkflowActionExecution(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        COMPLETED_WITH_ERRORS = "completed_with_errors", "Completed with errors"
        FAILED = "failed", "Failed"

    #: The person the action ran as: its tasks are theirs and its conversations
    #: are started with their OCS account.
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    #: "page" (a button), "mcp" (a PAT or MCP sign-in), or "canopy" (canopy acting
    #: as the visitor). `actor` is canopy's agent slug when there is one.
    via = models.CharField(max_length=16)
    actor = models.CharField(max_length=100, blank=True, default="")

    definition_id = models.IntegerField()
    #: The run it acted on -- or none, for a PAGE's action, which acts within the
    #: page's scope instead (``page_scope``, e.g. "program:25"; workflow/actions.py).
    run_id = models.IntegerField(db_index=True, null=True, blank=True)
    page_scope = models.CharField(max_length=200, blank=True, default="")
    opportunity_id = models.IntegerField(null=True, blank=True)
    program_id = models.IntegerField(null=True, blank=True)

    #: The workflow's name for the action (`config.actions[].key`) and its type
    #: (`actions.ACTION_TYPES`), both as they were when it ran.
    action_key = models.CharField(max_length=64)
    action_type = models.CharField(max_length=64)
    #: The resolved arguments that were previewed and confirmed.
    arguments = models.JSONField()

    status = models.CharField(max_length=32, choices=Status.choices, default=Status.QUEUED)
    #: worker key -> {"status": "ok"|"failed", "task_id", "session_id", "error", "at"}
    results = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["run_id", "action_key"])]
        ordering = ["-created_at"]

    def worker_keys(self) -> list[str]:
        return [item["key"] for item in (self.arguments or {}).get("workers") or []]

    def as_dict(self) -> dict:
        results = self.results or {}
        keys = self.worker_keys()
        ok = sum(1 for k in keys if (results.get(k) or {}).get("status") == "ok")
        failed = sum(1 for k in keys if (results.get(k) or {}).get("status") == "failed")
        return {
            "id": self.pk,
            "action": self.action_key,
            "type": self.action_type,
            "status": self.status,
            "via": self.via,
            "run_id": self.run_id,
            "page_scope": self.page_scope or None,
            "progress": {"total": len(keys), "done": ok + failed, "ok": ok, "failed": failed},
            "results": results,
            "error": self.error,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }


class CoachChart(models.Model):
    """A coaching chart as a person previewed it, frozen: the Vega-Lite spec, the data
    Labs resolved for it, and Labs' caption (``coach_charts/chart.py``).

    Made when a coaching preview pictures a worker, and never changed: the id is a
    hash of the chart's content and of who previewed it for which run and worker, so
    the same preview finds the same row. The conversation that is sent links to it
    (``coach_image``), so the picture Open Chat Studio fetches is the one that was
    approved -- not re-graded when it is fetched. Holds a worker's own figures and
    anonymous peers' (``Peer A`` ...) figures, no names but the worker's first name.
    """

    id = models.CharField(max_length=32, primary_key=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    run_id = models.IntegerField()
    opportunity_id = models.IntegerField(null=True, blank=True)
    program_id = models.IntegerField(null=True, blank=True)
    #: The worker it pictures ('<opportunity_id>::<username>').
    worker_key = models.CharField(max_length=200)
    #: What was asked for (``chart.normalise_request``) and the chart that resolved.
    request = models.JSONField()
    chart = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["run_id", "worker_key"])]


class PublicRunShare(models.Model):
    """A public link to a completed run, and the frozen copy of the run it shows.

    The visitor has no Connect token, so nothing can be read at view time: ``payload``
    holds everything the page draws. It holds real report data, worker names included,
    and is deleted (set to NULL) when the share ends. The row stays, with no report data
    in it, as the record of who shared what and when. See ``public_shares.py`` and
    docs/superpowers/specs/2026-11-02-public-run-share-links-design.md.
    """

    class EndedReason(models.TextChoices):
        EXPIRED = "expired", "Expired"
        ENDED = "ended", "Ended by a person"
        SOURCE_DELETED = "source_deleted", "The run or its workflow was deleted"

    token = models.CharField(max_length=64, unique=True)
    definition_id = models.IntegerField()
    run_id = models.IntegerField()
    opportunity_id = models.IntegerField(null=True, blank=True)
    program_id = models.IntegerField(null=True, blank=True)
    workflow_name = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    ended_reason = models.CharField(max_length=20, choices=EndedReason.choices, blank=True)
    last_viewed_at = models.DateTimeField(null=True, blank=True)
    view_count = models.PositiveIntegerField(default=0)
    payload = models.JSONField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["run_id"]), models.Index(fields=["definition_id"])]


class PersonalPage(models.Model):
    """A page one person owns, outside any organisation, programme or opportunity.

    The row is the page's tenant: its definition and render code are ``LabsLocalRecord``
    rows filed under ``personal_pages.personal_scope_id(pk)`` as the opportunity id, the
    way a CommCare project's are (hqdata/workflows.py). Who may open it is decided from
    this row alone, before the definition is read: its owner, Dimagi staff (hand-granted
    ``is_staff``), anyone named in ``shared_people`` (a username or an email), and anyone
    who may use a scope in ``shared_scopes`` ("program:25", "opportunity:10133",
    "organization:<slug>", or "dimagi" for every Dimagi sign-in). Only the owner and staff
    change it. See workflow/personal_pages.py.
    """

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="personal_pages")
    slug = models.CharField(max_length=60)
    definition_id = models.IntegerField(null=True, blank=True)
    shared_people = models.JSONField(default=list, blank=True)
    shared_scopes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "slug"], name="personal_page_owner_slug")]

    def __str__(self):
        return f"{self.owner.username}/{self.slug}"


class PreviewResult(models.Model):
    """A live run's preview, built on a worker and kept until the data behind it changes.

    The live (unsaved) run of a big report took minutes to build on the web tier on every
    open (342 s for MBW's Solina report, 1 Dec 2026), and its answer was kept only 120 s in
    the cache. A report that opts in (`config.preview_on_worker`) builds on a Celery worker
    instead and keeps the answer here: gzip'd JSON, so a 9 MB payload is about a megabyte,
    and in Postgres rather than the cache, which shares its Redis with the Celery broker.

    `key` carries everything the answer depends on: the viewer (the build reads worker
    names as them), the run, its state, and a fingerprint of the cached data it was built
    from (preview_build.data_fingerprint). A change to any of them is a new key, so a row
    is never stale, only unused; unused rows are removed when their run is built again,
    and every row expires. The payload is aggregate report figures plus the run's case
    index as the snapshot builder produces it, the same thing a saved run stores.
    """

    key = models.CharField(max_length=200, unique=True)
    run_id = models.IntegerField(db_index=True)
    user_id = models.IntegerField(null=True, blank=True)
    body_gz = models.BinaryField()
    size_bytes = models.IntegerField(default=0)
    build_seconds = models.FloatField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)

    def __str__(self):
        return f"preview run {self.run_id} user {self.user_id}"
