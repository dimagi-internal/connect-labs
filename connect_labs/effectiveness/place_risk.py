"""A model input that is a risk, scaled to how risky a place is: one rule for every page that values a place.

Kangaroo Care's baseline risk (``post_ref``, the 28-day death risk of an enrolled small baby) is one number in the
model, but cost-effectiveness is proportional to it, so the same programme is worth more where small babies are
likelier to die. Market size and the Workspace size a market with it, and the delivered-opportunity ranking
(Implementations) values each delivery with it, at the newborn mortality of the places its visits fell in (owner
decision, 2026-12-02).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PlaceRisk:
    """A model input that is a risk, and the baseline measure that says how risky a place is."""

    input: str
    measure: str
    #: The value of ``measure`` at which the model's own input is right (it is that input's published value).
    reference: float
    label: str


#: Kangaroo Care's ``post_ref`` (the 28-day death risk of an enrolled small baby, 13%) scales with a place's neonatal
#: mortality (per 1,000 live births). ``reference`` is the mortality at which 13% holds: the model's own scenarios
#: put a small baby's risk at 18% for Nigeria (national mortality 39.0), 15.2% for Liberia (32.9) and 9.6% for Uganda
#: (21.3), 4.62, 4.62 and 4.51 times it, so 13% sits at 13 / 4.58 = 28.4. ``test_market`` pins the three anchors.
PLACE_RISK = {"kc": PlaceRisk("post_ref", "nmr", 28.4, "newborn mortality")}


def scaled(model: str, default: float, measure_value: float | None) -> float | None:
    """The model's risk input at a place whose ``PLACE_RISK`` measure is ``measure_value``; None when there is no
    figure (the caller then keeps the model's own risk)."""
    risk = PLACE_RISK.get(model)
    if risk is None or not measure_value:
        return None
    return default * measure_value / risk.reference
