"""sealed_output: seals hybrid X25519 + ML-KEM-768 (v2) only; still opens old v1 blobs."""

import base64
import os
import zlib

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from connect_labs.utils import sealed_output as so

HDR = 1 + so.X25519_LEN + so.MLKEM_CT_LEN


def _classic_recipient(sk: X25519PrivateKey) -> str:
    return base64.b64encode(sk.public_key().public_bytes_raw()).decode()


def _old_v1_blob(plaintext: bytes, rpk_sk: X25519PrivateKey) -> bytes:
    """A v1 envelope sealed exactly as before v2 existed (independent re-implementation):
    the module no longer seals v1, but what was sealed before must still open."""
    rpk = rpk_sk.public_key().public_bytes_raw()
    esk = X25519PrivateKey.generate()
    epk = esk.public_key().public_bytes_raw()
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk + rpk, info=b"connect-labs sealed-output v1").derive(
        esk.exchange(rpk_sk.public_key())
    )
    nonce = os.urandom(12)
    return b"\x01" + epk + nonce + ChaCha20Poly1305(key).encrypt(nonce, zlib.compress(plaintext), b"\x01")


def test_v2_round_trip_and_layout():
    sk, pub = so.generate_keypair()
    assert len(pub) == 1624
    blob = so.seal(b"flw_username_SECRET", pub)
    assert blob[0] == so.V2
    assert so.unseal(blob, sk) == b"flw_username_SECRET"
    lines = so.envelope_lines(blob, plaintext_bytes=19, plaintext_lines=0)
    assert lines[0].startswith(f"{so.BEGIN_MARKER} v2 ")
    assert so.unseal(so.read_envelope("\n".join(lines)), sk) == b"flw_username_SECRET"


def test_hybrid_private_key_serialises():
    sk, pub = so.generate_keypair()
    again = so.HybridPrivateKey.from_private_bytes(sk.private_bytes_raw())
    assert again.recipient() == pub
    assert so.unseal(so.seal(b"x", pub), again) == b"x"


def test_a_classic_recipient_is_never_sealed_to():
    classic = _classic_recipient(X25519PrivateKey.generate())
    with pytest.raises(so.SealedOutputError, match="post-quantum only"):
        so.seal(b"row", classic)
    with pytest.raises(so.SealedOutputError, match="post-quantum only"):
        so.parse_recipient(classic)


def test_v1_blob_from_the_old_format_still_opens():
    sk = X25519PrivateKey.generate()
    assert so.unseal(_old_v1_blob(b"old", sk), sk) == b"old"


def test_hybrid_key_also_opens_v1_sealed_to_its_x25519_half():
    sk, _ = so.generate_keypair()
    assert so.unseal(_old_v1_blob(b"y", sk.x25519), sk) == b"y"


@pytest.mark.parametrize(
    "where",
    [
        pytest.param(1, id="ephemeral-x25519-key"),
        pytest.param(1 + so.X25519_LEN + 5, id="mlkem-ciphertext"),
        pytest.param(HDR - 1, id="mlkem-ciphertext-last-byte"),
        pytest.param(HDR + 3, id="nonce"),
        pytest.param(HDR + so.NONCE_LEN + 2, id="aead-ciphertext"),
        pytest.param(-1, id="aead-tag"),
    ],
)
def test_v2_tamper_on_each_component_is_refused(where):
    sk, pub = so.generate_keypair()
    blob = bytearray(so.seal(b"secret " * 50, pub))
    blob[where] ^= 0x01
    with pytest.raises((InvalidTag, ValueError)):
        so.unseal(bytes(blob), sk)


def test_v2_version_byte_downgrade_is_refused():
    sk, pub = so.generate_keypair()
    blob = bytearray(so.seal(b"secret", pub))
    blob[0] = so.V1
    with pytest.raises((InvalidTag, ValueError)):
        so.unseal(bytes(blob), sk)
    blob[0] = 7
    with pytest.raises(so.SealedOutputError):
        so.unseal(bytes(blob), sk)


def test_v2_needs_the_matching_hybrid_key():
    _, pub = so.generate_keypair()
    other, _ = so.generate_keypair()
    blob = so.seal(b"secret", pub)
    with pytest.raises(InvalidTag):
        so.unseal(blob, other)
    with pytest.raises(so.SealedOutputError):
        so.unseal(blob, X25519PrivateKey.generate())


def test_v2_swapping_the_mlkem_half_of_the_recipient_is_refused():
    """The KDF binds both recipient keys: same X25519 key, another ML-KEM key, must not open."""
    sk, _ = so.generate_keypair()
    other, _ = so.generate_keypair()
    mixed = so.HybridPrivateKey(sk.x25519, other.mlkem)
    with pytest.raises(InvalidTag):
        so.unseal(so.seal(b"s", sk.recipient()), mixed)


def test_truncated_v2_blob_is_refused():
    sk, pub = so.generate_keypair()
    with pytest.raises(so.SealedOutputError):
        so.unseal(so.seal(b"s", pub)[:HDR], sk)


def test_recipient_parsing():
    _, v2 = so.generate_keypair()
    v1 = _classic_recipient(X25519PrivateKey.generate())
    assert so.parse_recipient(v2).version == so.V2
    assert so.parse_recipient(v2, require_pq=False).version == so.V2
    with pytest.raises(so.SealedOutputError):
        so.parse_recipient(v1)
    assert so.parse_recipient(v1, require_pq=False).version == so.V1
    for bad in ("", "not-a-key", v2[:-4] + "====", v1 + v1):
        with pytest.raises(so.SealedOutputError):
            so.parse_recipient(bad, require_pq=False)
