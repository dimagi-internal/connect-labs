"""sealed_output: seals v3 (RSA-OAEP-4096) only by policy; still opens v1 and v2 blobs."""

import base64
import os
import zlib

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from connect_labs.utils import sealed_output as so

HDR3 = so.V3_HEADER_LEN
HDR2 = 1 + so.X25519_LEN + so.MLKEM_CT_LEN


@pytest.fixture(scope="module")
def v3():
    return so.generate_keypair()


@pytest.fixture(scope="module")
def v3_other():
    return so.generate_keypair()


@pytest.fixture(scope="module")
def v2():
    return so.generate_keypair(so.V2)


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


def _v2_blob(plaintext: bytes, recipient: str, monkeypatch) -> bytes:
    """Seal v2 the way labs did until 2026-12-10, by flipping the policy back (the switch works)."""
    monkeypatch.setattr(so, "SEALABLE_VERSIONS", frozenset({so.V2}))
    try:
        return so.seal(plaintext, recipient)
    finally:
        monkeypatch.undo()


def _rsa_recipient(bits: int, e: int = 65537) -> str:
    sk = rsa.generate_private_key(public_exponent=e, key_size=bits)
    der = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode()


# --- the policy ------------------------------------------------------------------------------


def test_the_default_policy_is_rsa_4096_only():
    assert so.SEAL_VERSION == so.V3
    assert so.SEALABLE_VERSIONS == {so.V3}
    assert set(so.ALGORITHMS) == {so.V1, so.V2, so.V3}, "v1 and v2 stay registered so old material opens"


def test_v3_round_trip_and_layout(v3):
    sk, pub = v3
    assert isinstance(sk, rsa.RSAPrivateKey) and sk.key_size == 4096
    assert len(pub) == 736 and so.V3_RECIPIENT_RE.match(pub)
    blob = so.seal(b"flw_username_SECRET", pub)
    assert blob[0] == so.V3
    assert blob[1 : 1 + so.FP_LEN] == so.fingerprint(sk.public_key())
    assert so.unseal(blob, sk) == b"flw_username_SECRET"
    lines = so.envelope_lines(blob, plaintext_bytes=19, plaintext_lines=0)
    assert lines[0].startswith(f"{so.BEGIN_MARKER} v3 ")
    assert so.unseal(so.read_envelope("\n".join(lines)), sk) == b"flw_username_SECRET"


def test_v3_private_key_round_trips_as_pkcs8_pem(v3):
    sk, pub = v3
    pem = so.private_key_pem(sk)
    assert pem.splitlines()[0] == b"-----BEGIN " + b"PRIVATE KEY-----", "PKCS#8, unencrypted"
    assert so.unseal(so.seal(b"x", pub), so.load_private_key_pem(pem)) == b"x"


@pytest.mark.parametrize("version", [so.V1, so.V2])
def test_sealing_to_v1_or_v2_is_refused_by_policy(version, v2):
    recipient = _classic_recipient(X25519PrivateKey.generate()) if version == so.V1 else v2[1]
    with pytest.raises(so.SealedOutputError, match=f"v{version} .* is refused"):
        so.seal(b"row", recipient)
    with pytest.raises(so.SealedOutputError, match="is refused"):
        so.parse_recipient(recipient)


def test_reenabling_v2_is_a_config_flip(v2, monkeypatch):
    sk, pub = v2
    monkeypatch.setattr(so, "SEALABLE_VERSIONS", frozenset({so.V2, so.V3}))
    blob = so.seal(b"pq", pub)
    assert blob[0] == so.V2 and so.unseal(blob, sk) == b"pq"


@pytest.mark.parametrize(
    "recipient",
    [
        pytest.param(lambda: _rsa_recipient(2048), id="rsa-2048"),
        pytest.param(lambda: _rsa_recipient(3072), id="rsa-3072"),
        pytest.param(lambda: _rsa_recipient(4096, e=3), id="rsa-4096-e3"),
    ],
)
def test_wrong_rsa_keys_are_refused(recipient):
    with pytest.raises(so.SealedOutputError):
        so.seal(b"row", recipient())


def test_the_parsed_key_is_checked_not_only_the_string():
    """The regex pins size and e=65537 in the text; the parsed key is checked again on its own."""
    load = so.ALGORITHMS[so.V3].load_recipient
    for bits, e, match in ((4096, 3, "exponent"), (2048, 65537, "RSA-4096")):
        with pytest.raises(so.SealedOutputError, match=match):
            load(base64.b64decode(_rsa_recipient(bits, e)))


def test_recipient_parsing(v3, v2):
    assert so.parse_recipient(v3[1]).version == so.V3
    for bad in ("", "not-a-key", v3[1][:-4] + "====", v3[1] + v3[1], v3[1][:-8] + "AwEAAg=="):
        with pytest.raises(so.SealedOutputError):
            so.parse_recipient(bad)


# --- v3 tamper -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "where",
    [
        pytest.param(1, id="fingerprint"),
        pytest.param(1 + so.FP_LEN + 7, id="rsa-ciphertext"),
        pytest.param(HDR3 - 1, id="rsa-ciphertext-last-byte"),
        pytest.param(HDR3 + 3, id="nonce"),
        pytest.param(HDR3 + so.NONCE_LEN + 2, id="aead-ciphertext"),
        pytest.param(-1, id="aead-tag"),
    ],
)
def test_v3_tamper_on_each_component_is_refused(where, v3):
    sk, pub = v3
    blob = bytearray(so.seal(b"secret " * 50, pub))
    blob[where] ^= 0x01
    with pytest.raises((InvalidTag, ValueError)):
        so.unseal(bytes(blob), sk)


def test_v3_fingerprint_is_bound_by_the_aead_not_just_checked(v3, monkeypatch):
    """Get past the fingerprint pre-check: the header (fingerprint included) is the AAD, so the tag fails."""
    sk, pub = v3
    blob = bytearray(so.seal(b"secret", pub))
    blob[5] ^= 0x01
    monkeypatch.setattr(so, "fingerprint", lambda public: bytes(blob[1 : 1 + so.FP_LEN]))
    with pytest.raises(InvalidTag):
        so.unseal(bytes(blob), sk)


def test_v3_swapping_in_another_rsa_ciphertext_is_refused(v3):
    """Two blobs to the same key: one's wrapped key with the other's body must not open."""
    sk, pub = v3
    a, b = so.seal(b"first", pub), so.seal(b"second", pub)
    with pytest.raises(InvalidTag):
        so.unseal(a[:HDR3] + b[HDR3:], sk)


def test_v3_version_byte_downgrade_is_refused(v3):
    sk, pub = v3
    blob = bytearray(so.seal(b"secret", pub))
    for version in (so.V1, so.V2, 7):
        blob[0] = version
        with pytest.raises((InvalidTag, ValueError)):
            so.unseal(bytes(blob), sk)


def test_v3_needs_the_matching_rsa_key(v3, v3_other, v2):
    _, pub = v3
    blob = so.seal(b"secret", pub)
    with pytest.raises(so.SealedOutputError, match="different key"):
        so.unseal(blob, v3_other[0])
    for wrong_kind in (v2[0], X25519PrivateKey.generate()):
        with pytest.raises(so.SealedOutputError):
            so.unseal(blob, wrong_kind)


def test_truncated_v3_blob_is_refused(v3):
    sk, pub = v3
    with pytest.raises(so.SealedOutputError):
        so.unseal(so.seal(b"s", pub)[:HDR3], sk)


# --- reading old material ----------------------------------------------------------------------


def test_v1_blob_from_the_old_format_still_opens():
    sk = X25519PrivateKey.generate()
    assert so.unseal(_old_v1_blob(b"old", sk), sk) == b"old"


def test_hybrid_key_also_opens_v1_sealed_to_its_x25519_half(v2):
    sk, _ = v2
    assert so.unseal(_old_v1_blob(b"y", sk.x25519), sk) == b"y"


def test_v2_blob_still_opens(v2, monkeypatch):
    sk, pub = v2
    blob = _v2_blob(b"flw_username_SECRET", pub, monkeypatch)
    assert blob[0] == so.V2 and so.SEALABLE_VERSIONS == {so.V3}
    assert so.unseal(blob, sk) == b"flw_username_SECRET"
    again = so.HybridPrivateKey.from_private_bytes(sk.private_bytes_raw())
    assert so.unseal(blob, again) == b"flw_username_SECRET"


@pytest.mark.parametrize(
    "where",
    [
        pytest.param(1, id="ephemeral-x25519-key"),
        pytest.param(1 + so.X25519_LEN + 5, id="mlkem-ciphertext"),
        pytest.param(HDR2 + 3, id="nonce"),
        pytest.param(-1, id="aead-tag"),
    ],
)
def test_v2_tamper_is_refused(where, v2, monkeypatch):
    sk, pub = v2
    blob = bytearray(_v2_blob(b"secret " * 50, pub, monkeypatch))
    blob[where] ^= 0x01
    with pytest.raises((InvalidTag, ValueError)):
        so.unseal(bytes(blob), sk)


def test_v2_needs_the_hybrid_key(v2, v3, monkeypatch):
    _, pub = v2
    blob = _v2_blob(b"secret", pub, monkeypatch)
    with pytest.raises(so.SealedOutputError):
        so.unseal(blob, v3[0])
    with pytest.raises(so.SealedOutputError):
        so.unseal(blob, X25519PrivateKey.generate())


def test_unknown_version_is_refused(v3):
    with pytest.raises(so.SealedOutputError, match="unknown"):
        so.unseal(b"\x09" + b"\x00" * 600, v3[0])
    with pytest.raises(so.SealedOutputError):
        so.unseal(b"", v3[0])
