"""Which build of an app CommCare HQ has released, read from the app's media profile (no sign-in needed).

``GET <hq>/a/<domain>/apps/download/<app id>/media_profile.ccpr?latest=true``: its ``PostURL`` property ends in
``/receiver/secure/<build id>/``. HQ looks the app up in the domain, so an app of another project has no build here.
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from urllib.parse import quote, urlsplit

from . import http, store
from .errors import NO_RELEASED_BUILD, HQError

#: How long a released build is remembered, and how long "there is none" is.
BUILD_TTL = 5 * 60
NO_BUILD_TTL = 30
NO_BUILD = "-"
#: A media profile is a few KB; refuse anything absurd before parsing it.
MAX_PROFILE_BYTES = 512 * 1024
BUDGET = 15
ATTEMPTS = 3
PAUSE = 0.5


def parse_build_id(profile: bytes) -> str | None:
    """The build id in a media profile's ``PostURL``, or None. A document with a DTD is refused; one that isn't
    XML gets a plain attribute match."""
    if not profile or len(profile) > MAX_PROFILE_BYTES:
        return None
    if b"<!DOCTYPE" in profile[:4096].upper() or b"<!ENTITY" in profile.upper():
        return None
    post_url = None
    try:
        root = ET.fromstring(profile)
    except ET.ParseError:
        match = re.search(rb"""key\s*=\s*["']PostURL["'][^>]*?value\s*=\s*["']([^"']+)["']""", profile)
        if not match:
            match = re.search(rb"""value\s*=\s*["']([^"']+)["'][^>]*?key\s*=\s*["']PostURL["']""", profile)
        post_url = match.group(1).decode("utf-8", "replace") if match else None
    else:
        for element in root.iter():
            tag = element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""
            if tag == "property" and element.get("key") == "PostURL":
                post_url = element.get("value")
                break
    if not post_url:
        return None
    match = re.search(r"/receiver/(?:secure/)?([A-Za-z0-9]{8,64})/?(?:[?#].*)?$", post_url.strip())
    return match.group(1) if match else None


def _key(hq_base: str, domain: str, app_id: str) -> str:
    return f"{store.PREFIX}:build:{urlsplit(hq_base).netloc}:{domain}:{app_id}"


def forget(hq_base: str, domain: str, app_id: str) -> None:
    store.drop(_key(hq_base, domain, app_id))


def _profile(hq_base: str, domain: str, app_id: str) -> bytes:
    url = (
        f"{hq_base.rstrip('/')}/a/{quote(domain, safe='')}/apps/download/{quote(app_id, safe='')}/media_profile.ccpr"
    )
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with http.answer("GET", url, seconds=BUDGET, what="the app's profile", params={"latest": "true"}) as found:
                if found.status_code == 404 or 300 <= found.status_code < 400:
                    raise HQError(status=found.status_code, code=NO_RELEASED_BUILD)
                if found.status_code != 200:
                    raise HQError(status=found.status_code)
                return http.read(found, MAX_PROFILE_BYTES, "the app's profile")
        except HQError as exc:
            if attempt == ATTEMPTS or exc.status not in (None, 502, 503, 504):
                raise
            time.sleep(PAUSE * attempt)
    raise AssertionError("unreachable")


def released(hq_base: str, domain: str, app_id: str, *, on_read: Callable[[str], object] | None = None) -> str:
    """The released build of an app, remembered for a few minutes ("there is none" for half a minute, so a page
    that retries doesn't hammer HQ). ``on_read`` is called with a build id just read from HQ."""
    key = _key(hq_base, domain, app_id)
    build_id = store.get(key)
    if build_id is None:
        try:
            build_id = parse_build_id(_profile(hq_base, domain, app_id))
        except HQError as exc:
            if exc.code == NO_RELEASED_BUILD:
                store.put(key, NO_BUILD, NO_BUILD_TTL)
            raise
        store.put(key, build_id or NO_BUILD, BUILD_TTL if build_id else NO_BUILD_TTL)
        if build_id and on_read:
            on_read(build_id)
    if not build_id or build_id == NO_BUILD:
        raise HQError(code=NO_RELEASED_BUILD)
    return build_id
