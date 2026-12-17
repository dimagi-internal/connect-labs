"""The statistics behind a place's mortality range: the interval arithmetic."""

import math

import pytest

from connect_labs.effectiveness import mortality


class TestTheIntervalArithmetic:
    def test_a_published_interval_gives_a_standard_error_on_the_log_scale(self):
        # Zimbabwe 2024 neonatal mortality: 33.7 with IGME's 90% bounds of 22.5 and 49.7
        se = mortality.se_ln(22.5, 49.7, 0.90)
        assert se == pytest.approx((math.log(49.7) - math.log(22.5)) / (2 * 1.6449), rel=1e-6)
        low, high = mortality.interval(33.7, se, 0.90)
        assert (
            22 < low < 25 and 46 < high < 52
        )  # about the published 22.5 and 49.7, though the interval is symmetric in logs

    def test_the_same_bounds_read_as_a_95_percent_interval_mean_a_smaller_standard_error(self):
        assert mortality.se_ln(20, 50, 0.95) < mortality.se_ln(20, 50, 0.90)

    def test_a_bound_at_zero_does_not_break_the_log(self):
        assert mortality.se_ln(0.0, 7.0, 0.95) == pytest.approx(
            (math.log(7.0) - math.log(mortality.FLOOR)) / (2 * 1.96)
        )
        assert mortality.se_ln(-3.0, 7.0, 0.95) > 0

    @pytest.mark.parametrize("low, high", [(None, 5.0), (5.0, None), (None, None), (3.0, 0.0)])
    def test_no_usable_interval_is_none_not_a_guess(self, low, high):
        assert mortality.se_ln(low, high) is None

    def test_errors_add_in_quadrature_and_unknown_ones_are_skipped(self):
        assert mortality.combine(0.3, 0.4) == pytest.approx(0.5)
        assert mortality.combine(0.3, None) == pytest.approx(0.3)
        assert mortality.combine(None, None) is None

    def test_an_interval_is_multiplicative_so_it_is_wider_above_than_below(self):
        low, high = mortality.interval(30.0, 0.3, 0.90)
        assert high - 30 > 30 - low and low * high == pytest.approx(30.0**2, rel=1e-9)
