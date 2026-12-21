"""Targeting: where an organisation says it could run a programme, area by area, and how sure it is.

A **targeting submission** is one statement by one organisation about one
programme (CHC, MBW, KC, ...): a list of admin areas, each with a **grade** from a
vocabulary (`targeting.vocabulary`: "currently working", "confident", "not
confident", "unsafe", ...), an optional note and optional evidence (population,
access, workforce). It records where it came from: an EOI answer, a follow-up
form, a call response, a conversation, a geography link.

Submissions are never edited. A later submission for the same organisation and
programme **supersedes** the one before it (`supersedes`), so the history of what
an organisation said, and when, is kept; the **current view** for an organisation
and programme is its newest submission that nothing supersedes.

An organisation's service areas (`OrgServiceAreas`, read by the directory, the
response form and `org_service_areas_get`) are derived from the current views:
the areas whose grade says the organisation works there. See `targeting.py`.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from connect_labs.labs.models import LabsOrg

SOURCE_EOI = "eoi_response"
SOURCE_FOLLOWUP = "followup_form"
SOURCE_CALL = "call_response"
SOURCE_CONVERSATION = "conversation"
SOURCE_LINK = "geography_link"
SOURCE_SERVICE_AREAS = "service_areas"
SOURCES = (
    (SOURCE_EOI, "An answer to an expression of interest"),
    (SOURCE_FOLLOWUP, "A follow-up form"),
    (SOURCE_CALL, "A response to a call"),
    (SOURCE_CONVERSATION, "A conversation, entered by the person who had it"),
    (SOURCE_LINK, "A geography link"),
    # The plain "where do you work" list (set on the map, or before targeting existed).
    (SOURCE_SERVICE_AREAS, "Where the organisation works (service areas)"),
)

#: The programme of a submission that names none: where the organisation works, whatever it runs.
ANY_PROGRAMME = ""


class TargetingSubmission(models.Model):
    """One organisation's graded areas for one programme, as said once."""

    org = models.ForeignKey(LabsOrg, on_delete=models.CASCADE, related_name="targeting_submissions")
    # A programme key from the vocabulary ("chc", "mbw", "kc"...); "" for no programme in particular.
    programme = models.CharField(max_length=40, blank=True, default=ANY_PROGRAMME, db_index=True)
    source = models.CharField(max_length=20, choices=SOURCES)

    # What it answers, when it answers something.
    solicitation = models.ForeignKey(
        "solicitations.Solicitation",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="targeting_submissions",
    )
    response = models.ForeignKey(
        "solicitations.SolicitationResponse",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="targeting_submissions",
    )
    link = models.ForeignKey(
        "solicitations.GeographyLink",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="targeting_submissions",
    )

    # Who said it (a name when they did not sign in: a link holder, a person in a conversation)
    # and who entered it, when that is someone else.
    submitted_by_name = models.CharField(max_length=200, blank=True, default="")
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # When it was said; `created_at` is when labs recorded it.
    submitted_at = models.DateTimeField(default=timezone.now, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)

    # The submission this one replaces as the current view (same org and programme).
    supersedes = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="superseded_by"
    )
    note = models.TextField(blank=True, default="")
    # How easy each place is to reach, as said with it (`reach.clean`); plain service-area submissions only.
    reach = models.JSONField(default=list, db_default=[], blank=True)
    # Invented for a demonstration or a simulation: never feeds an organisation's service areas.
    synthetic = models.BooleanField(default=False)

    class Meta:
        ordering = ["-submitted_at", "-id"]
        indexes = [models.Index(fields=["org", "programme", "-submitted_at"], name="targeting_org_prog_idx")]

    def __str__(self) -> str:
        return f"targeting {self.programme or 'any programme'} of {self.org.name} ({self.submitted_at:%Y-%m-%d})"

    @property
    def is_current(self) -> bool:
        return not TargetingSubmission.objects.filter(supersedes=self).exists()


class TargetingArea(models.Model):
    """One area of a submission and its grade."""

    submission = models.ForeignKey(TargetingSubmission, on_delete=models.CASCADE, related_name="areas")
    # The stored area, as `service_areas.normalise` gives it (descriptor + simplified outline).
    area = models.JSONField()
    key = models.CharField(max_length=300, db_index=True)
    name = models.CharField(max_length=300)
    level = models.PositiveSmallIntegerField()
    country = models.CharField(max_length=3, db_index=True)
    grade = models.CharField(max_length=40)
    note = models.TextField(blank=True, default="")
    # What backs the grade, as given: {"population": 52000, "access": "road, dry season only", ...}.
    evidence = models.JSONField(default=dict, blank=True)
    # Copied unchanged from the submission this one superseded (`carry_forward`), not said again.
    carried = models.BooleanField(default=False)

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["submission", "key"], name="targeting_area_once")]

    def __str__(self) -> str:
        return f"{self.name}: {self.grade}"
