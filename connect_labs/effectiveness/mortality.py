"""The uncertainty of a place's mortality figure: the published interval, as a standard error on the log scale.

A place's figure is used as published. Nothing here moves it toward its country's: IGME's subnational figures come from
a model that has already smoothed them, and doing it again made a country's regions look alike. How unsure a figure is
shows as a range on the result instead (``market``) and in how well a plan holds up (``reliability``).

Levelling the territories to the country's current figure needs every territory of the country, so it lives with the
baseline (``baseline.Baselines.level_factor``).

Everything here works on the log scale because a mortality rate is a positive quantity whose uncertainty is
multiplicative, and a bound at or near zero breaks a log: ``FLOOR`` keeps it positive.

Pure: no Django, no database.
"""

from __future__ import annotations

import math

#: Standard normal quantiles for the two-sided intervals we meet: IGME publishes 90%, DHS 95%.
Z = {0.80: 1.2816, 0.90: 1.6449, 0.95: 1.9600}
#: A published bound at or below this (per 1,000) is raised to it, so a log is defined.
FLOOR = 0.5


def z_for(level: float) -> float:
    """The normal quantile for an interval of ``level`` coverage (0.90 -> 1.645)."""
    return Z.get(round(level, 2), Z[0.95])


def se_ln(low: float | None, high: float | None, level: float = 0.95) -> float | None:
    """The standard error of ``ln(value)`` implied by a published interval, or None when there is no usable one."""
    if low is None or high is None or high <= 0:
        return None
    low = max(low, FLOOR)
    high = max(high, low * 1.0001)
    return (math.log(high) - math.log(low)) / (2 * z_for(level))


def interval(value: float, se: float, level: float = 0.90) -> tuple[float, float]:
    """``value`` with a multiplicative interval of the given coverage."""
    z = z_for(level)
    return value * math.exp(-z * se), value * math.exp(z * se)


def combine(*ses: float | None) -> float | None:
    """Independent log-scale standard errors added in quadrature; None if none is known."""
    known = [s for s in ses if s is not None]
    return math.sqrt(sum(s * s for s in known)) if known else None
