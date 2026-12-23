"""Read a project through the CommCare HQ API, with the project's own API key."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime

from connect_labs.hqdata.backends.base import BackendUnavailable
from connect_labs.hqdata.models import HQProject, HQProjectKey, HQSource
from connect_labs.hqdata.records import CaseRecord, FormRecord
from connect_labs.labs.integrations.commcare.api_client import CommCareDataAccess


def _hq_timestamp(moment: datetime) -> str:
    """Naive UTC, to the microsecond: what commcare-export sends HQ as ``indexed_on_start``."""
    from datetime import timezone as dt_timezone

    return moment.astimezone(dt_timezone.utc).replace(tzinfo=None).isoformat()


class ProjectKeyAccess(CommCareDataAccess):
    """Reads one project with that project's CommCare API key."""

    auth_scheme = "ApiKey"

    def __init__(self, domain: str, hq_username: str, api_key: str):
        super().__init__(None, domain, cchq_access_token=f"{hq_username}:{api_key}")

    def _refresh_token(self) -> bool:
        return False  # a key does not refresh: a refusal stands


class HQApiBackend:
    def __init__(self, access: CommCareDataAccess):
        self.access = access

    @classmethod
    def for_project(cls, project: HQProject) -> HQApiBackend:
        """A backend that reads with the project's own API key. Raises BackendUnavailable without one.

        Never falls back to anyone's CommCare sign-in: that is for what a signed-in person is doing now,
        not for copying a project into labs unattended.
        """
        key = HQProjectKey.objects.filter(project=project).first()
        if key is None:
            raise BackendUnavailable("This project has no CommCare API key, so labs cannot sync it.")
        return cls(ProjectKeyAccess(project.domain, key.hq_username, key.api_key))

    def iter_records(self, source: HQSource, since: datetime | None) -> Iterator[FormRecord | CaseRecord]:
        start = _hq_timestamp(since) if since else None
        if source.kind == HQSource.KIND_FORMS:
            for obj in self.access.iter_forms_since(start, xmlns=source.xmlns or None, app_id=source.app_id or None):
                yield FormRecord.from_hq(obj)
        else:
            for obj in self.access.iter_cases_since(start, case_type=source.case_type or None):
                yield CaseRecord.from_hq(obj)
