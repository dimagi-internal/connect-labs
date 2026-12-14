"""Labs on an RSA-4096 canopy signing key (PS256), the key it replaces kept verifiable
(``CANOPY_RETIRED_PUBLIC_KEYS``), and the accepted-algorithm policy
(``CANOPY_ACCEPTED_JWS_ALGORITHMS``).
"""

from __future__ import annotations

import os

import jwt
import pytest
from canopy_sdk import consumer, contract
from canopy_sdk.django import conf
from canopy_sdk.host import sign_visitor_assertion
from canopy_sdk.keys import generate_private_key, load_private_key, private_pem, public_jwk, public_pem
from django.core.management import call_command
from django.urls import reverse
from jwt import PyJWK

from connect_labs.embed.keys import ALGORITHMS, verification_key
from connect_labs.embed_example.embedder import Embedder, thumbprint
from connect_labs.labs import canopy

BASE = "https://labs.example.invalid"
CANOPY = f"{BASE}/canopy"


@pytest.fixture(scope="module")
def rsa_key():
    return generate_private_key("PS256")


@pytest.fixture
def old_key():
    return generate_private_key("EdDSA")


@pytest.fixture
def rsa_labs(settings, canopy_agents, rsa_key, old_key):
    settings.LABS_PUBLIC_URL = BASE
    settings.CANOPY_BASE_URL = CANOPY
    settings.CANOPY_APP_NAME = "connect-labs"
    settings.CANOPY_SIGNING_KEY = private_pem(rsa_key)
    settings.CANOPY_RETIRED_PUBLIC_KEYS = f"not a key|{public_pem(old_key)}"
    settings.CANOPY_ACCEPTED_JWS_ALGORITHMS = []
    canopy_agents("ace", acts_as_visitor=True)
    return rsa_key


@pytest.mark.django_db
def test_the_jwks_publishes_the_rsa_key_then_the_retired_one(client, rsa_labs, old_key):
    keys = client.get(reverse("labs:canopy_jwks")).json()["keys"]
    assert [k["kty"] for k in keys] == ["RSA", "OKP"]
    assert keys[0]["alg"] == "PS256" and keys[0]["kid"] == public_jwk(rsa_labs)["kid"]
    assert keys[1]["kid"] == public_jwk(old_key)["kid"]
    assert not contract.PRIVATE_JWK_MEMBERS & set(keys[0])


@pytest.mark.django_db
def test_canopy_verifies_the_new_and_the_retired_keys_assertions(client, rsa_labs, old_key, settings):
    new = sign_visitor_assertion(conf.get_host_config(), "42")
    settings.CANOPY_SIGNING_KEY = private_pem(old_key)
    in_flight = sign_visitor_assertion(conf.get_host_config(), "42")
    settings.CANOPY_SIGNING_KEY = private_pem(rsa_labs)

    keys = [PyJWK.from_dict(k).key for k in client.get(reverse("labs:canopy_jwks")).json()["keys"]]
    for token in (new, in_flight):
        assert consumer.verify_visitor_assertion(token, keys, audience=CANOPY)["sub"] == "42"


@pytest.mark.django_db
def test_the_policy_reaches_the_sdk(rsa_labs, settings):
    assert canopy.host_settings()["ACCEPTED_ALGORITHMS"] is None
    settings.CANOPY_ACCEPTED_JWS_ALGORITHMS = ["PS256"]
    assert conf.get_host_config().accepted_algorithms == ("PS256",)


def test_the_example_embedder_signs_ps256_with_an_rsa_key(rsa_key):
    embedder = Embedder(client_id="x", private_key_pem=private_pem(rsa_key), labs_url=BASE)
    (jwk,) = embedder.jwks()["keys"]
    assert jwk["alg"] == "PS256" and jwk["kid"] == thumbprint(jwk) == contract.jwk_thumbprint(jwk)
    token = embedder.statement("u", "workflow", 1)
    assert jwt.get_unverified_header(token)["alg"] == "PS256"


def test_labs_embed_verifier_takes_an_rsa_4096_ps256_key(rsa_key):
    assert "PS256" in ALGORITHMS
    assert verification_key(public_jwk(rsa_key), "PS256").key_size == 4096


def test_the_command_writes_an_rsa_4096_key_and_prints_only_its_public_half(tmp_path, capsys):
    out = tmp_path / "canopy-signing.pem"
    call_command("canopy_signing_key", "--out", str(out))
    printed = capsys.readouterr().out
    assert "PRIVATE" not in printed and "BEGIN PUBLIC KEY" in printed and "PS256" in printed
    assert oct(os.stat(out).st_mode & 0o777) == "0o600"
    assert load_private_key(out.read_text()).key_size == 4096
