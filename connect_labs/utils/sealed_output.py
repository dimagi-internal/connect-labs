"""Seal a command's output to a public key only the requester holds.

`run-labs-command.yml` runs code against prod's DB and secrets, and whatever the
task printed used to be copied into the GitHub Actions log -- readable by every
reader of the repo for ~90 days. A sealed run (`manage.py run_sealed`) captures
the command's stdout+stderr in memory and prints only this envelope, so neither
CloudWatch nor the Actions log ever holds the plaintext.

The requester makes a NEW keypair per run and keeps the private half in memory
(`tools/run_labs_command.py`, hal `bin/hal-labs-prod-read`), so there is no
stored key to steal and an old log is undecryptable once that process exits --
by classical means. The repo is public, so anyone can record these logs today
and keep them ("harvest now, decrypt later"); X25519 alone falls to a large
enough quantum computer. v2 adds ML-KEM-768 (FIPS 203) beside it.

Sealing is v2 ONLY (since 2026-12-10): `parse_recipient` and `seal` refuse an
X25519-only (v1) recipient, so nothing here seals to a classical key any more.
`unseal` still opens v1 blobs, so material sealed before then stays readable.

    v1 recipient = b64(x25519_pub(32))                        44 chars  (refused)
    v2 recipient = b64(x25519_pub(32) || mlkem768_pub(1184))  1624 chars

    v1 blob = 0x01 || epk(32) || nonce(12) || ciphertext
    v2 blob = 0x02 || epk(32) || mlkem_ct(1088) || nonce(12) || ciphertext

v1 (opened, never sealed): X25519 ECDH with a fresh ephemeral key ->
HKDF-SHA256(salt=epk||rpk) -> ChaCha20-Poly1305 over zlib(plaintext), AAD = the
version byte.

v2 (hybrid KEM, secure while EITHER half holds):
    ss_x  = X25519(esk, rpk_x)            ss_pq, mlkem_ct = ML-KEM-768.Encaps(rpk_pq)
    transcript = 0x02 || epk || mlkem_ct || SHA256(rpk_x) || SHA256(rpk_pq)
    key   = HKDF-SHA256(ikm=ss_x || ss_pq, salt=SHA256(transcript), info=INFO_V2)
    ciphertext = ChaCha20-Poly1305(key, nonce, zlib(plaintext), AAD = 0x02 || epk || mlkem_ct)
Both shared secrets feed one KDF, and the transcript (version, both KEM
ciphertexts, both recipient keys' fingerprints) is bound into it, so swapping or
re-encapsulating any component yields a different key and the tag fails.

Printed as BEGIN_MARKER line, base64 chunks, END_MARKER line. The header carries
only sizes -- never a plaintext hash (a hash of a short answer is guessable).
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import zlib
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey, MLKEM768PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

V1 = 1
V2 = 2
INFO = b"connect-labs sealed-output v1"
INFO_V2 = b"connect-labs sealed-output v2 X25519+ML-KEM-768 HKDF-SHA256 ChaCha20-Poly1305"
BEGIN_MARKER = "__SEALED_OUTPUT_BEGIN__"
END_MARKER = "__SEALED_OUTPUT_END__"
# Under the awslogs driver's 16 KiB line split, so each chunk is one log event.
CHUNK = 3000

X25519_LEN = 32
MLKEM_PUB_LEN = 1184
MLKEM_CT_LEN = 1088
MLKEM_SEED_LEN = 64
NONCE_LEN = 12
_V1_RECIPIENT_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")
# 1216 bytes -> 1624 base64 chars, two of them padding.
_V2_RECIPIENT_RE = re.compile(r"^[A-Za-z0-9+/]{1622}==$")


class SealedOutputError(ValueError):
    pass


@dataclass(frozen=True)
class Recipient:
    """A parsed recipient. ``mlkem`` is None for a classic (v1) recipient."""

    x25519: X25519PublicKey
    mlkem: MLKEM768PublicKey | None = None

    @property
    def version(self) -> int:
        return V2 if self.mlkem is not None else V1


@dataclass(frozen=True)
class HybridPrivateKey:
    """The requester's half of a v2 recipient. It also opens v1 blobs (with its X25519 part)."""

    x25519: X25519PrivateKey
    mlkem: MLKEM768PrivateKey

    def recipient(self) -> str:
        return base64.b64encode(
            self.x25519.public_key().public_bytes_raw() + self.mlkem.public_key().public_bytes_raw()
        ).decode()

    def private_bytes_raw(self) -> bytes:
        """x25519 private (32) || ML-KEM-768 seed (64)."""
        return self.x25519.private_bytes_raw() + self.mlkem.private_bytes_raw()

    @classmethod
    def from_private_bytes(cls, raw: bytes) -> HybridPrivateKey:
        if len(raw) != X25519_LEN + MLKEM_SEED_LEN:
            raise SealedOutputError("a hybrid private key is 96 bytes")
        return cls(
            X25519PrivateKey.from_private_bytes(raw[:X25519_LEN]),
            MLKEM768PrivateKey.from_seed_bytes(raw[X25519_LEN:]),
        )


def generate_keypair() -> tuple[HybridPrivateKey, str]:
    """A fresh hybrid (v2) keypair for one run: ``(private, recipient_b64)``."""
    sk = HybridPrivateKey(X25519PrivateKey.generate(), MLKEM768PrivateKey.generate())
    return sk, sk.recipient()


CLASSIC_REFUSED = (
    "an X25519-only (v1, 44-char) recipient is refused: sealing is post-quantum only. "
    "Send an X25519 || ML-KEM-768 recipient (1624 chars; sealed_output.generate_keypair())"
)


def parse_recipient(recipient_b64: str, *, require_pq: bool = True) -> Recipient:
    """Parse a recipient key. A classical (v1) one is refused unless ``require_pq=False``,
    which only reading or testing old material has a use for: ``seal`` never passes it."""
    recipient_b64 = recipient_b64 or ""
    if _V1_RECIPIENT_RE.match(recipient_b64):
        if require_pq:
            raise SealedOutputError(CLASSIC_REFUSED)
        return Recipient(X25519PublicKey.from_public_bytes(base64.b64decode(recipient_b64)))
    if _V2_RECIPIENT_RE.match(recipient_b64):
        raw = base64.b64decode(recipient_b64)
        try:
            return Recipient(
                X25519PublicKey.from_public_bytes(raw[:X25519_LEN]),
                MLKEM768PublicKey.from_public_bytes(raw[X25519_LEN:]),
            )
        except ValueError as exc:
            raise SealedOutputError(f"not a valid X25519+ML-KEM-768 recipient: {exc}") from exc
    raise SealedOutputError("recipient must be base64 of X25519 || ML-KEM-768 public keys (1624 chars)")


def _key_v1(shared: bytes, epk: bytes, rpk: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=epk + rpk, info=INFO).derive(shared)


def _key_v2(ss_x: bytes, ss_pq: bytes, epk: bytes, mlkem_ct: bytes, rpk_x: bytes, rpk_pq: bytes) -> bytes:
    transcript = bytes([V2]) + epk + mlkem_ct + hashlib.sha256(rpk_x).digest() + hashlib.sha256(rpk_pq).digest()
    salt = hashlib.sha256(transcript).digest()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=INFO_V2).derive(ss_x + ss_pq)


def seal(plaintext: bytes, recipient_b64: str) -> bytes:
    """Seal to a hybrid (v2) recipient. A classical (v1) recipient raises SealedOutputError."""
    recipient = parse_recipient(recipient_b64, require_pq=True)
    rpk_x = recipient.x25519.public_bytes_raw()
    esk = X25519PrivateKey.generate()
    epk = esk.public_key().public_bytes_raw()
    ss_x = esk.exchange(recipient.x25519)
    nonce = os.urandom(NONCE_LEN)
    body = zlib.compress(plaintext, 9)
    ss_pq, mlkem_ct = recipient.mlkem.encapsulate()
    key = _key_v2(ss_x, ss_pq, epk, mlkem_ct, rpk_x, recipient.mlkem.public_bytes_raw())
    header = bytes([V2]) + epk + mlkem_ct
    return header + nonce + ChaCha20Poly1305(key).encrypt(nonce, body, header)


def unseal(blob: bytes, private_key: HybridPrivateKey | X25519PrivateKey) -> bytes:
    """The requester's side. Kept here so the round trip is tested in-repo.

    Raises SealedOutputError for a malformed blob or the wrong kind of key, and
    cryptography's InvalidTag when any byte was changed or the key is not the recipient's."""
    if not blob or blob[0] not in (V1, V2):
        raise SealedOutputError("unknown sealed-output version")
    x_sk = private_key.x25519 if isinstance(private_key, HybridPrivateKey) else private_key
    rpk_x = x_sk.public_key().public_bytes_raw()
    if blob[0] == V1:
        if len(blob) < 1 + X25519_LEN + NONCE_LEN + 16:
            raise SealedOutputError("sealed output is truncated")
        epk, nonce, ct = blob[1:33], blob[33:45], blob[45:]
        shared = x_sk.exchange(X25519PublicKey.from_public_bytes(epk))
        pt = ChaCha20Poly1305(_key_v1(shared, epk, rpk_x)).decrypt(nonce, ct, bytes([V1]))
        return zlib.decompress(pt)

    if not isinstance(private_key, HybridPrivateKey):
        raise SealedOutputError("a v2 (X25519+ML-KEM-768) blob needs the hybrid private key")
    hdr_len = 1 + X25519_LEN + MLKEM_CT_LEN
    if len(blob) < hdr_len + NONCE_LEN + 16:
        raise SealedOutputError("sealed output is truncated")
    header = blob[:hdr_len]
    epk, mlkem_ct = blob[1 : 1 + X25519_LEN], blob[1 + X25519_LEN : hdr_len]
    nonce, ct = blob[hdr_len : hdr_len + NONCE_LEN], blob[hdr_len + NONCE_LEN :]
    ss_x = x_sk.exchange(X25519PublicKey.from_public_bytes(epk))
    # ML-KEM decapsulation never fails on a well-formed ciphertext (implicit rejection):
    # a tampered one yields an unrelated secret, so the AEAD tag below is what refuses it.
    ss_pq = private_key.mlkem.decapsulate(mlkem_ct)
    rpk_pq = private_key.mlkem.public_key().public_bytes_raw()
    key = _key_v2(ss_x, ss_pq, epk, mlkem_ct, rpk_x, rpk_pq)
    return zlib.decompress(ChaCha20Poly1305(key).decrypt(nonce, ct, header))


def envelope_lines(blob: bytes, *, plaintext_bytes: int, plaintext_lines: int) -> list[str]:
    b64 = base64.b64encode(blob).decode()
    chunks = [b64[i : i + CHUNK] for i in range(0, len(b64), CHUNK)] or [""]
    version = blob[0] if blob else V1
    header = f"{BEGIN_MARKER} v{version} bytes={plaintext_bytes} lines={plaintext_lines} chunks={len(chunks)}"
    return [header, *chunks, END_MARKER]


def read_envelope(text: str) -> bytes:
    """Pull the base64 blob back out of log text. Tolerates prefixes on each line
    (Actions adds `<job>\\t<step>\\t<timestamp> `); a chunk is the last token."""
    lines = text.splitlines()
    begins = [i for i, line in enumerate(lines) if BEGIN_MARKER in line and "=" in line.split(BEGIN_MARKER, 1)[1]]
    if not begins:
        raise SealedOutputError("no sealed output in the text")
    start = begins[-1]
    parts = []
    for line in lines[start + 1 :]:
        if END_MARKER in line:
            return base64.b64decode("".join(parts))
        token = line.strip().split()[-1] if line.strip() else ""
        parts.append(token)
    raise SealedOutputError("sealed output is truncated (no end marker)")
