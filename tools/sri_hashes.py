"""Fetch every pinned render library and print its Subresource Integrity hash.

    python tools/sri_hashes.py           # print `URL: sha384-...` for each, and whether it matches
    python tools/sri_hashes.py --check   # exit 1 if any pinned hash differs from the live file

The hashes live in ``connect_labs/workflow/sandbox.py`` (``INTEGRITY``) and, written out,
in the run page's templates and ``components/workflow/renderCode.tsx``;
``connect_labs/workflow/tests/test_sandbox_integrity.py`` keeps them all equal. Run this
when you bump a library's version: point the URL constant at the new version, run this,
and paste the new hash everywhere the test names. It reads sandbox.py with ``ast`` and
needs nothing but the standard library (no Django).
"""

from __future__ import annotations

import ast
import base64
import hashlib
import sys
import urllib.request
from pathlib import Path

SANDBOX = Path(__file__).resolve().parent.parent / "connect_labs" / "workflow" / "sandbox.py"


def pinned() -> dict[str, str]:
    """``{url: integrity}`` from sandbox.py's INTEGRITY, resolving the URL constants."""
    tree = ast.parse(SANDBOX.read_text())
    consts: dict[str, str] = {}
    table = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == "INTEGRITY":
                table = node.value
            else:
                try:
                    value = ast.literal_eval(node.value)
                except ValueError:
                    continue
                if isinstance(value, str):
                    consts[name] = value
    if not isinstance(table, ast.Dict):
        raise SystemExit("sandbox.py has no INTEGRITY dict")
    out = {}
    for key, value in zip(table.keys, table.values, strict=True):
        url = consts[key.id] if isinstance(key, ast.Name) else ast.literal_eval(key)
        out[url] = ast.literal_eval(value)
    return out


def sri(url: str) -> str:
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 -- fixed https URLs from sandbox.py
        body = response.read()
    return "sha384-" + base64.b64encode(hashlib.sha384(body).digest()).decode()


def main(argv: list[str]) -> int:
    bad = 0
    for url, expected in pinned().items():
        actual = sri(url)
        ok = actual == expected
        bad += not ok
        print(f"{'ok  ' if ok else 'DIFF'} {url}\n     {actual}" + ("" if ok else f"\n     pinned: {expected}"))
    return 1 if bad and "--check" in argv else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
