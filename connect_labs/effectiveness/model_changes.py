#!/usr/bin/env python3
"""What a re-vendor of the CEA models changes, in words a reviewer can check against connect-cea-models' release.

Run as a plain file by ``scripts/cea_models_sync.sh`` after ``effectiveness_vendor``, or by hand from the repository
root (``python3 connect_labs/effectiveness/model_changes.py --base origin/main``). It compares the vendored files at
a git ref (``--base``, default ``origin/main``) with the working tree and prints Markdown for the PR body:

* per model, its version line and every input whose value, type or source changed, with the spec's own "where";
* inputs added or removed;
* each model's headline multiple per country (``cea_models.json``): the median change and the biggest movers.

connect-cea-models changes the models on purpose, so a moved figure is expected. This says what moved, so a person
can tell an intended change (it matches the release notes) from an error. Pure: reads JSON only, no Django.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
from pathlib import Path

DATA = "connect_labs/effectiveness/data"
MODELS = ("chc", "kc", "mbw")
NAMES = {"chc": "CHC", "kc": "Kangaroo Care", "mbw": "MBW"}


def _at(ref: str, path: str) -> dict | None:
    try:
        out = subprocess.run(["git", "show", f"{ref}:{path}"], capture_output=True, text=True, check=True).stdout
    except subprocess.CalledProcessError:
        return None
    return json.loads(out)


def _now(path: str) -> dict | None:
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:.4g}"
    return str(v)


def input_changes(old: dict, new: dict) -> list[str]:
    """One line per input that changed between two specs."""
    a = {i["key"]: i for i in old.get("inputs", [])}
    b = {i["key"]: i for i in new.get("inputs", [])}
    lines = []
    for k in b:
        if k not in a:
            i = b[k]
            lines.append(
                f"- **{i.get('label', k)}** (`{k}`): new, {_fmt(i.get('value'))}. {i.get('where', '')}".rstrip()
            )
            continue
        o, n = a[k], b[k]
        parts = []
        if o.get("value") != n.get("value"):
            parts.append(f"{_fmt(o.get('value'))} → **{_fmt(n.get('value'))}**")
        if o.get("type") != n.get("type"):
            parts.append(f"type: {o.get('type')} → {n.get('type')}")
        if o.get("block") != n.get("block"):
            parts.append(f"moved: {o.get('block')} → {n.get('block')}")
        if parts:
            where = f" Source: {n['where']}" if n.get("where") and n.get("where") != o.get("where") else ""
            lines.append(f"- **{n.get('label', k)}** (`{k}`): {'; '.join(parts)}.{where}")
    for k in a:
        if k not in b:
            lines.append(f"- **{a[k].get('label', k)}** (`{k}`): removed (was {_fmt(a[k].get('value'))}).")
    return lines


def result_changes(old: dict, new: dict, model: str, top: int = 5) -> list[str]:
    """The model's headline multiple per country: the median change and the biggest movers."""
    moves = []
    for iso2, c in new.get("countries", {}).items():
        was = (old.get("countries", {}).get(iso2) or {}).get(model, {}).get("x")
        now = (c.get(model) or {}).get("x")
        if was and now and abs(now / was - 1) > 1e-9:
            moves.append((now / was - 1, c.get("name", iso2), was, now))
    if not moves:
        return []
    med = statistics.median(m[0] for m in moves)
    lines = [f"- Headline multiple moves in {len(moves)} countries; median change {med:+.0%}."]
    for pct, name, was, now in sorted(moves, key=lambda m: -abs(m[0]))[:top]:
        lines.append(f"  - {name}: {was:.1f}x → {now:.1f}x ({pct:+.0%})")
    return lines


def report(base: str) -> str:
    out = []
    old_sum, new_sum = _at(base, f"{DATA}/cea_models.json") or {}, _now(f"{DATA}/cea_models.json") or {}
    for m in MODELS:
        old, new = _at(base, f"{DATA}/{m}.json"), _now(f"{DATA}/{m}.json")
        if not old or not new:
            continue
        inputs, results = input_changes(old, new), result_changes(old_sum, new_sum, m)
        version = (
            f"version {old.get('version')} → **{new.get('version')}**"
            if old.get("version") != new.get("version")
            else f"version {new.get('version')} (unchanged)"
        )
        if not inputs and not results and old.get("version") == new.get("version"):
            continue
        out.append(f"### {NAMES[m]}: {version}")
        out.append("")
        if inputs:
            out.append("Inputs that changed:")
            out.extend(inputs)
            out.append("")
        if results:
            out.append("Results:")
            out.extend(results)
            out.append("")
    if not out:
        return "No model input or headline result changes (only sources, evidence or wording).\n"
    return "\n".join(out).rstrip() + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="origin/main", help="the git ref holding the version being replaced")
    args = ap.parse_args(argv)
    sys.stdout.write(report(args.base))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
