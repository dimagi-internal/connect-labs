"""xpath.py against commcare-core itself.

`fixtures/xpath_core.json` records what commcare-core gave for each expression in `oracle/exprs.py`
(`oracle/gen.py` writes it). The functions are commcare-core's own list, so one it has and we don't
fails here.
"""

import json
import math
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from .. import xpath as X

CORE = json.loads((Path(__file__).parent / "fixtures/xpath_core.json").read_text())
FIRST = CORE["runs"][0]
FUNCTIONS_CORE_REFUSES = {"normalize-space", "last", "name", "local-name", "id", "lang", "substring", "nope"}
#: commcare-core reads these without looking the function up, because that branch never runs. We refuse
#: them when the form is read: a form that names a function CommCare doesn't have is broken.
NEVER_RUN = {"if(true(), 'a', nope())", "true() or nope()", "false() and nope()"}


def cases():
    out = []
    for run in CORE["runs"]:
        changed = {expr: (kind, value) for _fn, expr, kind, value in run["cases"]}
        for fn, expr, kind, value in FIRST["cases"]:
            out.append(pytest.param(run["tz"], run["context"], expr, *changed.get(expr, (kind, value)),
                               id=f"{run['tz']} {run['context']} {expr}"))  # fmt: skip
    return out


def tree(element, types, path=""):
    name = element.tag.split("}")[-1]
    here = f"{path}/{name}"
    return X.Node(name=name, attrs=dict(element.attrib), text=(element.text or "").strip(), dtype=types.get(here, ""),
                  children=[tree(c, types, here) for c in element])  # fmt: skip


def context(tz, place):
    ns = {"x": "http://www.w3.org/2002/xforms"}
    form = ET.fromstring(CORE["form"])
    types = {b.get("nodeset"): b.get("type", "") for b in form.iterfind(".//x:bind", ns)}
    main = X.document(tree(next(iter(form.find(".//x:instance", ns))), types))
    data = main.child("data")
    data.child("hidden").relevant = False
    data.child("b").value = True
    data.child("t").value = "10:20:30.000"
    data.child("g").value = "1.5 2.5 3.45 4.0"
    instances = {k: X.document(tree(ET.fromstring(v), {})) for k, v in CORE["instances"].items()}
    labels = {"hello-label": "Hello there", "x-label": "Ex"}
    choices = {("/data/s1", "x"): "Ex", ("/data/s1", "y"): "Why", ("/data/ms", "y"): "Y"}

    def itext(text_id):
        return labels.get(text_id, f"[itext:{text_id}]")

    def choice_name(value, path, _ctx):
        return choices.get((path, value), "")

    node = data.child("i") if place == "/data/i" else data.named("r")[1].child("n")
    return X.Context(main=main, instances=instances, now=datetime.now(timezone.utc), tz=ZoneInfo(tz), node=node,
                     itext=itext, choice_name=choice_name, here="1.5 2.5 3.0 4.0")  # fmt: skip


@pytest.mark.parametrize("tz,place,expr,kind,value", cases())
def test_same_as_commcare_core(tz, place, expr, kind, value):
    try:
        got = X.unpack(X.evaluate(expr, context(tz, place)))
    except (X.Unsupported, X.EvalError) as exc:
        assert kind == "Error" or (expr in NEVER_RUN and isinstance(exc, X.Unsupported)), exc
        return
    if kind == "Double":
        want = float(value.replace("Infinity", "inf"))
        assert isinstance(got, float) and (
            got == pytest.approx(want, rel=1e-13) or math.isnan(got) and math.isnan(want)
        )
    elif kind == "Boolean":
        assert isinstance(got, bool) and got == (value == "true")
    elif kind == "Date":
        assert isinstance(got, datetime) and abs(got - datetime.fromisoformat(value)) <= timedelta(milliseconds=1)
    elif kind == "Seq":
        assert isinstance(got, X.Sequence) and "".join(f"{v}|" for v in got) == value
    elif kind == "Json":
        assert str(got) == value
    elif "closest-point" in expr:  # its last digits come from Java's own sines
        assert list(map(float, got.split())) == pytest.approx(list(map(float, value.split())), abs=1e-12)
    else:
        assert (kind, got) == ("String", value)


def test_every_function_is_recorded():
    ours = set(X.FUNCTIONS) | set(X.FORM_FUNCTIONS)
    recorded = {fn for fn, *_ in FIRST["cases"]}
    assert ours <= recorded
    assert recorded - ours == FUNCTIONS_CORE_REFUSES | {"instance", "current", "op", "path", "predicates"}
    assert ours == set(X._CALLS) | set(X._LAZY)
