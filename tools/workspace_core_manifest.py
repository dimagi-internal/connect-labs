#!/usr/bin/env python3
"""Print the sha256 manifest of the shared workspace core (stdlib only).

Labs is the canonical home of the core (connect_labs/workspace_core/VENDORING.md); a
system that vendors it (the CommCare HQ fork) copies the files at a pinned labs commit
and checks its copies against this manifest. Keys are paths RELATIVE TO THE CORE, so
the same manifest describes a copy living anywhere:

    py/contract.py                 connect_labs/workspace_core/contract.py
    ts/sandbox/routeEngine.ts      components/workspace_core/sandbox/routeEngine.ts

Usage:
    tools/workspace_core_manifest.py                  # labs' copy, from the repo root
    tools/workspace_core_manifest.py --json           # the same, as JSON
    tools/workspace_core_manifest.py --py-dir corehq/apps/workspace/core \\
        --ts-dir corehq/apps/workspace/static/workspace/core --check labs.manifest
                                                      # a vendored copy, against labs'

`--check FILE` compares against a manifest this script printed and exits 1 naming
every file that differs, is missing, or is extra. It is the whole of the tooling: no
sync, no live dependency.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY_DIR = ROOT / "connect_labs" / "workspace_core"
TS_DIR = ROOT / "components" / "workspace_core"

# What the core is: source, its tests and its vendoring notes. Caches and anything
# else that happens to sit in the folders are not.
PY_SUFFIXES = {".py", ".md"}
TS_SUFFIXES = {".ts", ".tsx", ".js"}


def _files(base: Path, prefix: str, suffixes: set[str]) -> dict[str, Path]:
    if not base.is_dir():
        raise SystemExit(f"workspace_core_manifest: no such directory: {base}")
    out = {}
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        rel = path.relative_to(base)
        if "__pycache__" in rel.parts or "node_modules" in rel.parts:
            continue
        out[f"{prefix}/{rel.as_posix()}"] = path
    return out


def manifest(py_dir: Path = PY_DIR, ts_dir: Path = TS_DIR) -> dict[str, str]:
    files = {**_files(py_dir, "py", PY_SUFFIXES), **_files(ts_dir, "ts", TS_SUFFIXES)}
    return {key: hashlib.sha256(path.read_bytes()).hexdigest() for key, path in sorted(files.items())}


def parse(text: str) -> dict[str, str]:
    text = text.strip()
    if text.startswith("{"):
        return json.loads(text)
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, key = line.split(None, 1)
        out[key] = digest
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--py-dir", type=Path, default=PY_DIR)
    ap.add_argument("--ts-dir", type=Path, default=TS_DIR)
    ap.add_argument("--json", action="store_true", help="print JSON instead of sha256sum-style lines")
    ap.add_argument("--check", type=Path, metavar="FILE", help="compare against a printed manifest")
    args = ap.parse_args(argv)

    got = manifest(args.py_dir, args.ts_dir)
    if args.check:
        want = parse(args.check.read_text())
        problems = []
        for key in sorted(set(want) | set(got)):
            if key not in got:
                problems.append(f"missing  {key}")
            elif key not in want:
                problems.append(f"extra    {key}")
            elif got[key] != want[key]:
                problems.append(f"differs  {key}")
        for p in problems:
            print(p)
        print(f"{len(got)} files, {len(problems)} differ from {args.check}")
        return 1 if problems else 0
    if args.json:
        print(json.dumps(got, indent=2))
    else:
        for key, digest in got.items():
            print(f"{digest}  {key}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
