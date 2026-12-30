"""The fast tier: the Data page's own API on synthetic data, with no agent turns.

Each check in ``scenarios/fast.yaml`` makes one or two calls and says what a right answer is:

* ``describe``: which relations the selection offers (``has`` / ``lacks``).
* ``offer``: the workflows offered for the program's indicators. ``covers_all`` / ``none`` /
  ``closest_fit`` / ``at_most``; every one offered is then CHOSEN, and must bring ``sem_indicators``.
* ``same``: two queries that must agree, whichever way the number is worked out.
* ``refused``: SQL that must fail with ``code``, and a message containing ``says``.
* ``timed``: a query run ``repeat`` times; the median is what is compared.

A check fails on a wrong answer, or over ``within_ms`` twice running (the server's own time where it reports one,
else the whole call). ``compare`` puts two runs side by side. Only synthetic opportunities
are ever read: a run stops before its first query when the suite names any other.
"""

from __future__ import annotations

import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import yaml

#: Labs-only synthetic opportunities have ids from here up; Connect's own are far below.
SYNTHETIC_FROM = 10_000
#: How much slower than last time is worth saying: both, so noise on a quick call is not.
SLOWER_BY, SLOWER_MS = 1.5, 500


class NotSynthetic(RuntimeError):
    pass


def load(path: Path) -> dict:
    suite = yaml.safe_load(Path(path).read_text())
    ids = [c["id"] for c in suite["checks"]]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate check id")
    for check in suite["checks"]:
        if check["kind"] not in KINDS:
            raise ValueError(f"{check['id']}: unknown kind {check['kind']}")
        if check["over"] not in suite["selections"]:
            raise ValueError(f"{check['id']}: unknown selection {check['over']}")
    for name, chosen in suite["selections"].items():
        scope = chosen.get("workflow") or {}
        numbers = [
            *chosen.get("opportunity_ids", []),
            *chosen.get("program_ids", []),
            *(scope[k] for k in ("opportunity_id", "program_id") if k in scope),
        ]
        if not numbers or min(numbers) < SYNTHETIC_FROM:
            raise NotSynthetic(f"selection {name} is not synthetic data only")
    return suite


def opportunities(suite: dict) -> list[int]:
    """Every opportunity a selection names, to have in the visit cache before anything is timed."""
    return sorted({o for chosen in suite["selections"].values() for o in chosen.get("opportunity_ids", [])})


def _describe(page, chosen, check):
    got = page.post("describe/", chosen)
    if not got.ok:
        return False, _error(got), got.seconds * 1000
    relations = set(got.data.get("relations") or {}) | set((got.data.get("semantic") or {}).get("relations") or {})
    missing = [r for r in check.get("has", []) if r not in relations]
    extra = [r for r in check.get("lacks", []) if r in relations]
    detail = f"missing {missing}" if missing else f"should not have {extra}" if extra else ", ".join(sorted(relations))
    return not (missing or extra), detail, got.seconds * 1000


def _offer(page, chosen, check):
    got = page.post("indicator-workflows/", chosen)
    ms = got.seconds * 1000
    if not got.ok:
        return False, _error(got), ms
    offers = got.data.get("workflows") or []
    named = ", ".join(f"{o['name']} ({len(o['covers'])}/{o['chosen']})" for o in offers) or "none offered"
    if check.get("none"):
        return not offers, named, ms
    if not offers:
        return False, named, ms
    if check.get("covers_all") and len(offers[0]["covers"]) != offers[0]["chosen"]:
        return False, f"does not cover everything chosen: {named}", ms
    if len(offers) > check.get("at_most", len(offers)):
        return False, f"more than {check['at_most']}, though they answer alike: {named}", ms
    if check.get("closest_fit") and offers[0]["also_reads"]:
        return False, f"first offer also reads {offers[0]['also_reads']} others: {named}", ms
    for o in offers:
        taken = page.post("describe/", {"workflow": {"id": o["id"], **o["scope"]}})
        if "sem_indicators" not in ((taken.data.get("semantic") or {}).get("relations") or {}):
            return False, f"{o['name']} was offered but brings no indicators", ms
    return True, named, ms


def _same(page, chosen, check):
    values, ms = [], []
    for key in ("a", "b"):
        got = page.post("query/", {**chosen, "sql": check[key]})
        if not got.ok or not got.data.get("rows"):
            return False, f"{key}: {_error(got)}", got.seconds * 1000
        values.append(got.data["rows"])
        ms.append(_took(got))
    return _agree(*values, check.get("tolerance", 1e-6)), f"{_short(values[0])} / {_short(values[1])}", max(ms)


def _refused(page, chosen, check):
    got = page.post("query/", {**chosen, "sql": check["sql"]})
    code, message = got.data.get("error") or "answered", got.data.get("message") or ""
    ok = code == check["code"] and all(s.lower() in message.lower() for s in check.get("says", []))
    return ok, f"{code}: {message}"[:200], got.seconds * 1000


def _timed(page, chosen, check):
    times = []
    for _ in range(check.get("repeat", 3)):
        got = page.post("query/", {**chosen, "sql": check["sql"]})
        if not got.ok:
            return False, _error(got), got.seconds * 1000
        times.append(_took(got))
    return True, f"{len(times)} runs, {got.data.get('row_count')} rows", statistics.median(times)


KINDS = {"describe": _describe, "offer": _offer, "same": _same, "refused": _refused, "timed": _timed}


def _took(got) -> float:
    return float(got.data.get("elapsed_ms") or got.seconds * 1000)


def _error(got) -> str:
    return f"HTTP {got.status} {got.data.get('error') or ''} {got.data.get('message') or ''}".strip()[:200]


def _short(rows) -> str:
    return json.dumps(rows[0] if len(rows) == 1 else rows[:2], default=str)[:80]


def _agree(a, b, tolerance) -> bool:
    if len(a) != len(b) or any(len(x) != len(y) for x, y in zip(a, b)):
        return False
    for x, y in ((x, y) for r, s in zip(a, b) for x, y in zip(r, s)):
        if x is None or y is None or isinstance(x, str) or isinstance(y, str):
            if x != y:
                return False
        elif abs(float(x) - float(y)) > tolerance:
            return False
    return True


def run(page, suite: dict, only: list[str] | None = None) -> dict:
    """Every check, the light ones two at a time and the ones marked ``heavy`` alone: they
    share a database with the people using Labs, and a crowded one times nothing fairly."""
    checks = [c for c in suite["checks"] if not only or any(c["id"].startswith(o) for o in only)]
    started = time.monotonic()

    def once(check):
        try:
            return KINDS[check["kind"]](page, suite["selections"][check["over"]], check)
        except Exception as e:  # noqa: BLE001 -- a check that could not run is a failed check
            return False, f"{type(e).__name__}: {e}"[:200], 0.0

    def one(check):
        ok, detail, ms = once(check)
        limit = check.get("within_ms")
        if ok and limit and ms > limit:
            # A server just deployed answers its first requests slowly. Slow twice is slow; slow
            # once is said and passes.
            first = ms
            ok, detail, ms = once(check)
            detail = f"{detail} (first try {first:.0f} ms)"
        if ok and limit and ms > limit:
            ok, detail = False, f"took {ms:.0f} ms, over {limit}. {detail}"
        return {"id": check["id"], "about": check.get("about", ""), "ok": ok, "ms": round(ms), "detail": detail}

    with ThreadPoolExecutor(2) as pool:
        done = list(pool.map(one, [c for c in checks if not c.get("heavy")]))
    done += [one(c) for c in checks if c.get("heavy")]
    return {
        "tier": "fast",
        "when": datetime.now(UTC).isoformat(timespec="seconds"),
        "seconds": round(time.monotonic() - started),
        "passed": sum(c["ok"] for c in done),
        "total": len(done),
        "checks": done,
    }


def compare(now: dict, before: dict) -> list[str]:
    """What is different since ``before``: what broke, what was fixed, what got slower or faster."""
    then = {c["id"]: c for c in before.get("checks", [])}
    out = []
    for c in now["checks"]:
        was = then.get(c["id"])
        if was is None:
            out.append(f"new: {c['id']}")
        elif was["ok"] != c["ok"]:
            out.append(f"{'fixed' if c['ok'] else 'BROKE'}: {c['id']} ({c['detail']})")
        elif c["ok"] and abs(c["ms"] - was["ms"]) >= SLOWER_MS:
            quick, slow = sorted((c["ms"], was["ms"]))
            if slow >= SLOWER_BY * max(quick, 1):
                word = "slower" if c["ms"] > was["ms"] else "faster"
                out.append(f"{word}: {c['id']} {was['ms']} -> {c['ms']} ms")
    return out


def text(result: dict) -> str:
    lines = [f"{result['passed']} of {result['total']} passed in {result['seconds']} s"]
    lines += [f"{'ok  ' if c['ok'] else 'FAIL'} {c['ms']:>6} ms  {c['id']}: {c['detail']}" for c in result["checks"]]
    return "\n".join(lines)
