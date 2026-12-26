"""A docs job asks labs, with the identity GitHub signs for it."""

import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import labs_ai  # noqa: E402


@pytest.fixture
def labs(monkeypatch):
    """Labs, answering from `labs.answers`: a text, or a status to refuse with."""
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://github.test/token?v=1")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "request-token")
    monkeypatch.setattr(labs_ai.time, "sleep", lambda s: None)
    sent, answers = [], []

    def urlopen(request, timeout):
        if request.full_url.startswith("https://github.test/"):
            return io.BytesIO(json.dumps({"value": "signed-identity"}).encode())
        sent.append(request)
        answer = answers.pop(0)
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "", {}, io.BytesIO(b"why"))
        return io.BytesIO(json.dumps({"text": answer}).encode())

    monkeypatch.setattr(labs_ai.urllib.request, "urlopen", urlopen)
    urlopen.sent, urlopen.answers = sent, answers
    return urlopen


def test_it_sends_the_jobs_identity_and_returns_the_answer(labs):
    labs.answers.append(" An answer.\n")
    assert labs_ai.ask("question", "rules") == "An answer."
    assert labs.sent[0].headers["Authorization"] == "Bearer signed-identity"
    assert json.loads(labs.sent[0].data) == {"prompt": "question", "instructions": "rules"}


def test_a_busy_labs_is_tried_again_and_a_refusal_is_not(labs):
    labs.answers += [502, "ok"]
    assert labs_ai.ask("q", "") == "ok"
    labs.answers.append(401)
    with pytest.raises(RuntimeError, match="401: why"):
        labs_ai.ask("q", "")
    assert len(labs.sent) == 3
