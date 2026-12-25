"""Compose engine output with the GDrive uploader and SyntheticOpportunity registry."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

from django.conf import settings
from django.utils import timezone

from connect_labs.labs.synthetic.invalidation import invalidate_synthetic_caches
from connect_labs.labs.synthetic.models import SyntheticOpportunity
from connect_labs.labs.synthetic.provenance import mark_generated
from connect_labs.labs.synthetic.visit_count import resync_visit_count

_FILES = (
    ("opportunity", "opportunity.json"),
    ("user_visits", "user_visits.json"),
    ("user_data", "user_data.json"),
    ("completed_works", "completed_works.json"),
    ("completed_module", "completed_module.json"),
)


class _Drive(Protocol):
    def create_folder(self, name: str, parent_id: str) -> str: ...

    def upload_file(self, folder_id: str, filename: str, content: bytes) -> str: ...


@dataclass(frozen=True)
class UploadResult:
    folder_id: str
    folder_url: str
    record_counts: dict[str, int]


def _folder_url(folder_id: str) -> str:
    """Build the human-openable Drive URL for a folder ID.

    The Drive API doesn't return webViewLink unless requested in the create
    response, but the URL pattern is stable and works for both My Drive and
    shared drives, so we just synthesize it.
    """
    return f"https://drive.google.com/drive/folders/{folder_id}"


# Every folder the generator writes is named this way, and nothing else is: a dump of
# real exports is ``opp-<id>-<timestamp>`` with no suffix (dump.py). The
# ``synthetic_mark_generated`` backfill relies on the difference, so the pattern and
# the name are defined side by side.
GENERATED_FOLDER_NAME_RE = re.compile(r"^opp-\d+-\d{8}-\d{6}-generated$")


def generated_folder_name(opportunity_id: int) -> str:
    return f"opp-{opportunity_id}-{timezone.now():%Y%m%d-%H%M%S}-generated"


def copy_generated_folder(drive, source_folder_id: str, opportunity_id: int) -> str:
    """A new folder for ``opportunity_id`` holding every file of a generated one; the source is only read."""
    parent_id = getattr(settings, "LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID", "")
    if not parent_id:
        raise RuntimeError("LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID is not set.")
    files = drive.list_folder(source_folder_id)
    folder_id = drive.create_folder(generated_folder_name(opportunity_id), parent_id=parent_id)
    for name, file_id in sorted(files.items()):
        drive.upload_file(folder_id, name, drive.download_file(file_id))
    return folder_id


def upload_fixtures(*, drive: _Drive, opportunity_id: int, fixtures: dict[str, Any]) -> UploadResult:
    parent_id = getattr(settings, "LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID", "")
    if not parent_id:
        raise RuntimeError("LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID is not set.")

    folder_name = generated_folder_name(opportunity_id)
    folder_id = drive.create_folder(folder_name, parent_id=parent_id)

    counts: dict[str, int] = {}
    for key, filename in _FILES:
        payload = fixtures[key]
        drive.upload_file(folder_id, filename, json.dumps(payload).encode())
        counts[key] = len(payload) if isinstance(payload, list) else 1

    app_structure = fixtures.get("app_structure")
    if app_structure:
        drive.upload_file(folder_id, "app_structure.json", json.dumps(app_structure).encode())
        counts["app_structure"] = 1

    return UploadResult(folder_id=folder_id, folder_url=_folder_url(folder_id), record_counts=counts)


def upload_and_register(
    *,
    drive: _Drive,
    opportunity_id: int,
    opportunity_name: str,
    fixtures: dict[str, Any],
    replays_real_cases: bool = False,
) -> UploadResult:
    result = upload_fixtures(drive=drive, opportunity_id=opportunity_id, fixtures=fixtures)
    existing = SyntheticOpportunity.objects.filter(opportunity_id=opportunity_id).first()
    previous_folder_id = existing.gdrive_folder_id if existing else None
    row, _created = SyntheticOpportunity.objects.update_or_create(
        opportunity_id=opportunity_id,
        defaults={
            "label": opportunity_name,
            "gdrive_folder_id": result.folder_id,
            "enabled": True,
        },
    )
    # We just replaced the fixture bytes, so every cache derived from them is
    # stale — including the analysis rows, which are keyed on config_hash and so
    # survive even a brand-new pipeline (#1034).
    # The generator wrote this folder, so the opp's data is generated -- unless the
    # manifest replays real cases (mirror mode), which is a near-copy of real data.
    # Then the mark is cleared, so a regeneration cannot keep an earlier one.
    if replays_real_cases:
        SyntheticOpportunity.objects.filter(opportunity_id=opportunity_id).update(generated_folder_id=None)
    else:
        mark_generated(opportunity_id, result.folder_id)
    invalidate_synthetic_caches(opportunity_id)
    # And the count on the row describes whatever was there before (#1197).
    resync_visit_count(row, previous_folder_id=previous_folder_id)
    return result
