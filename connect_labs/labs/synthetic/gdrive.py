"""Minimal Google Drive client for synthetic fixture access.

Uses a service account (env var `LABS_SYNTHETIC_GDRIVE_SA_KEY` — either a
filesystem path to a JSON key file, or the JSON blob itself). The service
account must be shared as **Editor** on the dedicated labs-synthetic parent
folder (which may live inside a Shared Drive).

Operations:
    - list immediate children of a folder (filename -> file ID)
    - download a file's bytes by ID
    - read a file or folder's name by ID
    - create a folder under a parent
    - upload a file into a folder (multipart)
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time

import httpx

logger = logging.getLogger(__name__)

DRIVE_API = "https://www.googleapis.com/drive/v3"
SCOPES = ["https://www.googleapis.com/auth/drive"]
# Read-only callers (workflow pipeline sources) ask the same key for a token that
# cannot write: a bug or misuse on a read path then cannot modify or delete a file.
READONLY_SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
# All requests include supportsAllDrives so the SA can operate on parents
# inside Shared Drives (the common Dimagi case). Safe on My Drive too.
_SHARED_DRIVES = {"supportsAllDrives": "true"}


class DriveAuthError(RuntimeError):
    """Raised when service account credentials cannot be resolved."""


class DriveAPIError(RuntimeError):
    """Raised on Drive HTTP errors."""


def _load_credentials(scopes=None):
    """Return google-auth Credentials, or None if env var is unset/invalid."""
    scopes = scopes or SCOPES
    raw = os.environ.get("LABS_SYNTHETIC_GDRIVE_SA_KEY")
    if not raw:
        return None

    from google.oauth2 import service_account  # local import: heavy + optional

    # Support either a filesystem path or the JSON blob itself.
    if raw.strip().startswith("{"):
        info = json.loads(raw)
        return service_account.Credentials.from_service_account_info(info, scopes=scopes)
    return service_account.Credentials.from_service_account_file(raw, scopes=scopes)


#: The post-upload size check is a read, so transient Drive errors on it are retried.
_VERIFY_ATTEMPTS = 4
_VERIFY_BACKOFF_S = 1.0


def _is_transient(error: httpx.HTTPError) -> bool:
    """A Drive error worth retrying: a 5xx, a 429, or the request never completing."""
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return status >= 500 or status == 429
    return isinstance(error, httpx.TransportError)


class DriveClient:
    # 300s default: a large opp's user_visits.json can be many MB (e.g. a KMC clone
    # with ~11.5k visits), and the multipart upload of that single file exceeds a
    # 30s ceiling. The timeout is a max-wait, not a fixed delay, so small/fast calls
    # (list/create) are unaffected.
    def __init__(self, credentials=None, timeout: float = 300.0):
        self.credentials = credentials or _load_credentials()
        if self.credentials is None:
            raise DriveAuthError("LABS_SYNTHETIC_GDRIVE_SA_KEY not set — cannot construct DriveClient.")
        self._timeout = timeout

    def _timed_get(self, url: str, **kwargs):
        """``httpx.get``, counted against the in-flight request.

        #1300 established WHY this must be counted: Drive reads are made with the
        module-level ``httpx.get``, which takes no ``event_hooks``, so a page making
        22 of them logged ``outbound_calls: 0`` and charged the whole wait to
        ``self_ms`` -- and the runbook reads a dominant ``self_ms`` as "the time is
        in our own Python". The telemetry pointed away from the cause: a wrong
        answer rather than an error.

        It counted itself by hand to fix that. It no longer has to -- #1298 found the
        same blind spot on the OAuth login path and closed it at the source, so
        ``install_httpx_instrumentation`` now hooks httpx's own client constructors
        and the plain call below is counted like any other. Counting here as well
        would report every Drive read twice.
        """
        return httpx.get(url, **kwargs)

    def _bearer(self) -> str:
        # Google-issued SA tokens live for ~1 hour. google-auth's `valid`
        # property is False when the token is missing or within the
        # expiry skew; refresh lazily so a typical multi-op dump doesn't
        # hit the OAuth endpoint on every Drive call.
        if not self.credentials.valid:
            from google.auth.transport.requests import Request

            self.credentials.refresh(Request())
        return self.credentials.token

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._bearer()}"}

    def list_folder(self, folder_id: str) -> dict[str, str]:
        """Return {filename: file_id} for immediate children of `folder_id`."""
        # Defense-in-depth: Drive IDs only ever use this charset, so a stray quote
        # can't break out of the `q` clause below into arbitrary Drive query operators.
        if not re.fullmatch(r"[A-Za-z0-9_-]+", folder_id or ""):
            raise DriveAPIError(f"list_folder: invalid folder_id {folder_id!r}")
        params = {
            "q": f"'{folder_id}' in parents and trashed = false",
            "fields": "files(id,name)",
            "pageSize": 1000,
            "includeItemsFromAllDrives": "true",
            "corpora": "allDrives",
            **_SHARED_DRIVES,
        }
        try:
            resp = self._timed_get(
                f"{DRIVE_API}/files",
                headers=self._headers(),
                params=params,
                timeout=self._timeout,
            )
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise DriveAPIError(f"list_folder({folder_id}) failed: {e}") from e

        files = resp.json().get("files", [])
        return {f["name"]: f["id"] for f in files}

    def download_file(self, file_id: str) -> bytes:
        """Return the raw bytes of a Drive file."""
        try:
            resp = self._timed_get(
                f"{DRIVE_API}/files/{file_id}",
                headers=self._headers(),
                params={"alt": "media", **_SHARED_DRIVES},
                timeout=self._timeout,
            )
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise DriveAPIError(f"download_file({file_id}) failed: {e}") from e

        return resp.content

    def list_folder_files(self, folder_id: str) -> list[dict]:
        """Return metadata dicts (id, name, mimeType, size, modifiedTime, md5Checksum) for the
        immediate, non-folder children of `folder_id`, following pagination."""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", folder_id or ""):
            raise DriveAPIError(f"list_folder_files: invalid folder_id {folder_id!r}")
        params = {
            "q": f"'{folder_id}' in parents and trashed = false and mimeType != 'application/vnd.google-apps.folder'",
            "fields": "nextPageToken,files(id,name,mimeType,size,modifiedTime,md5Checksum)",
            "pageSize": 1000,
            "includeItemsFromAllDrives": "true",
            "corpora": "allDrives",
            **_SHARED_DRIVES,
        }
        files: list[dict] = []
        while True:
            try:
                resp = self._timed_get(
                    f"{DRIVE_API}/files", headers=self._headers(), params=params, timeout=self._timeout
                )
                resp.raise_for_status()
            except httpx.HTTPError as e:
                raise DriveAPIError(f"list_folder_files({folder_id}) failed: {e}") from e
            body = resp.json()
            files.extend(body.get("files", []))
            token = body.get("nextPageToken")
            if not token:
                return files
            params = {**params, "pageToken": token}

    def get_metadata(self, file_id: str) -> dict:
        """Return id, name, mimeType, size, modifiedTime and md5Checksum (binary files only) for one file."""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id or ""):
            raise DriveAPIError(f"get_metadata: invalid file_id {file_id!r}")
        try:
            resp = self._timed_get(
                f"{DRIVE_API}/files/{file_id}",
                headers=self._headers(),
                params={"fields": "id,name,mimeType,size,modifiedTime,md5Checksum", **_SHARED_DRIVES},
                timeout=self._timeout,
            )
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise DriveAPIError(f"get_metadata({file_id}) failed: {e}") from e
        return resp.json()

    def get_parents(self, file_id: str) -> list[str]:
        """Return the ids of a file or folder's parents (a Shared Drive's top level
        reports the drive id; a file in no folder the caller can see reports [])."""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id or ""):
            raise DriveAPIError(f"get_parents: invalid file_id {file_id!r}")
        try:
            resp = self._timed_get(
                f"{DRIVE_API}/files/{file_id}",
                headers=self._headers(),
                params={"fields": "parents", **_SHARED_DRIVES},
                timeout=self._timeout,
            )
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise DriveAPIError(f"get_parents({file_id}) failed: {e}") from e
        return resp.json().get("parents") or []

    def export_file(self, file_id: str, mime_type: str) -> bytes:
        """Export a Google-native file (e.g. a Sheet) as `mime_type`."""
        try:
            resp = self._timed_get(
                f"{DRIVE_API}/files/{file_id}/export",
                headers=self._headers(),
                params={"mimeType": mime_type},
                timeout=self._timeout,
            )
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise DriveAPIError(f"export_file({file_id}) failed: {e}") from e
        return resp.content

    def get_name(self, file_id: str) -> str:
        """Return the name of a Drive file or folder."""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id or ""):
            raise DriveAPIError(f"get_name: invalid file_id {file_id!r}")
        try:
            resp = self._timed_get(
                f"{DRIVE_API}/files/{file_id}",
                headers=self._headers(),
                params={"fields": "name", **_SHARED_DRIVES},
                timeout=self._timeout,
            )
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise DriveAPIError(f"get_name({file_id}) failed: {e}") from e
        return resp.json()["name"]

    def create_folder(self, name: str, parent_id: str) -> str:
        """Create a folder inside `parent_id`; return the new folder ID."""
        payload = {
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent_id],
        }
        try:
            resp = httpx.post(
                f"{DRIVE_API}/files",
                headers={**self._headers(), "Content-Type": "application/json"},
                params=_SHARED_DRIVES,
                json=payload,
                timeout=self._timeout,
            )
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise DriveAPIError(f"create_folder({name}, parent={parent_id}) failed: {e}") from e
        return resp.json()["id"]

    def update_file(self, file_id: str, content: bytes) -> None:
        """Replace the bytes of an existing file IN PLACE (same id, same name, same folder).

        For hand-edits to a fixture: a second ``upload_file`` would leave two files of one
        name in the folder, and ``list_folder`` keeps whichever it lists last. The stored
        size is checked afterwards, as ``upload_file`` does.
        """
        try:
            resp = httpx.patch(
                f"https://www.googleapis.com/upload/drive/v3/files/{file_id}",
                headers={**self._headers(), "Content-Type": "application/json"},
                params={"uploadType": "media", **_SHARED_DRIVES},
                content=content,
                timeout=self._timeout,
            )
            resp.raise_for_status()
            meta = httpx.get(
                f"{DRIVE_API}/files/{file_id}",
                headers=self._headers(),
                params={"fields": "size", **_SHARED_DRIVES},
                timeout=self._timeout,
            )
            meta.raise_for_status()
        except httpx.HTTPError as e:
            raise DriveAPIError(f"update_file({file_id}) failed: {e}") from e
        stored = int(meta.json().get("size", 0))
        if stored != len(content):
            raise DriveAPIError(f"update_file({file_id}) stored {stored} bytes, sent {len(content)}")

    def upload_file(self, folder_id: str, filename: str, content: bytes) -> str:
        """Upload `content` as `filename` into `folder_id`; return the new file ID."""
        metadata = {"name": filename, "parents": [folder_id]}
        boundary = "----labs-synthetic-" + secrets.token_hex(8)
        body = (
            (
                f"--{boundary}\r\n"
                f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
                f"{json.dumps(metadata)}\r\n"
                f"--{boundary}\r\n"
                f"Content-Type: application/json\r\n\r\n"
            ).encode()
            + content
            + f"\r\n--{boundary}--".encode()
        )

        try:
            resp = httpx.post(
                "https://www.googleapis.com/upload/drive/v3/files",
                headers={**self._headers(), "Content-Type": f"multipart/related; boundary={boundary}"},
                params={"uploadType": "multipart", **_SHARED_DRIVES},
                content=body,
                timeout=self._timeout,
            )
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise DriveAPIError(f"upload_file({filename}) failed: {e}") from e
        file_id = resp.json()["id"]

        # Verify the stored size matches what we sent. Drive occasionally
        # returns 200 with a valid file_id but stores 0 bytes (seen in
        # practice during the opp-1237 demo dump on 2026-04-21). A silent
        # 0-byte file shows up later as empty fixture data and fails
        # obscurely; fail loudly here instead.
        #
        # The verify is a read, so a transient Drive error on it is retried: the file is
        # already stored, and one Google 500 here used to throw the whole clone away
        # ("No clone was made", opp 2230, 2026-12-05 00:36 UTC). The upload itself is
        # NOT retried -- repeating a multipart POST would leave a duplicate file.
        meta = None
        for attempt in range(_VERIFY_ATTEMPTS):
            try:
                meta = httpx.get(
                    f"{DRIVE_API}/files/{file_id}",
                    headers=self._headers(),
                    params={"fields": "size", **_SHARED_DRIVES},
                    timeout=self._timeout,
                )
                meta.raise_for_status()
                break
            except httpx.HTTPError as e:
                if attempt + 1 < _VERIFY_ATTEMPTS and _is_transient(e):
                    logger.warning(
                        "upload_file(%s) size verify attempt %d failed, retrying: %s", filename, attempt + 1, e
                    )
                    time.sleep(_VERIFY_BACKOFF_S * (2**attempt))
                    continue
                raise DriveAPIError(f"upload_file({filename}) size verify failed: {e}") from e
        stored = int(meta.json().get("size", 0))
        expected = len(content)
        if stored != expected:
            raise DriveAPIError(
                f"upload_file({filename}) stored size mismatch: "
                f"expected {expected} bytes, Drive stored {stored}. file_id={file_id}"
            )
        return file_id
