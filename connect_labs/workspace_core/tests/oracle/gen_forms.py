"""Write what commcare-core makes of every form in forms.py to ../fixtures/forms_core.json."""

import json
import sys
from collections import defaultdict
from pathlib import Path

from forms import BROKEN, SCENARIOS
from gen import HERE, run


def step(text):
    if text[0] in "+-":
        return {"op": "add" if text[0] == "+" else "delete", "path": text[1:]}
    path, _, value = text.partition("=")
    return {"op": "answer", "path": path, "value": value.replace("~", " ")}


by_tz = defaultdict(list)
for name, s in SCENARIOS.items():
    by_tz[s["tz"]].append(name)
out, bad = {}, 0
for tz, names in by_tz.items():
    cases = [{"form": SCENARIOS[n]["form"], "instances": SCENARIOS[n]["instances"],
              "ops": [step(x) for x in SCENARIOS[n]["steps"]]} for n in names]  # fmt: skip
    for name, got in zip(names, run(cases, tz)):
        s = SCENARIOS[name]
        if "error" in got or any(x != "ok" for x in got["log"]):
            bad += 1
            print(
                "FAILED IN CORE", name, got.get("error"), [(a, b) for a, b in zip(s["steps"], got["log"]) if b != "ok"]
            )
            continue
        choices = [q for q in got["walk"] if "{" in q]
        out[name] = {"form": s["form"], "answers": s["answers"], "tz": tz, "xml": got["xml"], "choices": choices}
Path(sys.argv[1] if len(sys.argv) > 1 else HERE.parent / "fixtures/forms_core.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=1) + "\n"
)
print(len(out), "forms;", bad, "failed")
refused = run([{"form": x, "instances": {}, "ops": [step("/data/x=1")]} for x in BROKEN.values()], "UTC")
for name, got in zip(BROKEN, refused):
    print(name, "->", " ".join(got.get("error", str(got.get("log"))).split())[:160])
if any(got.get("log") == ["ok"] for got in refused):
    sys.exit("a form in BROKEN works in commcare-core: support it and move it to a scenario")
