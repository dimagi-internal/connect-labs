"""`POST /ai/docs/`: only a docs job of this repo's main gets an answer."""

import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from connect_labs.ai import calls, docs_views

pytestmark = pytest.mark.django_db

GITHUB = rsa.generate_private_key(public_exponent=65537, key_size=2048)
STRANGER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def asked(monkeypatch):
    questions = []
    keys = SimpleNamespace(get_signing_key_from_jwt=lambda token: SimpleNamespace(key=GITHUB.public_key()))
    monkeypatch.setattr(docs_views, "_github_keys", lambda: keys)

    def run(use, prompt, *, instructions=""):
        questions.append((use, prompt, instructions))
        return "An answer.", True

    monkeypatch.setattr(calls, "run_text", run)
    return questions


def token(key=GITHUB, **claims):
    now = int(time.time())
    job = {"iss": docs_views.ISSUER, "aud": docs_views.AUDIENCE, "iat": now, "exp": now + 300, **docs_views.JOB}
    return jwt.encode({**job, **claims}, key, algorithm="RS256")


def post(client, bearer, body=None):
    headers = {"authorization": f"Bearer {bearer}"} if bearer else {}
    body = {"prompt": "q", "instructions": "rules"} if body is None else body
    return client.post("/ai/docs/", body, content_type="application/json", headers=headers)


def test_the_docs_job_is_answered(client, asked):
    response = post(client, token())
    assert (response.status_code, response.json()) == (200, {"text": "An answer.", "finished": True})
    assert asked == [("docs", "q", "rules")]


def test_an_answer_that_was_cut_off_says_so(client, asked, monkeypatch):
    monkeypatch.setattr(calls, "run_text", lambda *args, **kwargs: ("Pages and pip", False))
    assert post(client, token()).json() == {"text": "Pages and pip", "finished": False}


@pytest.mark.parametrize(
    "claims",
    [
        {"repository": "someone/connect-labs"},
        {"ref": "refs/pull/1/merge"},
        {"environment": "labs"},
        {"environment": None},
        {"aud": "sts.amazonaws.com"},
        {"iss": "https://example.org"},
        {"exp": 1},
        {"key": STRANGER},
    ],
)
def test_any_other_job_is_refused(client, asked, claims):
    assert post(client, token(**claims)).status_code == 401
    assert asked == []


def test_no_token_or_a_broken_one_is_refused(client, asked):
    assert post(client, "").status_code == 401
    assert post(client, "not-a-token").status_code == 401
    assert asked == []


def test_a_bad_question_is_refused_and_a_failed_call_says_so(client, asked, monkeypatch):
    for body in ({}, {"prompt": " "}, {"prompt": ["q"]}, ["q"]):
        assert post(client, token(), body).status_code == 400
    monkeypatch.setattr(docs_views, "MAX_BYTES", 5)
    assert post(client, token()).status_code == 413


def test_a_failed_call_is_a_502(client, asked, monkeypatch):
    def fails(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(calls, "run_text", fails)
    response = post(client, token())
    assert response.status_code == 502 and "TimeoutError" in response.json()["error"]
