"""run_sealed: the plaintext never reaches stdout; only the recipient can open it."""

import base64
import io
import sys

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from django.core.management import call_command
from django.core.management.base import CommandError

from connect_labs.utils import sealed_output as so

_KEYS: list = []


def _keypair():
    """An RSA-4096 (v3) keypair; two are made once and reused, since RSA keygen is slow."""
    if len(_KEYS) < 2:
        _KEYS.append(so.generate_keypair())
        return _KEYS[-1]
    _KEYS.reverse()
    return _KEYS[0]


def _classic_recipient():
    return base64.b64encode(X25519PrivateKey.generate().public_key().public_bytes_raw()).decode()


def _hybrid_recipient():
    return so.generate_keypair(so.V2)[1]


def _run(capsys, monkeypatch, *wrapped):
    sk, pub = _keypair()
    out = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", out)
    code = 0
    try:
        call_command("run_sealed", "--recipient", pub, "--", *wrapped)
    except SystemExit as exc:
        code = exc.code
    printed = out.getvalue() + capsys.readouterr().out
    return sk, printed, code


def test_round_trip_and_no_plaintext(capsys, monkeypatch):
    sk, printed, code = _run(capsys, monkeypatch, "shell", "-c", "print('flw_username_SECRET_ROW')")
    assert code == 0
    assert "flw_username_SECRET_ROW" not in printed
    assert so.BEGIN_MARKER in printed and so.END_MARKER in printed
    assert "flw_username_SECRET_ROW" in so.unseal(so.read_envelope(printed), sk).decode()


def test_traceback_is_sealed_and_exit_code_kept(capsys, monkeypatch):
    sk, printed, code = _run(capsys, monkeypatch, "shell", "-c", "raise ValueError('visit_value_SECRET')")
    assert code == 1
    assert "visit_value_SECRET" not in printed
    assert "visit_value_SECRET" in so.unseal(so.read_envelope(printed), sk).decode()


def test_other_key_cannot_open():
    _, pub = _keypair()
    other, _ = _keypair()
    with pytest.raises(Exception):
        so.unseal(so.seal(b"x", pub), other)


def test_envelope_survives_actions_log_prefixes():
    sk, pub = _keypair()
    payload = b"row\n" * 5000
    lines = so.envelope_lines(so.seal(payload, pub), plaintext_bytes=len(payload), plaintext_lines=5000)
    log = "\n".join(f"Run management command\tRun command\t2026-10-29T12:00:00.0000000Z {ln}" for ln in lines)
    assert so.unseal(so.read_envelope(log), sk) == payload


def test_rsa_recipient_gets_a_v3_envelope(capsys, monkeypatch):
    sk, printed, code = _run(capsys, monkeypatch, "shell", "-c", "print('visit_value_SECRET')")
    assert code == 0
    assert "visit_value_SECRET" not in printed
    assert f"{so.BEGIN_MARKER} v3 " in printed
    assert "visit_value_SECRET" in so.unseal(so.read_envelope(printed), sk).decode()


@pytest.mark.parametrize("recipient", [_classic_recipient, _hybrid_recipient], ids=["v1-x25519", "v2-hybrid"])
def test_a_recipient_the_policy_does_not_allow_is_refused_before_anything_runs(capsys, monkeypatch, recipient):
    """Only SEALABLE_VERSIONS (v3, RSA-4096) is sealed to: an older key is refused, and the
    wrapped command never runs, so nothing is printed sealed or otherwise."""
    out = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", out)
    with pytest.raises(CommandError, match="is refused"):
        call_command("run_sealed", "--recipient", recipient(), "--", "shell", "-c", "print('RAN')")
    printed = out.getvalue() + capsys.readouterr().out
    assert "RAN" not in printed and so.BEGIN_MARKER not in printed


def test_workflow_accepts_exactly_the_sealable_recipients():
    """The workflow's grep is the sealable version's recipient regex, verbatim: switching the
    policy without the workflow (or the reverse) fails here."""
    import re
    from pathlib import Path

    wf = (Path(__file__).resolve().parents[3] / ".github/workflows/run-labs-command.yml").read_text()
    pattern = re.search(r"grep -Eq '([^']+)'", wf).group(1)
    assert {pattern} == {so.ALGORITHMS[v].recipient_re.pattern for v in so.SEALABLE_VERSIONS}
    assert re.fullmatch(pattern, _keypair()[1])
    for refused in (_classic_recipient(), _hybrid_recipient(), "not-a-key"):
        assert not re.fullmatch(pattern, refused)


def test_bad_recipient_refused():
    with pytest.raises(CommandError):
        call_command("run_sealed", "--recipient", "not-a-key", "--", "check")


def test_workflow_never_prints_raw_task_output():
    """run-labs-command.yml: sealed with a recipient, sizes only without one."""
    from pathlib import Path

    wf = (Path(__file__).resolve().parents[3] / ".github/workflows/run-labs-command.yml").read_text()
    assert "run_sealed" in wf and "recipient" in wf
    assert 'echo "${OUT' not in wf and 'cat "$OUT_FILE"' not in wf
    assert "--output text" not in wf.split("get-log-events", 1)[1].split("\n", 3)[0]
