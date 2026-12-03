"""An app's multimedia (question images, audio and video; menu icons) for the form player.

Formplayer reports media as the app's own ``jr://`` paths — ``caption_image``, ``caption_audio``,
``caption_video`` and ``help_*`` on a question, ``imageUri`` / ``audioUri`` on a menu command, and
``![..](jr://file/...)`` inside ``caption_markdown`` — exactly as written in the form. HQ Web Apps
turns a path into a URL with the app document's ``multimedia_map`` (``cloudcare/js/formplayer/app.js``
``resourceMap``: ``/hq/multimedia/file/<media_type>/<multimedia_id>/<name>``). Labs has no HQ web
session to read that document with, so it reads the same map from the build a phone installs:

* ``GET <hq>/a/<domain>/apps/download/<build_id>/media_suite.xml`` — no auth, like the media profile
  `formplayer.resolve_build_id` reads. Each ``<resource>`` has a local location
  (``./commcare/image/x.png``, i.e. ``jr://file/commcare/image/x.png``) and a remote one
  (``https://<hq>/hq/multimedia/file/CommCareImage/<id>/x.png``).
* ``GET <hq>/hq/multimedia/file/<type>/<id>/<name>`` — public on HQ (no auth) and immutable: the
  id names one stored file. HQ itself sends ``Cache-Control: max-age=31536000``.

The browser asks labs (``api.MediaView``) for a ``jr://`` path of the worker's opportunity and app;
labs resolves the build (`formplayer.target_for`), looks the path up in that build's map, and sends
the file from the same HQ server — same origin for the player, a type labs chose from the file
extension (never HQ's header), a size limit, and no credential anywhere: neither request carries one.
"""

from __future__ import annotations

import logging
import posixpath
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

import httpx
from django.conf import settings

from . import cache as lcache
from . import http
from .errors import HQError, InvalidInput

logger = logging.getLogger(__name__)

#: A build's media suite larger than this is refused (a few hundred entries are ~100 KB).
MAX_SUITE_BYTES = 4 * 1024 * 1024
#: The largest media file labs relays (`CONNECT_WEB_MEDIA_PROXY_MAX_BYTES` can lower or raise it).
DEFAULT_MAX_MEDIA_BYTES = 16 * 1024 * 1024
#: A build's media never changes; keep its map a day (shared by every worker).
MEDIA_MAP_TTL = 24 * 3600
#: How long the browser keeps a file before asking again (then a 304 on the same ETag). Short: the
#: URL names a path, not a build, so a new release replacing the file shows within minutes.
BROWSER_MAX_AGE = 10 * 60
MEDIA_BUDGET_SECONDS = 30.0

MEDIA_TYPES = ("CommCareImage", "CommCareAudio", "CommCareVideo")

#: Content types by extension, per HQ media type. Anything else is refused.
CONTENT_TYPES = {
    "CommCareImage": {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "gif": "image/gif",
        "webp": "image/webp",
        "bmp": "image/bmp",
        "svg": "image/svg+xml",
    },
    "CommCareAudio": {
        "mp3": "audio/mpeg",
        "m4a": "audio/mp4",
        "aac": "audio/aac",
        "ogg": "audio/ogg",
        "oga": "audio/ogg",
        "wav": "audio/wav",
        "amr": "audio/amr",
        "3gp": "audio/3gpp",
    },
    "CommCareVideo": {
        "mp4": "video/mp4",
        "m4v": "video/mp4",
        "webm": "video/webm",
        "3gp": "video/3gpp",
        "mov": "video/quicktime",
        "ogv": "video/ogg",
    },
}

#: A ``jr://`` path as the player sends it: ``jr://file/`` and a relative path with no ``..``.
JR_PATH_RE = re.compile(r"^jr://file/(?!/)[^\x00-\x1f\\?#]{1,500}$")
_REMOTE_PATH_RE = re.compile(
    r"^/hq/multimedia/file/(CommCare(?:Image|Audio|Video))/([A-Za-z0-9-]{8,64})/([^/]{1,255})$"
)


@dataclass(frozen=True)
class MediaFile:
    media_type: str
    doc_id: str
    name: str

    @property
    def extension(self) -> str:
        return self.name.rsplit(".", 1)[-1].lower() if "." in self.name else ""

    @property
    def content_type(self) -> str | None:
        return CONTENT_TYPES.get(self.media_type, {}).get(self.extension)

    @property
    def etag(self) -> str:
        return f'"{self.doc_id}"'


def max_media_bytes() -> int:
    return int(getattr(settings, "CONNECT_WEB_MEDIA_PROXY_MAX_BYTES", DEFAULT_MAX_MEDIA_BYTES))


def clean_jr_path(value) -> str:
    """The ``jr://file/...`` path the player asked for, normalised, or `InvalidInput`."""
    if not isinstance(value, str):
        raise InvalidInput("Which media file?")
    value = value.strip()
    if not JR_PATH_RE.match(value):
        raise InvalidInput("That isn't a media path of this app.")
    rel = posixpath.normpath(value[len("jr://file/") :])
    if rel.startswith("..") or rel.startswith("/") or rel == ".":
        raise InvalidInput("That isn't a media path of this app.")
    return "jr://file/" + rel


# ---------------------------------------------------------------------------
# The build's media map (media_suite.xml)
# ---------------------------------------------------------------------------


def _local_tag(element) -> str:
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def parse_media_suite(content: bytes, hq_host: str) -> dict[str, tuple[str, str, str]]:
    """``{jr path: (media_type, doc_id, name)}`` from a build's ``media_suite.xml``.

    Only a remote location on `hq_host` under ``/hq/multimedia/file/`` is kept, so a map can never
    point labs at another server. A document with a DTD is refused (no entity expansion).
    """
    if not content or len(content) > MAX_SUITE_BYTES:
        return {}
    if b"<!DOCTYPE" in content[:4096].upper() or b"<!ENTITY" in content.upper():
        return {}
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return {}
    out: dict[str, tuple[str, str, str]] = {}
    for media in root.iter():
        if _local_tag(media) != "media":
            continue
        base = (media.get("path") or "").strip()
        for resource in media:
            if _local_tag(resource) != "resource":
                continue
            local = remote = None
            for location in resource:
                if _local_tag(location) != "location":
                    continue
                text = (location.text or "").strip()
                if location.get("authority") == "local":
                    local = text
                elif location.get("authority") == "remote":
                    remote = text
            if not remote:
                continue
            parts = urlsplit(remote)
            match = _REMOTE_PATH_RE.match(parts.path)
            if parts.scheme != "https" or parts.netloc.lower() != hq_host.lower() or not match:
                continue
            media_type, doc_id, name = match.group(1), match.group(2), unquote(match.group(3))
            if local:
                rel = local[2:] if local.startswith("./") else local
            else:
                # ``<media path="../../commcare/image">`` + the file's name.
                rel = posixpath.join(re.sub(r"^(\.\./)+", "", base), name)
            rel = posixpath.normpath(rel)
            if rel.startswith(".."):
                continue
            out["jr://file/" + rel] = (media_type, doc_id, name)
    return out


def _map_key(host: str, domain: str, build_id: str) -> str:
    return f"{lcache.PREFIX}:media:{host}:{domain}:{build_id}"


def media_map(hq_base: str, domain: str, build_id: str) -> dict[str, tuple[str, str, str]]:
    """The build's media map, cached a day per (HQ, domain, build) — a build never changes."""
    host = urlsplit(hq_base).netloc
    key = _map_key(host, domain, build_id)
    cached = lcache._get(key)
    if isinstance(cached, dict):
        return cached
    url = f"{hq_base.rstrip('/')}/a/{quote(domain, safe='')}/apps/download/{quote(build_id, safe='')}/media_suite.xml"
    try:
        content = _get_bounded(url, MAX_SUITE_BYTES, "the app's media list")
    except MediaTooLarge:
        logger.warning("connect_web media: media_suite.xml over %d bytes for %s/%s", MAX_SUITE_BYTES, domain, build_id)
        content = b""
    except HQError as exc:
        if exc.status == 404:
            return {}
        raise
    mapping = parse_media_suite(content, host)
    lcache._set(key, mapping, MEDIA_MAP_TTL)
    return mapping


def lookup(target, jr_path: str) -> MediaFile | None:
    """The media file `jr_path` names in the target's build, or None."""
    entry = media_map(target.hq_base, target.domain, target.build_id).get(jr_path)
    if not entry:
        return None
    media = MediaFile(*entry)
    return media if media.content_type else None


# ---------------------------------------------------------------------------
# The file itself
# ---------------------------------------------------------------------------


class MediaTooLarge(HQError):
    pass


def file_url(hq_base: str, media: MediaFile) -> str:
    return (
        f"{hq_base.rstrip('/')}/hq/multimedia/file/{media.media_type}/"
        f"{quote(media.doc_id, safe='')}/{quote(media.name, safe='')}"
    )


def _get_bounded(url: str, limit: int, what: str) -> bytes:
    """GET `url` (no credential), refused past `limit` bytes without reading the rest."""
    try:
        with http.client().stream(
            "GET", url, timeout=httpx.Timeout(MEDIA_BUDGET_SECONDS, connect=http.CONNECT_TIMEOUT)
        ) as response:
            if response.status_code != 200:
                raise HQError(f"CommCare HQ didn't send {what}", status=response.status_code)
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > limit:
                raise MediaTooLarge(f"{what} is too large")
            chunks, size = [], 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > limit:
                    raise MediaTooLarge(f"{what} is too large")
                chunks.append(chunk)
            return b"".join(chunks)
    except httpx.TimeoutException:
        raise HQError(f"CommCare HQ took too long to send {what}") from None
    except httpx.HTTPError as exc:
        raise HQError(f"CommCare HQ could not be reached ({type(exc).__name__})") from None


def fetch(hq_base: str, media: MediaFile, limit: int | None = None) -> bytes:
    """The file's bytes from HQ (no credential), refused past `limit` bytes without reading on."""
    return _get_bounded(file_url(hq_base, media), max_media_bytes() if limit is None else limit, "the media file")


#: Media files up to this size are kept in labs' cache: a build's files never change, and every
#: worker's first view would otherwise wait on HQ for each image.
CACHE_MAX_BYTES = 512 * 1024
CACHE_TTL = 24 * 60 * 60


def _file_key(hq_base: str, media: MediaFile) -> str:
    return f"{lcache.PREFIX}:mediafile:{urlsplit(hq_base).netloc}:{media.doc_id}"


def fetch_cached(hq_base: str, media: MediaFile) -> bytes:
    """`fetch`, kept in labs' cache for a day when small (`CACHE_MAX_BYTES`). Best effort: a cache
    outage only means fetching from HQ."""
    key = _file_key(hq_base, media)
    cached = lcache._get(key)
    if isinstance(cached, bytes):
        return cached
    content = fetch(hq_base, media)
    if len(content) <= CACHE_MAX_BYTES:
        lcache._set(key, content, CACHE_TTL)
    return content


_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """``(start, end)`` inclusive for a single ``Range: bytes=a-b`` header that fits, else None."""
    if not header or size <= 0:
        return None
    match = _RANGE_RE.match(header.strip())
    if not match or (not match.group(1) and not match.group(2)):
        return None
    if match.group(1):
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else size - 1
    else:  # the last N bytes
        start, end = max(size - int(match.group(2)), 0), size - 1
    if start >= size or end < start:
        return None
    return start, min(end, size - 1)
