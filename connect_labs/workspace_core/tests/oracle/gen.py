"""Write what commcare-core gives for every expression in exprs.py to ../fixtures/xpath_core.json."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from exprs import CASES, CTX, FORM, INST

HERE = Path(__file__).resolve().parent
#: Where the expressions run: the plain case, a time zone that isn't a whole hour from UTC, and inside
#: the second entry of a repeat.
RUNS = [("UTC", CTX), ("Asia/Kolkata", CTX), ("UTC", "/data/r[2]/n")]


def run(cases, tz="UTC"):
    with tempfile.TemporaryDirectory() as tmp:
        given, got = Path(tmp, "in.json"), Path(tmp, "out.json")
        given.write_text(json.dumps(cases))
        cp = f"{os.environ['ORACLE_JARS']}:{os.environ.get('ORACLE_CLASSES', HERE)}"
        subprocess.run(
            ["java", f"-Duser.timezone={tz}", "-cp", cp, "Oracle", given, got], check=True, stderr=subprocess.DEVNULL
        )
        return json.loads(got.read_text())


if __name__ == "__main__":
    flat = [(fn, expr) for fn, exprs in CASES.items() for expr in exprs]
    out, first = [], None
    for tz, context in RUNS:
        got = run([{"form": FORM, "instances": INST, "exprs": [[context, e] for _, e in flat]}], tz)[0]
        if "error" in got:
            sys.exit(got["error"])
        rows = [[fn, e, x[0], x[1] if len(x) > 1 else ""] for (fn, e), x in zip(flat, got["exprs"])]
        # the later runs keep only what they give differently
        out.append(
            {
                "tz": tz,
                "context": context,
                "cases": rows if first is None else [r for r, f in zip(rows, first) if r != f],
            }
        )
        first = first or rows
    text = json.dumps({"form": FORM, "instances": INST, "runs": out}, ensure_ascii=False, indent=0)
    Path(sys.argv[1] if len(sys.argv) > 1 else HERE.parent / "fixtures/xpath_core.json").write_text(text + "\n")
    print([len(r["cases"]) for r in out])
