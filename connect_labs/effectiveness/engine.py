"""Run a Connect CEA model's own formulas, as connect-cea-models exports them.

Each model ships as ``data/<model>.json`` (its ``spec.json``): every input with its
default and source, every Model-tab row as an Excel formula over ``i_<input>`` and
``r_<row>`` names, and the results its builder worked out. Labs evaluates those
formulas rather than re-typing the arithmetic, so a model changes here only when
its spec does (``python manage.py effectiveness_vendor``), and a test proves Labs gets the
spec's own results.

**Versions.** What ``data/`` holds is the *live* version, the one every page serves. A *draft* is the same files
vendored from another connect-cea-models ref into ``data/drafts/<name>/`` (``effectiveness_vendor --draft``); a
request reads it only inside ``using(name)``, which every page and tool that runs a model enters when it is asked
for ``model_version=<name>``. Promoting a draft is vendoring its ref as live.

Only arithmetic, comparisons, ``IF``, ``MIN``, ``MAX``, ``SQRT`` and ``ABS`` are
allowed, as in ``tools/export_spec.py`` upstream. A formula is parsed with ``ast``
and walked, never ``eval``-ed.
"""

from __future__ import annotations

import ast
import json
import math
import operator
import re
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).with_name("data")
MODELS = ("chc", "kc", "mbw")

_BIN = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}
_CMP = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
_FN = {"MIN": min, "MAX": max, "SQRT": math.sqrt, "ABS": abs}


#: The model version Labs serves unless a request asks for another: the specs vendored into ``data/``.
LIVE = "live"
#: Draft versions: specs vendored from another connect-cea-models ref (``effectiveness_vendor --draft <name>``), one
#: directory each, with their own SOURCE.json. Viewable next to live; never served unless asked for by name.
DRAFTS = DATA / "drafts"
_DRAFT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

#: The version this request (or task) reads. A context variable, so a draft opened by one request never leaks into
#: another thread's or task's numbers.
_version: ContextVar[str] = ContextVar("cea_model_version", default=LIVE)


class UnknownVersion(ValueError):
    """A model version that does not exist, in words a person can act on (``message``)."""

    def __init__(self, name: str):
        self.message = f"There is no model version called {name!r}. The versions are: {', '.join(versions())}."
        super().__init__(self.message)


def valid_draft_name(name: str) -> bool:
    return bool(_DRAFT_NAME.match(name or "")) and name != LIVE


def versions() -> list[str]:
    """``live`` first, then every draft on disk, by name."""
    drafts = (
        sorted(p.name for p in DRAFTS.iterdir() if p.is_dir() and valid_draft_name(p.name)) if DRAFTS.is_dir() else []
    )
    return [LIVE, *drafts]


def _dir(name: str) -> Path:
    """Where a version's files are. A name is checked against a fixed pattern and the directories that exist, so it
    can never be a path of its own."""
    if name == LIVE:
        return DATA
    # The path comes from a listing of the drafts directory, never from the request: the name only selects one.
    on_disk = {p.name: p for p in DRAFTS.iterdir() if p.is_dir()} if DRAFTS.is_dir() else {}
    found = on_disk.get(name) if valid_draft_name(name) else None
    if found is None or not (found / "SOURCE.json").is_file():
        raise UnknownVersion(name)
    return found


def resolve(name: str | None) -> str:
    """A requested version name, checked: blank is live; an unknown name raises ``UnknownVersion``."""
    name = (name or "").strip() or LIVE
    _dir(name)
    return name


def version() -> str:
    """The model version being read now (``live`` unless inside ``using``)."""
    return _version.get()


@contextmanager
def using(name: str | None):
    """Read the models at version ``name`` (blank: live) inside the block."""
    token = _version.set(resolve(name))
    try:
        yield _version.get()
    finally:
        _version.reset(token)


@lru_cache(maxsize=None)
def _spec(model: str, name: str) -> dict:
    if model not in MODELS:
        raise KeyError(f"unknown model {model!r}")
    # A model name is a key into the fixed tuple MODELS, never part of a path on its own.
    with (_dir(name) / f"{MODELS[MODELS.index(model)]}.json").open(encoding="utf-8") as f:
        return json.load(f)


def spec(model: str) -> dict:
    """A model's vendored spec.json, at the version being read."""
    return _spec(model, version())


@lru_cache(maxsize=None)
def _source(name: str) -> dict:
    with (_dir(name) / "SOURCE.json").open(encoding="utf-8") as f:
        return {**json.load(f), "model_version": name}


def source() -> dict:
    """Which connect-cea-models commit the specs being read came from, and which version (``model_version``)."""
    return _source(version())


def _clear() -> None:
    _spec.cache_clear()
    _source.cache_clear()


#: ``engine.spec.cache_clear()`` / ``engine.source.cache_clear()`` drop every version's cached files.
spec.cache_clear = _clear  # type: ignore[attr-defined]
source.cache_clear = _clear  # type: ignore[attr-defined]


def describe(name: str | None = None) -> dict:
    """One version, for a label: its name, whether it is live, and the commit and ref it came from."""
    name = resolve(name or version())
    src = _source(name)
    return {
        "name": name,
        "live": name == LIVE,
        "commit": src.get("commit"),
        "branch": src.get("branch"),
        "ref": src.get("ref"),
        "label": "Live models" if name == LIVE else f"Draft models: {name}",
    }


def defaults(model: str) -> dict:
    """The model's own input values (its "Current inputs" column)."""
    return {i["key"]: i["value"] for i in spec(model)["inputs"]}


@lru_cache(maxsize=4096)
def _parse(expr: str):
    e = expr.replace("^", "**").replace("<>", "!=")
    e = re.sub(r"(?<![<>!=])=(?!=)", "==", e)
    return ast.parse(e, mode="eval")


def evaluate(expr: str, names: dict):
    """Evaluate one formula over ``names`` (i_* and r_* values)."""

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.Name):
            return names[n.id]
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in _CMP:
            return _CMP[type(n.ops[0])](ev(n.left), ev(n.comparators[0]))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            fn = n.func.id.upper()
            if fn == "IF" and len(n.args) == 3:
                return ev(n.args[1]) if ev(n.args[0]) else ev(n.args[2])
            if fn in _FN:
                return _FN[fn](*[ev(a) for a in n.args])
        raise ValueError(f"unsupported formula element: {ast.dump(n)[:120]}")

    return ev(_parse(expr))


def run(model: str, overrides: dict | None = None, column: str = "model") -> dict:
    """Every Model row for the model's defaults with ``overrides`` applied.

    ``column`` is "model", or "check0"/"check1" for GiveWell's own cases (the grey
    columns), which tests use to prove the formulas give GiveWell's published
    multiples.
    """
    s = spec(model)
    names = {f"i_{k}": v for k, v in {**defaults(model), **(overrides or {})}.items()}
    todo = {}
    for row in s["rows"]:
        if row.get("text"):
            continue
        f = row["formula"] if column == "model" else row["checks"][int(column[-1])]
        if f is None:
            names[f"r_{row['key']}"] = 0  # a blank cell, which a spreadsheet reads as 0
        else:
            todo[row["key"]] = f
    out = {}
    # A result row sits above the rows it reads, so work in dependency order.
    while todo:
        done = []
        for key, f in todo.items():
            try:
                v = f if isinstance(f, (int, float)) else evaluate(f, names)
            except KeyError:
                continue
            names[f"r_{key}"] = out[key] = v
            done.append(key)
        if not done:
            raise ValueError(f"{model}: rows that cannot be worked out: {sorted(todo)}")
        for key in done:
            del todo[key]
    return out


def location_keys(model: str) -> list[str]:
    """The inputs a model sets per place."""
    return [i["key"] for i in spec(model)["inputs"] if i["block"] == "location"]


def country(model: str, iso3: str) -> dict | None:
    """A country's location inputs from the spec (``places``), or None if the model has none for it."""
    return (spec(model).get("places") or {}).get((iso3 or "").upper())


def place_input_sources(model: str, iso3: str) -> dict:
    """Where each of a country's location inputs comes from, as the spec says (connect-cea-models'
    ``input_sources``): ``{key: {"value", "source", "year", "basis", "note"}}``, ``basis`` one of survey, admin,
    modelled, median, default (that repo's README, "Where each place's figures come from"). Empty when the model has
    no figures for the place or the vendored spec predates ``input_sources``. Read-only: the numbers the engine runs
    on are ``country()["inputs"]``.
    """
    return dict((country(model, iso3) or {}).get("input_sources") or {})
