#!/usr/bin/env python3
"""Ask a person for a one-hour, no-user-visit labs token, from an agent that is NOT on their computer.

`setup_labs_token.py --temporary` sends the token back to 127.0.0.1, so it only works when the
person's browser and the agent share a machine. This is for the other case (a cloud runner, a
remote box): the agent asks with its own labs token, the person approves on a labs page signed in
as themselves, and the token comes back sealed to a key only this script holds.

    request_agent_token.py ask <labs_base_url> --reason "what you will read, and why" [--level full]
        Prints the approval link for the person (stdout: one JSON line with `ref` and `approve_url`).
        Keeps the private half of a fresh key in a 0600 state file. The reason is one plain
        sentence of at most 200 characters. Asking again in the same session replaces your last
        unanswered request, and the old link leads to the new one. Asking a different person?
        Pass `--replaces none`, or their link would open the other person's request.

    request_agent_token.py collect <ref> [--output PATH] [--wait SECONDS]
        Waits for the answer. On approval writes the token to PATH (0600) and prints only the path.
        Exit 0 approved, 4 still pending, 3 declined, expired or replaced, 1 other failure.

With `--prove-runner`, on a runner with an approved canopy device key, the request is signed
with it (`canopy vault runner-proof`) and the person's page says which runner asked; otherwise it
shows as not verified. Off by default: it shares the runner's name with labs.
The agent's own labs token is read from $LABS_MCP_TOKEN (or --token-file). The default level is
no-user-visit (it never sees a real visit row); `--level full` asks for everything the person can
do. The person's passkey, through canopy, is needed for either. The token lasts one hour. Never
print the token; delete the file when the job is done.

The key is a fresh RSA-4096 pair (sealed-output v3: RSA-OAEP-4096/SHA-256 wrapping a
ChaCha20-Poly1305 key); labs refuses a key of any version its sealing policy does not allow. The
private half waits between `ask` and `collect` in the 0600 state file as PKCS#8 PEM, and the file
is deleted once the request is answered. This script stands alone (no repo checkout needed), so it
carries its own copy of the v3 open; it needs only the `cryptography` package. It still opens v2/v1
from a state file an older copy of it wrote (v2 then needs cryptography 47+, for ML-KEM-768).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# Must match connect_labs/utils/sealed_output.py (labs seals v3; v1/v2 only opened here).
V1, V2, V3 = 1, 2, 3
INFO_V1 = b"connect-labs sealed-output v1"
INFO_V2 = b"connect-labs sealed-output v2 X25519+ML-KEM-768 HKDF-SHA256 ChaCha20-Poly1305"
INFO_V3 = b"connect-labs sealed-output v3 RSA-OAEP-4096-SHA256 ChaCha20-Poly1305"
X25519_LEN, MLKEM_SEED_LEN, MLKEM_CT_LEN, NONCE_LEN, TAG_LEN = 32, 64, 1088, 12, 16
RSA_BITS, RSA_E, FP_LEN = 4096, 65537, 32
V3_HEADER_LEN = 1 + FP_LEN + RSA_BITS // 8
STATE_DIR = Path(os.environ.get("LABS_AGENT_REQUEST_DIR", Path.home() / ".labs-agent-request"))
POLL_SECONDS = 3
REASON_MAX = 200  # connect_labs/mcp/agent_requests.py refuses a longer one
LEVELS = {"no-user-visit": "no-uservisit-data", "full": "full"}


def _own_token(token_file: str | None) -> str:
    raw = Path(token_file).read_text().strip() if token_file else os.environ.get("LABS_MCP_TOKEN", "").strip()
    if not raw:
        sys.exit("No labs token of your own: set LABS_MCP_TOKEN or pass --token-file.")
    return raw


def _runner_proof(url: str, data: bytes) -> dict:
    """The header proving this request came from an approved canopy runner, or {}.

    `canopy vault runner-proof` signs the URL and a digest of exactly these bytes with this
    machine's approved device key; labs asks canopy who that is and shows the person. Without
    one (no canopy CLI, no enrolled key) the request still goes, and the person sees it as not
    verified."""
    exe = os.environ.get("CANOPY_BIN") or shutil.which("canopy")
    if not exe:
        print("No canopy CLI here: the request will show as not verified.", file=sys.stderr)
        return {}
    with tempfile.TemporaryDirectory(prefix="labs-body-") as tmp:
        body_file = Path(tmp) / "body"
        body_file.write_bytes(data)
        done = subprocess.run(
            [exe, "vault", "runner-proof", "--url", url, "--body-file", str(body_file)],
            capture_output=True,
            text=True,
            timeout=60,
        )
    name, _, value = done.stdout.strip().partition(": ")
    if done.returncode != 0 or not value:
        print(
            f"No runner proof ({done.stderr.strip()[:200]}): the request will show as not verified.", file=sys.stderr
        )
        return {}
    return {name: value}


def _post(url: str, token: str, body: dict | None = None, *, prove_runner: bool = False) -> tuple[int, dict]:
    data = json.dumps(body or {}).encode()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if prove_runner:
        headers.update(_runner_proof(url, data))
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)


def _new_key() -> tuple[bytes, str]:
    """A fresh RSA-4096 key: (private as PKCS#8 PEM, recipient = b64 of the DER SPKI)."""
    sk = rsa.generate_private_key(public_exponent=RSA_E, key_size=RSA_BITS)
    pem = sk.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    spki = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return pem, base64.b64encode(spki).decode()


def _open_v3(blob: bytes, pem: bytes) -> bytes:
    sk = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(sk, rsa.RSAPrivateKey) or sk.key_size != RSA_BITS:
        raise ValueError("a v3 blob needs the RSA-4096 private key")
    if len(blob) < V3_HEADER_LEN + NONCE_LEN + TAG_LEN:
        raise ValueError("sealed output is truncated")
    header = blob[:V3_HEADER_LEN]
    spki = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if header[1 : 1 + FP_LEN] != hashlib.sha256(spki).digest():
        raise ValueError("sealed to a different key")
    oaep = padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=INFO_V3)
    data_key = sk.decrypt(header[1 + FP_LEN :], oaep)
    nonce, ct = blob[V3_HEADER_LEN : V3_HEADER_LEN + NONCE_LEN], blob[V3_HEADER_LEN + NONCE_LEN :]
    return ChaCha20Poly1305(data_key).decrypt(nonce, ct, header)


def _unseal(blob: bytes, private: bytes) -> bytes:
    """Open a sealed-output blob. ``private`` is the PEM this script saves (v3), or the raw bytes an
    older copy saved: 96 hybrid bytes (v2) or 32 X25519 bytes (v1). Labs seals only v3 now."""
    if not blob or blob[0] not in (V1, V2, V3):
        raise ValueError("unknown sealed-output version")
    if blob[0] == V3:
        if not private.startswith(b"-----BEGIN"):
            raise ValueError("a v3 blob needs the RSA-4096 private key")
        return zlib.decompress(_open_v3(blob, private))
    if private.startswith(b"-----BEGIN"):
        raise ValueError(f"a v{blob[0]} blob needs the X25519 key an older copy of this script saved")
    x_sk = X25519PrivateKey.from_private_bytes(private[:X25519_LEN])
    rpk_x = x_sk.public_key().public_bytes_raw()
    if blob[0] == V1:
        epk, nonce, ct = blob[1:33], blob[33:45], blob[45:]
        shared = x_sk.exchange(X25519PublicKey.from_public_bytes(epk))
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk + rpk_x, info=INFO_V1).derive(shared)
        return zlib.decompress(ChaCha20Poly1305(key).decrypt(nonce, ct, bytes([V1])))
    if len(private) != X25519_LEN + MLKEM_SEED_LEN:
        raise ValueError("a v2 (X25519+ML-KEM-768) blob needs the hybrid private key")
    try:
        from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey
    except ImportError:  # pragma: no cover - an old cryptography
        raise ValueError("opening a v2 blob needs cryptography 47 or newer (ML-KEM-768)") from None
    pq_sk = MLKEM768PrivateKey.from_seed_bytes(private[X25519_LEN:])
    hdr_len = 1 + X25519_LEN + MLKEM_CT_LEN
    if len(blob) < hdr_len + NONCE_LEN + TAG_LEN:
        raise ValueError("sealed output is truncated")
    header, epk, mlkem_ct = blob[:hdr_len], blob[1 : 1 + X25519_LEN], blob[1 + X25519_LEN : hdr_len]
    nonce, ct = blob[hdr_len : hdr_len + NONCE_LEN], blob[hdr_len + NONCE_LEN :]
    ss_x = x_sk.exchange(X25519PublicKey.from_public_bytes(epk))
    ss_pq = pq_sk.decapsulate(mlkem_ct)
    rpk_pq = pq_sk.public_key().public_bytes_raw()
    transcript = bytes([V2]) + epk + mlkem_ct + hashlib.sha256(rpk_x).digest() + hashlib.sha256(rpk_pq).digest()
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=hashlib.sha256(transcript).digest(), info=INFO_V2).derive(
        ss_x + ss_pq
    )
    return zlib.decompress(ChaCha20Poly1305(key).decrypt(nonce, ct, header))


def _last_ref(base: str) -> str:
    """The request this same session made last on this labs and has not seen answered, or ""."""
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if not session or not STATE_DIR.is_dir():
        return ""
    for path in sorted(STATE_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if state.get("session") == session and state.get("base") == base:
            return path.stem
    return ""


def ask(args) -> int:
    reason = " ".join(args.reason.split())
    if not 0 < len(reason) <= REASON_MAX:
        sys.exit(f"The reason is {len(reason)} characters; write 1 to {REASON_MAX}. Nothing was sent.")
    private_pem, public = _new_key()
    base = args.labs_base_url.rstrip("/")
    asked = {"reason": reason, "recipient_key": public, "scope": LEVELS[args.level]}
    replaces = _last_ref(base) if args.replaces is None else args.replaces
    if replaces and replaces != "none":
        asked["replaces"] = replaces
    status, body = _post(
        f"{base}/mcp/admin/agent-requests/",
        _own_token(args.token_file),
        asked,
        prove_runner=args.prove_runner,
    )
    if status != 201:
        message = (body.get("error") or {}).get("message", "")
        sys.exit(f"Labs refused the request ({status}): {message}")
    _write_private(
        STATE_DIR / f"{body['ref']}.json",
        json.dumps(
            {
                "base": base,
                "private_key_pem": private_pem.decode(),
                "session": os.environ.get("CLAUDE_CODE_SESSION_ID", ""),
            }
        ),
    )
    print(json.dumps({"ref": body["ref"], "approve_url": body["approve_url"], "expires_at": body["expires_at"]}))
    return 0


def collect(args) -> int:
    state_path = STATE_DIR / f"{args.ref}.json"
    if not state_path.exists():
        sys.exit(f"No saved request {args.ref!r} on this computer: ask again.")
    state = json.loads(state_path.read_text())
    # A state file from an older copy of this script holds raw key bytes under "private_key".
    private = (
        state["private_key_pem"].encode() if "private_key_pem" in state else base64.b64decode(state["private_key"])
    )
    token = _own_token(args.token_file)
    deadline = time.monotonic() + max(args.wait, 0)
    while True:
        status, body = _post(f"{state['base']}/mcp/admin/agent-requests/{args.ref}/claim/", token)
        if status == 404:
            sys.exit("Labs has no such request for this account: ask again.")
        if status != 200:
            sys.exit(f"Labs answered {status} while collecting.")
        answer = body.get("status")
        if answer == "approved":
            plain = _unseal(base64.b64decode(body["sealed_token"]), private).decode()
            out = Path(args.output) if args.output else Path(tempfile.mkdtemp(prefix="labs-token-")) / "token"
            _write_private(out, plain)
            state_path.unlink(missing_ok=True)
            print(str(out))
            return 0
        if answer in ("declined", "expired", "replaced", "claimed"):
            state_path.unlink(missing_ok=True)
            print(f"Request {answer}.", file=sys.stderr)
            return 3
        if time.monotonic() >= deadline:
            print("Still waiting for the person.", file=sys.stderr)
            return 4
        time.sleep(POLL_SECONDS)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ask = sub.add_parser("ask", help="create the request and print the approval link")
    p_ask.add_argument("labs_base_url")
    p_ask.add_argument(
        "--reason", required=True, help="what you will read and why, at most 200 characters (shown to the person)"
    )
    p_ask.add_argument("--level", choices=sorted(LEVELS), default="no-user-visit", help="default: no-user-visit")
    p_ask.add_argument(
        "--replaces",
        metavar="REF",
        help="your earlier request to the SAME person, whose link then opens this one (default: the last "
        "unanswered one from this session; `none` when asking someone else)",
    )
    p_ask.add_argument("--token-file", help="a file holding the agent's own labs token (default: $LABS_MCP_TOKEN)")
    p_ask.add_argument(
        "--prove-runner",
        action="store_true",
        help="sign the request with this runner's approved canopy device key, so the person's page names the "
        "runner (shares the runner's name and the agent it serves with labs). Off by default.",
    )
    p_ask.set_defaults(func=ask)
    p_collect = sub.add_parser("collect", help="wait for the answer and write the token to a private file")
    p_collect.add_argument("ref")
    p_collect.add_argument("--output", help="where to write the token (default: a new private file)")
    p_collect.add_argument("--wait", type=int, default=240, help="seconds to wait for the person (default 240)")
    p_collect.add_argument("--token-file", help="a file holding the agent's own labs token (default: $LABS_MCP_TOKEN)")
    p_collect.set_defaults(func=collect)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
