"""CommCare projects, what is pulled from them, and the durable rows they keep."""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import F, Func, Q, Value
from django.db.models.functions import Coalesce
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from connect_labs.hqdata.scope import hq_scope_id
from connect_labs.utils.encrypted_fields import EncryptedTextField

# A sync that has not heartbeat for this long is presumed dead (a deploy hard-kills every task
# with no drain), and the next run may take its lease. Short on purpose: a job a deploy killed is
# redelivered at once (mcp/jobs.py), and it must not find the source held for half an hour. A
# batch commits, and so heartbeats, well inside this (one HQ page has a 2 minute timeout).
LEASE_SECONDS = 5 * 60


class ChangeNumber(Func):
    """The writing transaction's id: what a stored row's ``change_seq`` is set to, on insert AND on update.

    It orders a project's changes for whatever reads them incrementally (a pipeline's raw slot,
    ``pipeline_feed``). ``synced_at`` cannot: a sync stamps every row with the moment the RUN began
    and commits batches for up to an hour after, so a reader that had moved past that moment would
    skip every batch committed later. Writes to a project's rows take turns (``Store.write_lock``),
    so a batch's transaction id is taken after the previous batch committed: the numbers follow
    commit order, and nothing can commit behind a reader's cursor.
    """

    template = "txid_current()"
    output_field = models.BigIntegerField()

    def __init__(self):
        super().__init__()


def change_order_index(name: str) -> models.Index:
    """``(project_id, change_seq, id)``, rows from before change numbers sorting first."""
    return models.Index(F("project_id"), Coalesce(F("change_seq"), Value(0)), F("id"), name=name)


class HQProject(models.Model):
    """One CommCare HQ domain on one HQ host: the unit of access, storage and sync."""

    STORAGE_LIVE = "live"
    STORAGE_PERSISTENT = "persistent"
    # Live rows are never expired: they stay until a person deletes them (``purge.start``). The label
    # says so, because a person choosing "live" is choosing what stays in labs' database.
    STORAGE_CHOICES = [
        (STORAGE_LIVE, "Live: synced only when asked, kept until you delete it"),
        (STORAGE_PERSISTENT, "Persistent: kept and refreshed on a schedule"),
    ]

    BACKEND_HQ_API = "hq_api"
    BACKEND_CHOICES = [(BACKEND_HQ_API, "CommCare HQ API")]

    STORE_LABS = "labs"
    STORE_EXTERNAL = "external"
    STORE_CHOICES = [
        (STORE_LABS, "Labs"),
        (STORE_EXTERNAL, "A database the customer hosts"),
    ]

    STATUS_ACTIVE = "active"
    STATUS_NEEDS_REAUTH = "needs_reauth"
    STATUS_ERROR = "error"
    STATUS_PAUSED = "paused"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_NEEDS_REAUTH, "Needs a working CommCare API key"),
        (STATUS_ERROR, "Last sync failed"),
        (STATUS_PAUSED, "Paused"),
    ]

    hq_host = models.CharField(max_length=255, default="www.commcarehq.org")
    domain = models.CharField(max_length=255)
    name = models.CharField(max_length=255, blank=True)

    storage_mode = models.CharField(max_length=16, choices=STORAGE_CHOICES, default=STORAGE_LIVE)
    # Where the rows COME FROM and where they LIVE are separate choices (see stores.py).
    backend = models.CharField(max_length=16, choices=BACKEND_CHOICES, default=BACKEND_HQ_API)
    store = models.CharField(max_length=16, choices=STORE_CHOICES, default=STORE_LABS)
    sync_interval_minutes = models.PositiveIntegerField(default=60)

    # Who runs the scheduled syncs: their jobs are this person's. What a sync reads CommCare WITH is the
    # project's own API key (``HQProjectKey``), never anybody's CommCare sign-in.
    sync_owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    last_error = models.TextField(blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # How many rows are stored, as last counted (``counts.py``). Counting reads the whole of a big
    # project (over a minute for millions of cases), so a page shows these and never counts.
    form_count = models.PositiveBigIntegerField(null=True, blank=True)
    case_count = models.PositiveBigIntegerField(null=True, blank=True)
    counted_at = models.DateTimeField(null=True, blank=True)

    # Deleting what is stored (``purge.py``) runs in the background. ``data_generation`` moves when it
    # is asked for, and a sync writes only under the generation it began in, so a sync that was
    # running cannot put rows back.
    data_generation = models.PositiveIntegerField(default=0)
    purge_started_at = models.DateTimeField(null=True, blank=True)
    purge_heartbeat_at = models.DateTimeField(null=True, blank=True)
    purge_removed = models.PositiveBigIntegerField(default=0)
    purge_saved_runs = models.BooleanField(default=False)
    delete_after_purge = models.BooleanField(default=False)

    class Meta:
        app_label = "hqdata"
        constraints = [
            models.UniqueConstraint(fields=["hq_host", "domain"], name="uniq_hqproject_host_domain"),
            models.CheckConstraint(
                condition=Q(sync_interval_minutes__gte=5), name="hqproject_sync_interval_at_least_5_minutes"
            ),
        ]

    def __str__(self) -> str:
        return self.name or self.domain

    @property
    def scope_id(self) -> int:
        """The integer the analysis caches key this project's rows by."""
        return hq_scope_id(self.pk)

    def purge_rows(self) -> dict[str, int] | None:
        """Delete every stored form and case of this project, from wherever its store is.

        Rows carry no foreign key to the project (see ``HQForm``), so deleting the project does
        not do this by itself. Returns None when the store could not be reached: the project can
        still be deleted, and what a customer's own database holds stays theirs to remove.
        """
        from connect_labs.hqdata.stores import StoreUnavailable, store_for
        from connect_labs.hqdata.sync import drop_labs_cache_copies, invalidate_project_caches

        drop_labs_cache_copies(self.pk)  # staged form copies and computed results kept in labs
        try:
            with store_for(self).session() as store:
                purged = store.purge(self.pk)
                in_labs = store.alias == "default"
        except StoreUnavailable:
            return None
        if not in_labs:
            # A purge leaves no change numbers behind, so what pipelines kept in the customer's database
            # from these rows goes too (labs' own copies went above).
            invalidate_project_caches(self.pk)
        return purged

    def delete(self, *args, **kwargs):
        self.purge_rows()
        return super().delete(*args, **kwargs)

    @property
    def is_purging(self) -> bool:
        return self.purge_started_at is not None

    @property
    def is_persistent(self) -> bool:
        return self.storage_mode == self.STORAGE_PERSISTENT

    def sync_due(self, now=None) -> bool:
        """Whether a scheduled sync should run now."""
        if not self.is_persistent or self.is_purging or self.status in (self.STATUS_PAUSED, self.STATUS_NEEDS_REAUTH):
            return False
        now = now or timezone.now()
        return self.last_synced_at is None or now - self.last_synced_at >= timedelta(
            minutes=self.sync_interval_minutes
        )


class HQProjectKey(models.Model):
    """The CommCare API key a project's syncs read with. It is used for this project and nothing else.

    A key belongs to a CommCare account and is made on CommCare's API keys page, where it can be limited to
    one project. It is encrypted at rest and never shown again, logged, put in an error or returned by an
    API. One row per project even when a person uses one key for several: removing a project's key then
    never touches another project.
    """

    project = models.OneToOneField(HQProject, on_delete=models.CASCADE, related_name="sync_key")
    hq_username = models.CharField(max_length=255)
    api_key = EncryptedTextField()
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    added_at = models.DateTimeField(default=timezone.now)

    class Meta:
        app_label = "hqdata"

    def __str__(self) -> str:
        return f"key of {self.hq_username} for project {self.project_id}"

    __repr__ = __str__


class HQProjectMember(models.Model):
    """A person who may work in a project, as last proven by CommCare HQ.

    Membership is not granted in labs: it is read off the person's own CommCare account
    (the domains their HQ identity lists) and expires if not proven again, so a person
    removed from the domain on HQ loses access here without anyone telling labs.
    """

    ROLE_ADMIN = "admin"
    ROLE_MEMBER = "member"
    ROLE_CHOICES = [(ROLE_ADMIN, "Admin"), (ROLE_MEMBER, "Member")]

    project = models.ForeignKey(HQProject, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default=ROLE_MEMBER)
    verified_at = models.DateTimeField(default=timezone.now)

    class Meta:
        app_label = "hqdata"
        constraints = [models.UniqueConstraint(fields=["project", "user"], name="uniq_hqmember_project_user")]


class HQIdentity(models.Model):
    """What CommCare HQ last said about a person who has used it with labs.

    One row per labs user. A person who signs in with CommCare and has no Connect login
    (their ``User`` is created here, with no email) is a CommCare-ONLY identity; a Connect
    person who connected their CommCare account gets the same row, so memberships are proven
    the same way for both.
    """

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="hq_identity")
    hq_host = models.CharField(max_length=255)
    hq_username = models.CharField(max_length=255)
    # Kept for display only. Never matched against a labs user and never read as a
    # Dimagi address: HQ's word about an email is not labs' proof of it.
    email = models.CharField(max_length=255, blank=True)
    name = models.CharField(max_length=255, blank=True)
    domains = models.JSONField(default=list)
    refreshed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        app_label = "hqdata"
        # Not unique: one CommCare account can be a Connect person's linked account AND the
        # CommCare-only login they used first. Those are two labs users, each proving its own
        # memberships; a unique constraint turned the second sign-in into a 500.
        indexes = [models.Index(fields=["hq_host", "hq_username"], name="hqidentity_host_username")]


class HQScreenPermission(models.Model):
    """A person's leave for custom screens to read cases and save forms as them, in one project (`hqdata/screens.py`).

    Its own sign-in, with the scopes HQ's mobile addresses ask for, limited by HQ to the one project. The person's
    ordinary sign-in (``UserCCHQToken``) never has them. Giving leave again makes a new row, so nothing kept under
    an old row's id is ever read for another CommCare account.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="hq_screen_permissions")
    project = models.ForeignKey(HQProject, on_delete=models.CASCADE, related_name="screen_permissions")
    #: The CommCare account that gave it.
    hq_username = models.CharField(max_length=255)
    access_token = EncryptedTextField()
    refresh_token = EncryptedTextField(blank=True)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        app_label = "hqdata"
        constraints = [models.UniqueConstraint(fields=["user", "project"], name="uniq_hqscreenpermission")]

    @property
    def is_expired(self) -> bool:
        return self.expires_at <= timezone.now() + timedelta(seconds=60)


class HQSource(models.Model):
    """What is pulled from a project (forms or cases, optionally narrowed) and how far it has got."""

    KIND_FORMS = "forms"
    KIND_CASES = "cases"
    KIND_CHOICES = [(KIND_FORMS, "Forms"), (KIND_CASES, "Cases")]

    project = models.ForeignKey(HQProject, on_delete=models.CASCADE, related_name="sources")
    kind = models.CharField(max_length=8, choices=KIND_CHOICES)
    # Narrowing. Forms: app_id and/or xmlns. Cases: case_type. Blank means "all".
    app_id = models.CharField(max_length=64, blank=True)
    xmlns = models.CharField(max_length=512, blank=True)
    case_type = models.CharField(max_length=255, blank=True)
    enabled = models.BooleanField(default=True)

    # HQ's own ``indexed_on`` of the newest row stored. Every walk is ordered by it,
    # so everything at or before it is already here: it advances after each committed
    # batch, and a walk that dies half way resumes from it (the checkpoint model of
    # commcare-export, which commcare-sync schedules).
    watermark = models.DateTimeField(null=True, blank=True)
    # False until one walk from the beginning has finished. Until then the next run
    # resumes from the watermark instead of starting over.
    backfill_complete = models.BooleanField(default=False)
    last_full_sync_at = models.DateTimeField(null=True, blank=True)
    last_reconciled_at = models.DateTimeField(null=True, blank=True)
    # A reconcile (a full re-read that learns what HQ deleted) can outlast one job, so it is
    # resumable too: when it began (the stamp every row it sees gets) and how far it has got.
    # Whatever still carries an older stamp when it finishes was not there to be seen.
    reconcile_started_at = models.DateTimeField(null=True, blank=True)
    reconcile_cursor = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    # The lease: set while a run owns the source, refreshed on every batch.
    running_since = models.DateTimeField(null=True, blank=True)

    class Meta:
        app_label = "hqdata"
        constraints = [
            models.UniqueConstraint(
                fields=["project", "kind", "app_id", "xmlns", "case_type"], name="uniq_hqsource_selector"
            ),
            models.CheckConstraint(
                condition=(Q(kind="forms", case_type="") | Q(kind="cases", app_id="", xmlns="")),
                name="hqsource_selector_matches_kind",
            ),
        ]

    def __str__(self) -> str:
        narrow = self.case_type or self.xmlns or self.app_id or "all"
        return f"{self.project} {self.kind}: {narrow}"

    # -- Lease -------------------------------------------------------------

    def claim(self, now=None) -> bool:
        """Take the lease if nobody holds a live one. Atomic: exactly one caller wins."""
        now = now or timezone.now()
        stale = now - timedelta(seconds=LEASE_SECONDS)
        won = (
            HQSource.objects.filter(pk=self.pk)
            .filter(Q(running_since__isnull=True) | Q(running_since__lt=stale))
            .update(running_since=now)
        )
        return won == 1

    def heartbeat(self, now=None) -> None:
        HQSource.objects.filter(pk=self.pk).update(running_since=now or timezone.now())

    def release(self) -> None:
        HQSource.objects.filter(pk=self.pk).update(running_since=None)

    # -- The rows this source's selector covers --------------------------------

    def rows(self, store=None):
        """The stored rows this source's selector covers, in the project's store."""
        from connect_labs.hqdata.stores import store_for

        store = store or store_for(self.project)
        if self.kind == self.KIND_FORMS:
            qs = store.forms(self.project_id)
            if self.app_id:
                qs = qs.filter(app_id=self.app_id)
            if self.xmlns:
                qs = qs.filter(xmlns=self.xmlns)
            return qs
        qs = store.cases(self.project_id)
        if self.case_type:
            qs = qs.filter(case_type=self.case_type)
        return qs


class HQForm(models.Model):
    """A form submission. ``project_id`` is a plain integer, not a foreign key: these rows
    live in the project's STORE, which can be a database the labs database has no
    constraints into (a customer-hosted one), so deleting a project purges them in code
    (``HQProject.purge_rows``)."""

    project_id = models.IntegerField(db_index=True)
    form_id = models.CharField(max_length=255)
    xmlns = models.CharField(max_length=512, blank=True, db_index=True)
    app_id = models.CharField(max_length=255, blank=True, db_index=True)
    build_id = models.CharField(max_length=255, blank=True)
    received_on = models.DateTimeField(null=True, blank=True, db_index=True)
    server_modified_on = models.DateTimeField(null=True, blank=True)
    indexed_on = models.DateTimeField(null=True, blank=True)
    username = models.CharField(max_length=255, blank=True, db_index=True)
    user_id = models.CharField(max_length=255, blank=True)
    archived = models.BooleanField(default=False)
    form_json = models.JSONField(default=dict)
    # Set by a reconcile that did not see the row (a purge HQ never announces).
    deleted_at = models.DateTimeField(null=True, blank=True)
    # Set by the sync, not by the clock at save: a reconcile compares it with the moment the reconcile began.
    synced_at = models.DateTimeField(default=timezone.now)
    # The transaction that last wrote the row (``ChangeNumber``); NULL on rows written before it existed.
    change_seq = models.BigIntegerField(null=True, blank=True, db_default=ChangeNumber())

    class Meta:
        app_label = "hqdata"
        # Named to read sensibly inside a customer's database, where these tables are created.
        db_table = "labs_commcare_form"
        constraints = [models.UniqueConstraint(fields=["project_id", "form_id"], name="uniq_hqform_project_form")]
        indexes = [
            models.Index(fields=["project_id", "received_on"]),
            models.Index(fields=["project_id", "synced_at"], name="hqform_project_synced"),
            change_order_index("hqform_project_change"),
        ]


class HQCase(models.Model):
    """A case. ``project_id`` is a plain integer for the reason on ``HQForm``."""

    project_id = models.IntegerField(db_index=True)
    # HQ case ids are not all UUIDs: 86 characters read live on connect-ace-prod (2026-11-16).
    case_id = models.CharField(max_length=255)
    case_type = models.CharField(max_length=255, blank=True, db_index=True)
    case_name = models.CharField(max_length=1024, blank=True)
    owner_id = models.CharField(max_length=255, blank=True, db_index=True)
    external_id = models.CharField(max_length=255, blank=True)
    closed = models.BooleanField(default=False)
    date_opened = models.DateTimeField(null=True, blank=True)
    last_modified = models.DateTimeField(null=True, blank=True)
    server_last_modified = models.DateTimeField(null=True, blank=True)
    indexed_on = models.DateTimeField(null=True, blank=True)
    properties = models.JSONField(default=dict)
    indices = models.JSONField(default=dict)
    deleted_at = models.DateTimeField(null=True, blank=True)
    # Set by the sync, not by the clock at save: a reconcile compares it with the moment the reconcile began.
    synced_at = models.DateTimeField(default=timezone.now)
    # The transaction that last wrote the row (``ChangeNumber``); NULL on rows written before it existed.
    change_seq = models.BigIntegerField(null=True, blank=True, db_default=ChangeNumber())

    class Meta:
        app_label = "hqdata"
        db_table = "labs_commcare_case"
        constraints = [models.UniqueConstraint(fields=["project_id", "case_id"], name="uniq_hqcase_project_case")]
        indexes = [models.Index(fields=["project_id", "case_type"]), change_order_index("hqcase_project_change")]


class HQSyncRun(models.Model):
    """One attempt to bring a source up to date. The history the project page shows."""

    MODE_DELTA = "delta"
    MODE_FULL = "full"
    MODE_RECONCILE = "reconcile"
    MODE_CHOICES = [(MODE_DELTA, "Delta"), (MODE_FULL, "Full"), (MODE_RECONCILE, "Reconcile")]

    STATUS_RUNNING = "running"
    STATUS_OK = "ok"
    # Stopped at its time budget with everything it read committed; the next run carries on.
    STATUS_PARTIAL = "partial"
    STATUS_ERROR = "error"

    source = models.ForeignKey(HQSource, on_delete=models.CASCADE, related_name="runs")
    mode = models.CharField(max_length=10, choices=MODE_CHOICES)
    status = models.CharField(max_length=10, default=STATUS_RUNNING)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    since = models.DateTimeField(null=True, blank=True, help_text="The watermark this run started from")
    fetched = models.PositiveIntegerField(default=0)
    deleted = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)

    class Meta:
        app_label = "hqdata"
        ordering = ["-started_at"]
        indexes = [models.Index(fields=["source", "-started_at"])]


class HQExternalDatabase(models.Model):
    """The customer-hosted PostgreSQL a project keeps its data in (``HQProject.store == "external"``).

    The connection is stored as its parts, not a URL, so each can be checked on its own (see
    ``external.spec_for``). The password is encrypted at rest and never shown again, logged, put in
    an error or returned by an API. A project's connection cannot be deleted while it is in use.
    """

    SSLMODE_CHOICES = [
        ("verify-full", "Verify the certificate and the host name"),
        ("verify-ca", "Verify the certificate"),
    ]

    project = models.OneToOneField(HQProject, on_delete=models.CASCADE, related_name="external_database")
    host = models.CharField(max_length=253)
    port = models.PositiveIntegerField(default=5432)
    dbname = models.CharField(max_length=63)
    schema = models.CharField(max_length=63, default="labs_commcare")
    username = models.CharField(max_length=63)
    password = EncryptedTextField(blank=True)
    sslmode = models.CharField(max_length=12, choices=SSLMODE_CHOICES, default="verify-full")
    # Set by Dimagi staff, never by the customer: the database sits on a private network labs
    # reaches over a tunnel or a peering (``netguard``).
    allow_private_network = models.BooleanField(default=False)
    verified_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "hqdata"

    def __str__(self) -> str:
        return f"{self.username}@{self.host}/{self.dbname}"

    def __repr__(self) -> str:
        return f"<HQExternalDatabase project={self.project_id} {self.host}:{self.port}/{self.dbname}>"

    def delete(self, *args, **kwargs):
        if HQProject.objects.filter(pk=self.project_id, store=HQProject.STORE_EXTERNAL).exists():
            raise models.ProtectedError("The project is keeping its data in this database.", {self})
        return super().delete(*args, **kwargs)


@receiver(post_delete, sender=HQProject)
def _delete_project_workflow_records(sender, instance, **kwargs):
    """A project's workflows, pipeline definitions and render code (hqdata.workflows) go with it.

    A signal, not ``delete()``: a queryset delete or a cascade skips the method and would orphan them.
    """
    from connect_labs.hqdata.scope import hq_scope_id
    from connect_labs.labs.synthetic.models import LabsLocalRecord

    LabsLocalRecord.objects.filter(opportunity_id=hq_scope_id(instance.pk)).delete()
