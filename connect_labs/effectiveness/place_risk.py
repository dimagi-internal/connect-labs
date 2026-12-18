"""A model input that is a risk, scaled to how risky a place is: one rule for every page that values a place.

Kangaroo Care's baseline risk (``post_ref``, the 28-day death risk of an enrolled small baby) is one number in the
model, but cost-effectiveness is proportional to it, so the same programme is worth more where small babies are
likelier to die. Market size and the Workspace size a market with it, and the delivered-opportunity ranking
(Implementations) values each delivery with it, at the newborn mortality of the places its visits fell in (owner
decision, 2026-12-02).

The rule (owner decision, 2026-12-09): where the published model sets a country's own risk, that figure is the
country's; everywhere else the risk is 4 times the place's newborn mortality (per 1,000 live births, so 4 x 30 =
12%). A place inside a country the model sets is scaled from the country's own figure by its newborn mortality over
the country's. Since KC 1.1 the model's cases name only Uganda, so Nigeria and Liberia follow the 4 x rule (owner
decision, 2026-12-15).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PlaceRisk:
    """A model input that is a risk, and the baseline measure that says how risky a place is."""

    input: str
    measure: str
    #: The value of ``measure`` at which the model's own input is right (it is that input's published value), for
    #: a country the model does not set: the risk at a place is the model's input x the place's measure / this.
    reference: float
    label: str


#: What Labs falls back to when the vendored KC spec carries no ``place_rule`` (a draft version, or a spec from before
#: connect-cea-models#17): the owner's rule as of 15 Dec 2026.
_FALLBACK_RULE = {"input": "post_ref", "measure": "nmr", "multiple": 4.0, "per": 1000, "model_sets": {"UGA": 0.096}}


def _kc_rule() -> dict:
    """The KC risk-by-place rule as the published model states it (``place_rule`` in kc/spec.json, written by the KC
    builder in connect-cea-models since #17), else the fallback. The model is the source; Labs keeps no copy."""
    from connect_labs.effectiveness import engine

    try:
        rule = engine.spec("kc").get("place_rule")
    except (KeyError, OSError, ValueError):
        rule = None
    return {**_FALLBACK_RULE, **(rule or {})}


_RULE = _kc_rule()

#: The agreed rule's multiple: a small baby's risk is this many times the place's newborn mortality (per ``per``).
KC_RISK_MULTIPLE = float(_RULE["multiple"])

#: Kangaroo Care's ``post_ref`` (13%) at 4 times the newborn mortality holds where the mortality is 13 / 4 x 10 =
#: 32.5 per 1,000, so ``0.13 x NMR / 32.5`` is ``4 x NMR / 1,000`` everywhere the model sets no figure.
PLACE_RISK = {
    "kc": PlaceRisk(
        _RULE["input"],
        _RULE["measure"],
        float(_RULE.get("reference") or 0.13 * float(_RULE["per"]) / KC_RISK_MULTIPLE),
        "newborn mortality",
    )
}

#: The countries whose risk the published model sets itself, read from the model's ``place_rule``: 9.6% for Uganda
#: (babies under 2,000 g after going home, Nsubuga 2024). KC 1.0 also named Nigeria (18%) and Liberia (15.2%).
MODEL_SETS = {"kc": {k: float(v) for k, v in _RULE["model_sets"].items()}}


def _published_nmr(iso3: str) -> float | None:
    """The published models' own national newborn mortality (UN IGME, vendored in MBW's spec), or None."""
    from connect_labs.effectiveness import sources

    fig = sources._figure("igme", "kc", iso3 or "")
    return (fig or {}).get("values", {}).get("nmr") or None


def national_nmr(iso3: str, held: float | None = None, *, from_store: bool = False) -> float | None:
    """A country's newborn mortality (per 1,000 live births): the one accessor every surface reads it through.

    Two stores hold national UN IGME newborn mortality: the vendored model spec (what Rank, Results and Compare read)
    and the Labs indicators database (what Market size, the Workspace and Implementation read, ``baseline``). The
    vendored spec wins: it is the figure the published model runs at, the one Uganda's own risk is read against
    (``reference``), and the one a reader can check in connect-cea-models; the database is fresher (it can hold a
    later year of the same series), but a fresher figure is the data source picker's job (``sources``: newest,
    projected), named as such, not something a page picks up silently. So a country's Kangaroo Care multiple is the
    same on Rank countries and on Market size.

    ``held`` is the database's figure, None where the caller reads none. A caller that reads the database
    (``baseline``) passes it with ``from_store=True``: the published figure then replaces it, and a country the
    database holds nothing for keeps nothing (sized at the model's own risk and saying so, as before), so the switch of
    store moves a figure but never adds or drops a country. Without ``from_store`` the published figure, else
    ``held``."""
    if from_store and held is None:
        return None
    return _published_nmr(iso3) or held


def reference(model: str, iso3: str | None = None, family: str = "igme") -> float | None:
    """The measure at which the model's own input holds, at a place in ``iso3``. For a country the model sets, it
    is the country's newborn mortality on ``family`` (the models' own UN IGME figure by default) x the model's
    input / the country's figure, so the country comes out at its own figure on any source and its places keep
    their pattern; elsewhere it is ``PLACE_RISK``'s. None for a model with no place risk."""
    risk = PLACE_RISK.get(model)
    if risk is None:
        return None
    own = MODEL_SETS.get(model, {}).get(iso3 or "")
    if own is None:
        return risk.reference
    from connect_labs.effectiveness import engine, sources

    fig = sources._figure(family, model, iso3)
    national = (fig or {}).get("values", {}).get(risk.measure)
    if not national:
        return risk.reference
    return engine.defaults(model)[risk.input] * national / own


def at(model: str, default: float, measure_value: float, reference_value: float) -> float:
    """THE rule, the one place it is written: the model's risk input at a place is its own input (``default``) x the
    place's measure / the reference that measure is read against. With the reference ``reference`` gives, that is the
    published model's own figure where it sets the country and 4 x newborn mortality elsewhere. Every page and tool
    that values Kangaroo Care at a place (Results, Rank, Compare, Market size, Implementation, the MCP tools) asks
    this; ``test_one_kc_rule`` fails if one works it out inline. ``reference_value`` is a source's own reference
    (``sources.kc_reference``) when the measure is on another source."""
    if model not in PLACE_RISK:
        raise ValueError(f"{model} has no risk by place")
    return default * measure_value / reference_value


def scaled(model: str, default: float, measure_value: float | None, iso3: str | None = None) -> float | None:
    """The model's risk input at a place in ``iso3`` whose ``PLACE_RISK`` measure is ``measure_value``; None when
    there is no figure (the caller then keeps the model's own risk)."""
    ref = reference(model, iso3)
    if ref is None or not measure_value:
        return None
    return at(model, default, measure_value, ref)
