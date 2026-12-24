"""What is kept between requests. A cache failure is a miss, never an error."""

from __future__ import annotations

import base64
import logging
import zlib
from typing import Any

from django.core.cache import cache

from connect_labs.utils import encrypted_fields

logger = logging.getLogger(__name__)

PREFIX = "hqs:v1"


def get(key: str) -> Any:
    try:
        return cache.get(key)
    except Exception:  # noqa: BLE001 — a cache outage must degrade to a fetch
        logger.warning("commcare_screens cache: get failed", exc_info=True)
        return None


def put(key: str, value: Any, ttl: int) -> None:
    try:
        cache.set(key, value, ttl)
    except Exception:  # noqa: BLE001
        logger.warning("commcare_screens cache: set failed", exc_info=True)


def drop(key: str) -> None:
    try:
        cache.delete(key)
    except Exception:  # noqa: BLE001
        logger.warning("commcare_screens cache: delete failed", exc_info=True)


class PrivateStore:
    """One person's data, under a namespace that is theirs alone, and only ever as ciphertext: where labs has
    no encryption key, or the caller gave no namespace, nothing is kept."""

    def __init__(self, namespace: str | None):
        self.namespace = namespace

    def get(self, name: str) -> bytes | None:
        """What `put` stored, or None. Unreadable is the same as absent."""
        stored = get(f"{self.namespace}:{name}") if self.namespace else None
        if not isinstance(stored, str) or not stored.startswith(encrypted_fields.PREFIX):
            return None
        try:
            return zlib.decompress(base64.b64decode(encrypted_fields.decrypt(stored)))
        except (encrypted_fields.EncryptionKeyError, ValueError, zlib.error):
            return None

    def put(self, name: str, data: bytes, ttl: int) -> None:
        if self.namespace and encrypted_fields.can_encrypt():
            packed = base64.b64encode(zlib.compress(data, 1)).decode()
            put(f"{self.namespace}:{name}", encrypted_fields.encrypt(packed), ttl)
