"""Seal a seeder's secret result to this machine, for the run-labs-command route.

That workflow's log is PUBLIC (every repo reader, ~90 days), so a seeder that mints
a persona session there must not print it. The seeder makes a one-run keypair here,
hands the task the public half, the task seals with `connect_labs.utils.sealed_output`
(sealed-output v2: X25519 + ML-KEM-768, so a recorded copy of the log stays shut
even to a future quantum computer), and only this machine can open it.

The private half waits in a gitignored 0600 file between dispatch and unseal (the
run takes minutes) and is deleted on unseal, opened or not.

The task side, inside `manage.py shell` on labs, is
`{"sealed": base64.b64encode(sealed_output.seal(json.dumps(secret).encode(), recipient)).decode()}`.
"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from connect_labs.utils.sealed_output import HybridPrivateKey, generate_keypair, unseal  # noqa: E402


def new_recipient(key_file: Path) -> str:
    """A fresh hybrid keypair: the private half to `key_file` (0600), the recipient returned."""
    key_file.unlink(missing_ok=True)
    sk, recipient = generate_keypair(pq=True)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(sk.private_bytes_raw())
    return recipient


def open_sealed(key_file: Path, sealed_b64: str) -> dict:
    """Open what the task sealed with DRIVER_SEAL; the key file is gone afterwards either way."""
    try:
        sk = HybridPrivateKey.from_private_bytes(key_file.read_bytes())
        return json.loads(unseal(base64.b64decode(sealed_b64), sk))
    finally:
        key_file.unlink(missing_ok=True)
