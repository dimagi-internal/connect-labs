"""Seal a command's output to a public key only the requester holds.

`run-labs-command.yml` runs code against prod's DB and secrets, and whatever the
task printed used to be copied into the GitHub Actions log -- readable by every
reader of the repo for ~90 days. A sealed run (`manage.py run_sealed`) captures
the command's stdout+stderr in memory and prints only this envelope, so neither
CloudWatch nor the Actions log ever holds the plaintext. The same seal carries an
agent's temporary labs token (`mcp/agent_requests.py`).

The requester makes a NEW keypair per run and keeps the private half in memory
(`tools/run_labs_command.py`), so there is no stored key to steal and an old log
is undecryptable once that process exits.

ALGORITHMS ARE SWITCHABLE. Each sealed-output version is one entry in
``ALGORITHMS`` (keyed by the blob's first byte). Two constants are the policy:

    SEAL_VERSION       the version our tools make keys for (``generate_keypair()``)
    SEALABLE_VERSIONS  the versions a recipient may ask to be sealed to; ``seal`` and
                       ``parse_recipient`` refuse every other one

``unseal`` opens every registered version whatever the policy, so material sealed
under an older choice stays readable. Switching (e.g. back to v2, post-quantum) is
a change to those two constants, plus the recipient check in
`.github/workflows/run-labs-command.yml` and the standalone client
`.claude/skills/labs-token-setup/request_agent_token.py`;
`test_workflow_accepts_exactly_the_sealable_recipients` fails until the workflow
follows.

Since 2026-12-10 (CTO decision): RSA-4096 wherever we can; no X25519/Ed25519 and no
NIST P-curves; not post-quantum yet. So v3 is the only sealable version; v1 and v2
are kept to open what was sealed before, and v2 (hybrid post-quantum) stays
registered so re-enabling it is a config flip.

    v1 recipient = b64(x25519_pub(32))                          44 chars  (refused)
    v2 recipient = b64(x25519_pub(32) || mlkem768_pub(1184))  1624 chars  (refused)
    v3 recipient = b64(DER SubjectPublicKeyInfo, RSA-4096, e=65537)  736 chars

    v1 blob = 0x01 || epk(32) || nonce(12) || ciphertext
    v2 blob = 0x02 || epk(32) || mlkem_ct(1088) || nonce(12) || ciphertext
    v3 blob = 0x03 || fp(32) || rsa_ct(512) || nonce(12) || ciphertext

A v3 recipient is the standard SPKI encoding (what `openssl rsa -pubout` prints
between its PEM lines). An RSA-4096 / e=65537 SPKI is always 550 bytes, so its
base64 has a fixed 44-char head (RSA OID + a 4096-bit modulus) and 8-char tail
(e=65537); ``V3_RECIPIENT_RE`` pins both, which makes it unambiguous against v1/v2
lengths and lets the workflow's grep reject anything else before AWS is touched.
``parse_recipient`` then checks the parsed key: modulus exactly 4096 bits, e=65537.

v3 (RSA-OAEP key transport):
    fp     = SHA256(recipient SPKI DER)
    K      = 32 random bytes, fresh per seal
    rsa_ct = RSA-OAEP(SHA-256, MGF1-SHA-256, label=INFO_V3).encrypt(K)
    header = 0x03 || fp || rsa_ct
    ciphertext = ChaCha20-Poly1305(K, nonce, zlib(plaintext), AAD = header)
The AAD binds the version byte, the recipient key's fingerprint and the RSA
ciphertext, so no component can be swapped or downgraded without the tag failing;
the OAEP label ties the wrapped key to this format. ChaCha20-Poly1305 (not
AES-256-GCM): the AEAD v1/v2 already use, so every reader has one AEAD path;
constant-time in software on hosts without AES-NI; and with a fresh key per blob
GCM's nonce-reuse hazard buys nothing either way.

v2 (hybrid KEM, opened; sealable again by adding V2 to SEALABLE_VERSIONS):
    ss_x  = X25519(esk, rpk_x)            ss_pq, mlkem_ct = ML-KEM-768.Encaps(rpk_pq)
    transcript = 0x02 || epk || mlkem_ct || SHA256(rpk_x) || SHA256(rpk_pq)
    key   = HKDF-SHA256(ikm=ss_x || ss_pq, salt=SHA256(transcript), info=INFO_V2)
    ciphertext = ChaCha20-Poly1305(key, nonce, zlib(plaintext), AAD = 0x02 || epk || mlkem_ct)

v1 (opened only): X25519 ECDH with a fresh ephemeral key -> HKDF-SHA256(salt=epk||rpk)
-> ChaCha20-Poly1305 over zlib(plaintext), AAD = the version byte.

Printed as BEGIN_MARKER line, base64 chunks, END_MARKER line. The header carries
only sizes -- never a plaintext hash (a hash of a short answer is guessable).
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey, MLKEM768PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

V1 = 1
V2 = 2
V3 = 3

# --- POLICY: the only lines to change to switch algorithm -----------------------------
#: The version our own tools make keys for (``generate_keypair()``'s default).
SEAL_VERSION = V3
#: The versions a recipient may ask to be sealed to. Anything else is refused.
SEALABLE_VERSIONS: frozenset[int] = frozenset({V3})
# ----------------------------------------------------------------------------------------

INFO = b"connect-labs sealed-output v1"
INFO_V2 = b"connect-labs sealed-output v2 X25519+ML-KEM-768 HKDF-SHA256 ChaCha20-Poly1305"
INFO_V3 = b"connect-labs sealed-output v3 RSA-OAEP-4096-SHA256 ChaCha20-Poly1305"
BEGIN_MARKER = "__SEALED_OUTPUT_BEGIN__"
END_MARKER = "__SEALED_OUTPUT_END__"
# Under the awslogs driver's 16 KiB line split, so each chunk is one log event.
CHUNK = 3000

X25519_LEN = 32
MLKEM_PUB_LEN = 1184
MLKEM_CT_LEN = 1088
MLKEM_SEED_LEN = 64
NONCE_LEN = 12
TAG_LEN = 16
RSA_BITS = 4096
RSA_E = 65537
RSA_CT_LEN = RSA_BITS // 8
FP_LEN = 32
V3_HEADER_LEN = 1 + FP_LEN + RSA_CT_LEN

V1_RECIPIENT_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")
# 1216 bytes -> 1624 base64 chars, two of them padding.
V2_RECIPIENT_RE = re.compile(r"^[A-Za-z0-9+/]{1622}==$")
# 550-byte SPKI -> 736 chars: fixed head (RSA OID, 4096-bit modulus), fixed tail (e=65537).
V3_RECIPIENT_RE = re.compile(r"^MIICIjANBgkqhkiG9w0BAQEFAAOCAg8AMIICCgKCAgEA[A-Za-z0-9+/]{684}AwEAAQ==$")


class SealedOutputError(ValueError):
    pass


# --- v1 / v2 keys ------------------------------------------------------------------------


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


@dataclass(frozen=True)
class _V2Public:
    x25519: X25519PublicKey
    mlkem: MLKEM768PublicKey


# --- v3 keys -------------------------------------------------------------------------------


def _spki(public: rsa.RSAPublicKey) -> bytes:
    return public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def fingerprint(public: rsa.RSAPublicKey) -> bytes:
    """SHA-256 of the recipient's SPKI DER: what a v3 header names its recipient by."""
    return hashlib.sha256(_spki(public)).digest()


def _oaep() -> padding.OAEP:
    return padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=INFO_V3)


def _check_rsa(public: Any) -> rsa.RSAPublicKey:
    if not isinstance(public, rsa.RSAPublicKey):
        raise SealedOutputError("a v3 recipient must be an RSA public key")
    if public.key_size != RSA_BITS:
        raise SealedOutputError(f"a v3 recipient must be RSA-{RSA_BITS}, not RSA-{public.key_size}")
    if public.public_numbers().e != RSA_E:
        raise SealedOutputError(f"a v3 recipient's public exponent must be {RSA_E}")
    return public


def private_key_pem(private_key: rsa.RSAPrivateKey) -> bytes:
    """A v3 private key as unencrypted PKCS#8 PEM, for a 0600 file between ask and open."""
    return private_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def load_private_key_pem(pem: bytes) -> rsa.RSAPrivateKey:
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise SealedOutputError("not an RSA private key")
    _check_rsa(key.public_key())
    return key


# --- the registry ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Algorithm:
    version: int
    name: str
    #: What a recipient of this version looks like, as one regex (the workflow greps the same one).
    recipient_re: re.Pattern[str]
    #: decoded recipient bytes -> the public key object ``seal`` takes (raises on a bad key)
    load_recipient: Callable[[bytes], Any]
    #: (public key, compressed plaintext) -> the whole blob, version byte first
    seal: Callable[[Any, bytes], bytes]
    #: (blob, private key) -> compressed plaintext
    open: Callable[[bytes, Any], bytes]
    #: () -> (private key, recipient b64)
    generate: Callable[[], tuple[Any, str]] | None


def _load_v1(raw: bytes) -> X25519PublicKey:
    return X25519PublicKey.from_public_bytes(raw)


def _key_v1(shared: bytes, epk: bytes, rpk: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=epk + rpk, info=INFO).derive(shared)


def _x25519_of(private_key: Any) -> X25519PrivateKey:
    if isinstance(private_key, HybridPrivateKey):
        return private_key.x25519
    if isinstance(private_key, X25519PrivateKey):
        return private_key
    raise SealedOutputError("a v1 blob needs an X25519 (or hybrid) private key")


def _open_v1(blob: bytes, private_key: Any) -> bytes:
    x_sk = _x25519_of(private_key)
    if len(blob) < 1 + X25519_LEN + NONCE_LEN + TAG_LEN:
        raise SealedOutputError("sealed output is truncated")
    epk, nonce, ct = blob[1:33], blob[33:45], blob[45:]
    shared = x_sk.exchange(X25519PublicKey.from_public_bytes(epk))
    rpk = x_sk.public_key().public_bytes_raw()
    return ChaCha20Poly1305(_key_v1(shared, epk, rpk)).decrypt(nonce, ct, bytes([V1]))


def _load_v2(raw: bytes) -> _V2Public:
    return _V2Public(
        X25519PublicKey.from_public_bytes(raw[:X25519_LEN]), MLKEM768PublicKey.from_public_bytes(raw[X25519_LEN:])
    )


def _key_v2(ss_x: bytes, ss_pq: bytes, epk: bytes, mlkem_ct: bytes, rpk_x: bytes, rpk_pq: bytes) -> bytes:
    transcript = bytes([V2]) + epk + mlkem_ct + hashlib.sha256(rpk_x).digest() + hashlib.sha256(rpk_pq).digest()
    salt = hashlib.sha256(transcript).digest()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=INFO_V2).derive(ss_x + ss_pq)


def _seal_v2(public: _V2Public, body: bytes) -> bytes:
    esk = X25519PrivateKey.generate()
    epk = esk.public_key().public_bytes_raw()
    ss_x = esk.exchange(public.x25519)
    ss_pq, mlkem_ct = public.mlkem.encapsulate()
    key = _key_v2(ss_x, ss_pq, epk, mlkem_ct, public.x25519.public_bytes_raw(), public.mlkem.public_bytes_raw())
    header = bytes([V2]) + epk + mlkem_ct
    nonce = os.urandom(NONCE_LEN)
    return header + nonce + ChaCha20Poly1305(key).encrypt(nonce, body, header)


def _open_v2(blob: bytes, private_key: Any) -> bytes:
    if not isinstance(private_key, HybridPrivateKey):
        raise SealedOutputError("a v2 (X25519+ML-KEM-768) blob needs the hybrid private key")
    hdr_len = 1 + X25519_LEN + MLKEM_CT_LEN
    if len(blob) < hdr_len + NONCE_LEN + TAG_LEN:
        raise SealedOutputError("sealed output is truncated")
    header = blob[:hdr_len]
    epk, mlkem_ct = blob[1 : 1 + X25519_LEN], blob[1 + X25519_LEN : hdr_len]
    nonce, ct = blob[hdr_len : hdr_len + NONCE_LEN], blob[hdr_len + NONCE_LEN :]
    ss_x = private_key.x25519.exchange(X25519PublicKey.from_public_bytes(epk))
    # ML-KEM decapsulation never fails on a well-formed ciphertext (implicit rejection):
    # a tampered one yields an unrelated secret, so the AEAD tag below is what refuses it.
    ss_pq = private_key.mlkem.decapsulate(mlkem_ct)
    rpk_x = private_key.x25519.public_key().public_bytes_raw()
    rpk_pq = private_key.mlkem.public_key().public_bytes_raw()
    key = _key_v2(ss_x, ss_pq, epk, mlkem_ct, rpk_x, rpk_pq)
    return ChaCha20Poly1305(key).decrypt(nonce, ct, header)


def _generate_v2() -> tuple[HybridPrivateKey, str]:
    sk = HybridPrivateKey(X25519PrivateKey.generate(), MLKEM768PrivateKey.generate())
    return sk, sk.recipient()


def _load_v3(raw: bytes) -> rsa.RSAPublicKey:
    return _check_rsa(serialization.load_der_public_key(raw))


def _seal_v3(public: rsa.RSAPublicKey, body: bytes) -> bytes:
    data_key = os.urandom(32)
    header = bytes([V3]) + fingerprint(public) + public.encrypt(data_key, _oaep())
    nonce = os.urandom(NONCE_LEN)
    return header + nonce + ChaCha20Poly1305(data_key).encrypt(nonce, body, header)


def _open_v3(blob: bytes, private_key: Any) -> bytes:
    if not isinstance(private_key, rsa.RSAPrivateKey):
        raise SealedOutputError("a v3 (RSA-OAEP-4096) blob needs the RSA private key")
    if len(blob) < V3_HEADER_LEN + NONCE_LEN + TAG_LEN:
        raise SealedOutputError("sealed output is truncated")
    header = blob[:V3_HEADER_LEN]
    if header[1 : 1 + FP_LEN] != fingerprint(private_key.public_key()):
        raise SealedOutputError("sealed to a different key")
    rsa_ct = header[1 + FP_LEN :]
    nonce, ct = blob[V3_HEADER_LEN : V3_HEADER_LEN + NONCE_LEN], blob[V3_HEADER_LEN + NONCE_LEN :]
    data_key = private_key.decrypt(rsa_ct, _oaep())  # ValueError on a tampered rsa_ct
    return ChaCha20Poly1305(data_key).decrypt(nonce, ct, header)


def _generate_v3() -> tuple[rsa.RSAPrivateKey, str]:
    sk = rsa.generate_private_key(public_exponent=RSA_E, key_size=RSA_BITS)
    return sk, base64.b64encode(_spki(sk.public_key())).decode()


ALGORITHMS: dict[int, Algorithm] = {
    V1: Algorithm(V1, "X25519 (classical; open only)", V1_RECIPIENT_RE, _load_v1, None, _open_v1, None),
    V2: Algorithm(
        V2, "X25519 + ML-KEM-768 (hybrid post-quantum)", V2_RECIPIENT_RE, _load_v2, _seal_v2, _open_v2, _generate_v2
    ),
    V3: Algorithm(V3, "RSA-OAEP-4096 (SHA-256)", V3_RECIPIENT_RE, _load_v3, _seal_v3, _open_v3, _generate_v3),
}
if SEAL_VERSION not in SEALABLE_VERSIONS or not all(ALGORITHMS[v].seal for v in SEALABLE_VERSIONS):
    raise RuntimeError(
        "sealed_output policy: SEAL_VERSION must be sealable, and every sealable version needs a sealer"
    )


# --- the API ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Recipient:
    version: int
    public: Any


def _accepted() -> str:
    return " or ".join(f"v{v} {ALGORITHMS[v].name}" for v in sorted(SEALABLE_VERSIONS))


def generate_keypair(version: int | None = None) -> tuple[Any, str]:
    """A fresh keypair for one run: ``(private, recipient_b64)``. Defaults to SEAL_VERSION;
    another registered version can be made (tests, or reading a policy flip ahead)."""
    algo = ALGORITHMS[SEAL_VERSION if version is None else version]
    if algo.generate is None:
        raise SealedOutputError(f"no keys are made for v{algo.version} any more")
    return algo.generate()


def parse_recipient(recipient_b64: str) -> Recipient:
    """Parse a recipient key and check it is one the policy lets us seal to (SEALABLE_VERSIONS)."""
    recipient_b64 = recipient_b64 or ""
    algo = next((a for a in ALGORITHMS.values() if a.recipient_re.match(recipient_b64)), None)
    if algo is None:
        raise SealedOutputError(f"not a recipient key labs knows; send base64 of a {_accepted()} public key")
    if algo.version not in SEALABLE_VERSIONS:
        raise SealedOutputError(
            f"a v{algo.version} ({algo.name}) recipient is refused: labs seals only to {_accepted()} "
            "(sealed_output.generate_keypair())"
        )
    try:
        return Recipient(algo.version, algo.load_recipient(base64.b64decode(recipient_b64)))
    except SealedOutputError:
        raise
    except ValueError as exc:
        raise SealedOutputError(f"not a valid {algo.name} recipient: {exc}") from exc


def seal(plaintext: bytes, recipient_b64: str) -> bytes:
    """Seal to a recipient of a sealable version. Any other recipient raises SealedOutputError."""
    recipient = parse_recipient(recipient_b64)
    return ALGORITHMS[recipient.version].seal(recipient.public, zlib.compress(plaintext, 9))


def unseal(blob: bytes, private_key: Any) -> bytes:
    """The requester's side: opens every registered version, whatever the sealing policy.

    Raises SealedOutputError for a malformed blob or the wrong kind of key, and
    cryptography's InvalidTag (or ValueError from RSA-OAEP) when any byte was changed
    or the key is not the recipient's."""
    if not blob or blob[0] not in ALGORITHMS:
        raise SealedOutputError("unknown sealed-output version")
    return zlib.decompress(ALGORITHMS[blob[0]].open(blob, private_key))


def envelope_lines(blob: bytes, *, plaintext_bytes: int, plaintext_lines: int) -> list[str]:
    b64 = base64.b64encode(blob).decode()
    chunks = [b64[i : i + CHUNK] for i in range(0, len(b64), CHUNK)] or [""]
    version = blob[0] if blob else SEAL_VERSION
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
