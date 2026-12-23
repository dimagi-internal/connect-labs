"""Where an organisation works, and the links that let someone say so without a login.

**Service areas** are the admin areas an organisation says it works in, stored the
same way a response's areas are (`service_areas.normalise`: a descriptor plus a
simplified outline). They live in their own table, keyed by the organisation and
not on the directory's `OrgProfile`: the directory import deletes the profile of an
organisation that leaves the sheet, and an organisation that picked its areas
through a link need not be in the sheet at all.

**A geography link** lets one person set one thing -- an organisation's service
areas, or the area limits of one call -- without signing in. Like a Supply update
link (`supply_chain/update_links`) only a keyed hash of its token is stored: the
raw token is shown once, to whoever issued it. A link expires, can be revoked, and
keeps a row per save so a misused link leaves a list of what it changed.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from connect_labs.labs.models import LabsOrg

KIND_ORG = "org"
KIND_CALL = "call"
KINDS = (
    (KIND_ORG, "An organisation's service areas"),
    (KIND_CALL, "A call's area limits"),
)


class OrgServiceAreas(models.Model):
    """The admin areas one organisation says it works in."""

    org = models.OneToOneField(LabsOrg, on_delete=models.CASCADE, related_name="service_areas_record")
    # Resolved areas (`service_areas.normalise`), each with a simplified outline.
    areas = models.JSONField(default=list, blank=True)
    # How easy each place is to reach (`reach.clean`): the current plain submission's.
    reach = models.JSONField(default=list, db_default=[], blank=True)
    updated_at = models.DateTimeField(default=timezone.now)
    # Who saved them: a signed-in person, or the link they came through (never both).
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    updated_via = models.ForeignKey(
        "solicitations.GeographyLink", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name = "organisation service areas"
        verbose_name_plural = "organisation service areas"

    def __str__(self) -> str:
        return f"service areas of {self.org.name}"


class GeographyLink(models.Model):
    """A private link that sets an organisation's service areas, or one call's area limits."""

    kind = models.CharField(max_length=8, choices=KINDS)
    # The organisation the link is for: the one whose areas it sets, or the call's owner.
    org = models.ForeignKey(LabsOrg, on_delete=models.CASCADE, related_name="geography_links")
    solicitation = models.ForeignKey(
        "solicitations.Solicitation", null=True, blank=True, on_delete=models.CASCADE, related_name="geography_links"
    )
    label = models.CharField(max_length=255, blank=True, default="")
    # An org link that asks for graded areas per programme (`targeting`), not a plain list.
    # `programme` fixes the programme; blank lets the person choose one on the page.
    targeting = models.BooleanField(default=False)
    programme = models.CharField(max_length=40, blank=True, default="")
    # The call a targeting link asks for (`solicitation` is the call whose limits a call link SETS).
    # What is saved is an answer to that call, and the page shows the call's need map.
    answers = models.ForeignKey(
        "solicitations.Solicitation", null=True, blank=True, on_delete=models.CASCADE, related_name="answer_links"
    )
    # What is saved through it is invented, for a simulation: kept on the simulated chain.
    synthetic = models.BooleanField(default=False, db_default=False)

    token_hash = models.CharField(max_length=64, unique=True)
    # The first characters of the raw token, so two links can be told apart on a list.
    token_hint = models.CharField(max_length=8, blank=True, default="")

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
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind=KIND_ORG, solicitation__isnull=True)
                | models.Q(kind=KIND_CALL, solicitation__isnull=False),
                name="geography_link_kind_matches_target",
            ),
            models.CheckConstraint(
                condition=models.Q(targeting=False) | models.Q(kind=KIND_ORG),
                name="geography_link_targeting_is_org",
            ),
            models.CheckConstraint(
                condition=models.Q(targeting=True) | models.Q(answers__isnull=True, synthetic=False),
                name="geography_link_answers_is_targeting",
            ),
        ]

    def __str__(self) -> str:
        return self.label or f"geography link {self.pk}"

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    @property
    def is_expired(self) -> bool:
        return self.expires_at <= timezone.now()

    @property
    def is_usable(self) -> bool:
        return not self.is_revoked and not self.is_expired

    @property
    def state(self) -> str:
        if self.is_revoked:
            return "revoked"
        if self.is_expired:
            return "expired"
        return "active"

    @property
    def target_name(self) -> str:
        if self.kind == KIND_CALL and self.solicitation_id:
            return self.solicitation.title
        return self.org.name


class GeographyLinkSave(models.Model):
    """One save made through a link: when, and what it set."""

    link = models.ForeignKey(GeographyLink, on_delete=models.CASCADE, related_name="saves")
    saved_at = models.DateTimeField(default=timezone.now, db_index=True)
    area_count = models.PositiveIntegerField(default=0)
    # The areas as one line each ("Bay (Level 1)"), as they were saved.
    summary = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-saved_at", "-id"]
