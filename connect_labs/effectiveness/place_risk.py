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


#: The agreed rule's multiple: a small baby's risk is this many times the place's newborn mortality.
KC_RISK_MULTIPLE = 4.0

#: Kangaroo Care's ``post_ref`` (13%) at 4 times the newborn mortality holds where the mortality is 13 / 4 x 10 =
#: 32.5 per 1,000, so ``0.13 x NMR / 32.5`` is ``4 x NMR / 1,000`` everywhere the model sets no figure.
PLACE_RISK = {"kc": PlaceRisk("post_ref", "nmr", 0.13 * 1000 / KC_RISK_MULTIPLE, "newborn mortality")}

#: The countries whose risk the published model sets itself, from the scenarios that name one: 9.6% for Uganda
#: (babies under 2,000 g after going home, Nsubuga 2024). KC 1.0 also named Nigeria (18%) and Liberia (15.2%).
MODEL_SETS = {"kc": {"UGA": 0.096}}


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


def scaled(model: str, default: float, measure_value: float | None, iso3: str | None = None) -> float | None:
    """The model's risk input at a place in ``iso3`` whose ``PLACE_RISK`` measure is ``measure_value``; None when
    there is no figure (the caller then keeps the model's own risk)."""
    ref = reference(model, iso3)
    if ref is None or not measure_value:
        return None
    return default * measure_value / ref
