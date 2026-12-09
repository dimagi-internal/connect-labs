"""sealed_output v2: hybrid X25519 + ML-KEM-768, with v1 still accepted."""

import base64

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from connect_labs.utils import sealed_output as so

HDR = 1 + so.X25519_LEN + so.MLKEM_CT_LEN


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


def test_classic_recipient_falls_back_to_v1():
    sk, pub = so.generate_keypair(pq=False)
    assert len(pub) == 44
    blob = so.seal(b"row", pub)
    assert blob[0] == so.V1
    assert so.unseal(blob, sk) == b"row"


def test_v1_blob_from_the_old_format_still_opens():
    """A v1 envelope sealed exactly as before v2 existed (independent re-implementation)."""
    import os
    import zlib

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    sk = X25519PrivateKey.generate()
    rpk = sk.public_key().public_bytes_raw()
    esk = X25519PrivateKey.generate()
    epk = esk.public_key().public_bytes_raw()
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk + rpk, info=b"connect-labs sealed-output v1").derive(
        esk.exchange(sk.public_key())
    )
    nonce = os.urandom(12)
    blob = b"\x01" + epk + nonce + ChaCha20Poly1305(key).encrypt(nonce, zlib.compress(b"old"), b"\x01")
    assert so.unseal(blob, sk) == b"old"


def test_hybrid_key_also_opens_v1_sealed_to_its_x25519_half():
    sk, _ = so.generate_keypair()
    classic = base64.b64encode(sk.x25519.public_key().public_bytes_raw()).decode()
    assert so.unseal(so.seal(b"y", classic), sk) == b"y"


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
    _, v1 = so.generate_keypair(pq=False)
    assert so.parse_recipient(v1).version == so.V1
    assert so.parse_recipient(v2).version == so.V2
    with pytest.raises(so.SealedOutputError):
        so.parse_recipient(v2, allow_pq=False)
    for bad in ("", "not-a-key", v2[:-4] + "====", v1 + v1):
        with pytest.raises(so.SealedOutputError):
            so.parse_recipient(bad)
