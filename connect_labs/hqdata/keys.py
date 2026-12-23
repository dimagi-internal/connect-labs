"""A project's own CommCare API key: checked with CommCare, then kept for that project's syncs."""

from __future__ import annotations

import re

import httpx
from django.utils import timezone

from connect_labs.audit_trail.models import Action
from connect_labs.hqdata.audit import project_event
from connect_labs.hqdata.identity import hq_base_url
from connect_labs.hqdata.jobs import cancel_syncs
from connect_labs.hqdata.models import HQProject, HQProjectKey
from connect_labs.hqdata.projects import Refused

# Also what keeps a pasted value from reaching a header as anything but one key.
KEY_RE = re.compile(r"^[A-Za-z0-9_\-]{20,128}$")
USERNAME_RE = re.compile(r"^[!-9;-~]{3,255}$")  # printable ASCII without the colon that ends it in the header
_READS = (("forms", "form/v1/"), ("cases", "case/v2/"))


def check_key(domain: str, hq_username: str, api_key: str) -> None:
    """Ask CommCare to read one form and one case with the key. Raises ``Refused`` with what to do about it."""
    headers = {"Authorization": f"ApiKey {hq_username}:{api_key}"}
    for what, path in _READS:
        try:
            resp = httpx.get(
                f"{hq_base_url()}/a/{domain}/api/{path}", params={"limit": 1}, headers=headers, timeout=20.0
            )
        except httpx.RequestError as exc:
            raise Refused("Labs could not reach CommCare to check the key. Nothing was saved. Try again.") from exc
        if resp.status_code == 401:
            raise Refused(
                f"CommCare did not accept that username and key for {domain}. Check both, and that the key is not "
                "expired or limited to another project. Nothing was saved."
            )
        if resp.status_code in (403, 404):
            raise Refused(
                f"CommCare knows the key, but its account may not read {what} in {domain}. The account's role there "
                "needs Edit Data and Access APIs. Nothing was saved."
            )
        if resp.status_code != 200:
            raise Refused(
                f"CommCare answered HTTP {resp.status_code}, so the key was not checked or saved. Try again."
            )


def save_key(project: HQProject, user, *, hq_username: str = "", api_key: str = "", same_as: str = "") -> None:
    """Keep a key for ``project``'s syncs, once CommCare has let it read the project.

    ``same_as`` names another project whose key this person added, to use that key here too. It is copied:
    the two projects stay independent.
    """
    if same_as:
        other = reusable_keys(user, project).filter(project_id=int(same_as) if same_as.isdigit() else None).first()
        if other is None:
            raise Refused("You have no key on that project to use here.")
        hq_username, api_key = other.hq_username, other.api_key
    hq_username, api_key = hq_username.strip(), api_key.strip()
    if not USERNAME_RE.match(hq_username):
        raise Refused("Enter the CommCare username (an email address) the key belongs to.")
    if not KEY_RE.match(api_key):
        raise Refused("That does not look like a CommCare API key. Copy the whole key from CommCare.")
    check_key(project.domain, hq_username, api_key)
    HQProjectKey.objects.update_or_create(
        project=project,
        defaults={"hq_username": hq_username, "api_key": api_key, "added_by": user, "added_at": timezone.now()},
    )
    updates: dict = {"sync_owner": user}
    if project.status == HQProject.STATUS_NEEDS_REAUTH:
        updates.update(status=HQProject.STATUS_ACTIVE, last_error="")
    HQProject.objects.filter(pk=project.pk).update(**updates)
    project_event(Action.UPDATE, project.pk, user=user, kind="api_key", metadata={"change": "saved"})
    project.refresh_from_db()


def remove_key(project: HQProject, user) -> bool:
    """Forget the project's key and turn its schedule off. False when there was none."""
    removed, _ = HQProjectKey.objects.filter(project=project).delete()
    if not removed:
        return False
    updates: dict = {"storage_mode": HQProject.STORAGE_LIVE}
    if project.status == HQProject.STATUS_NEEDS_REAUTH:
        updates.update(status=HQProject.STATUS_ACTIVE, last_error="")
    HQProject.objects.filter(pk=project.pk).update(**updates)
    cancel_syncs(project.pk)  # a running one holds the key in memory
    project_event(Action.UPDATE, project.pk, user=user, kind="api_key", metadata={"change": "removed"})
    project.refresh_from_db()
    return True


def reusable_keys(user, project: HQProject):
    """The keys this person added to other projects on the same CommCare server."""
    return (
        HQProjectKey.objects.filter(added_by=user, project__hq_host=project.hq_host)
        .exclude(project=project)
        .select_related("project")
        .order_by("project__domain")
    )
