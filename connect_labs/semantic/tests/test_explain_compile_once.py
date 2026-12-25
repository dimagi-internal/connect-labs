"""Explaining many indicators compiles the registry once (connect-labs#3726).

`compile_indicator_sql` is registry-wide and indicator-independent; compiling it per
indicator made a whole-registry indicator-definitions request burn ~80s of web CPU."""

from pathlib import Path

import pytest

from connect_labs.semantic import explain as explain_mod
from connect_labs.semantic.explain import UnknownIndicator, explain, explainer
from connect_labs.utils import fast_yaml

KMC = Path(explain_mod.__file__).parent / "registry" / "kmc"


@pytest.fixture(scope="module")
def kmc():
    props = fast_yaml.safe_load((KMC / "properties.yml").read_text())
    reg = fast_yaml.safe_load((KMC / "indicators.yml").read_text())
    inds = [(m.get("meta") or {}).get("indicator") for m in reg["measures"] if (m.get("meta") or {}).get("indicator")]
    return props, reg, inds


def _counting(monkeypatch):
    calls = []
    real = explain_mod.compile_indicator_sql

    def counted(*a, **kw):
        calls.append(1)
        return real(*a, **kw)

    monkeypatch.setattr(explain_mod, "compile_indicator_sql", counted)
    return calls


@pytest.mark.parametrize("scope", ["programme", "opportunity"])
def test_explainer_output_is_identical_to_explain_per_indicator(kmc, scope):
    props, reg, inds = kmc
    one = explainer(props, reg, scope=scope)
    for ind in inds:
        assert one(ind) == explain(props, reg, ind, scope=scope)


def test_explainer_compiles_the_registry_once_for_every_indicator(kmc, monkeypatch):
    props, reg, inds = kmc
    assert len(inds) > 1
    calls = _counting(monkeypatch)
    one = explainer(props, reg)
    for ind in inds:
        one(ind)
    assert len(calls) == 1


def test_an_unknown_indicator_still_raises_and_compiles_nothing(kmc, monkeypatch):
    props, reg, _ = kmc
    calls = _counting(monkeypatch)
    with pytest.raises(UnknownIndicator):
        explainer(props, reg)("no_such_indicator")
    assert calls == []
