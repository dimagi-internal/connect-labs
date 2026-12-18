"""Kangaroo Care's risk by place is one rule (``place_risk.at``) read on one national newborn mortality
(``place_risk.national_nmr``), whichever page or tool asks.

The 4 x newborn mortality rule (owner, 9 Dec 2026) was once written out inline in seven places. These tests fail if a
surface works it out for itself again: each one is run with the rule doubled, and must come out doubled.
"""

import re
from pathlib import Path

import pytest

from connect_labs.effectiveness import baseline, engine, market, place_risk, sizing_hooks, sources
from connect_labs.effectiveness.views import results

HERE = Path(__file__).resolve().parent.parent

#: Every module that values Kangaroo Care at a place.
CALLERS = ("views/results.py", "sizing_hooks.py", "market.py", "result.py", "baseline.py")

#: How the rule used to be written inline: risk x factor / reference, or the default x a measure.
INLINE = (
    re.compile(r"\*\s*got\[\"factor\"\]\s*(\*\s*\w+\s*)?/\s*got\[\"reference\"\]"),
    re.compile(r"\[\"post_ref\"\]\s*\*"),
    re.compile(r"\*\s*believed\s*/\s*ref"),
    re.compile(r"[\])]\s*\*\s*scale\b"),
    re.compile(r"KC_RISK_MULTIPLE\s*\*"),
)


@pytest.fixture
def doubled(monkeypatch):
    """The rule, doubled: every surface that asks ``place_risk.at`` comes out twice as risky."""
    real = place_risk.at
    monkeypatch.setattr(place_risk, "at", lambda *a, **k: 2 * real(*a, **k))


class TestEverySurfaceAsksTheOneRule:
    @pytest.mark.parametrize("path", CALLERS)
    def test_no_module_works_the_rule_out_inline(self, path):
        text = (HERE / path).read_text()
        found = [p.pattern for p in INLINE if p.search(text)]
        assert not found, f"{path} works Kangaroo Care's risk out inline ({found}): call place_risk.at"

    def test_results_rank_and_compare(self, doubled):
        # Rank countries and Compare read the same country rows as Results by country
        got = {p["iso3"]: p["inputs"]["post_ref"] for p in results.country_places("kc")}
        nmr = place_risk.national_nmr("NGA")
        assert got["NGA"] == pytest.approx(2 * 0.13 * nmr / place_risk.reference("kc", "NGA"))

    def test_the_rows_every_source_reads(self, doubled):
        row = next(r for r in sizing_hooks.country_rows("kc", {}) if r["iso3"] == "NGA")
        assert row["risk"] == pytest.approx(
            2 * 0.13 * place_risk.national_nmr("NGA") / place_risk.reference("kc", "NGA")
        )
        assert all(s["risk"] == pytest.approx(2 * 0.13 * s["value"] / sources.kc_reference(s["source"], "NGA")[0])
                   for s in row["source_spread"])  # fmt: skip

    def test_market_size(self, doubled):
        nmr = place_risk.national_nmr("NGA")
        place = {"name": "Nigeria", "iso3": "NGA", "units": 1000, "measures": {"nmr": nmr, "nmr_country": nmr}}
        row = market.size("kc", {"NGA": place}, {}, 6.0)["rows"][0]
        assert row["risk"] == pytest.approx(2 * 0.13 * nmr / place_risk.reference("kc", "NGA"))

    def test_the_baseline_layer(self, doubled):
        # Implementation and a delivered opportunity value a place through ``place_risk.scaled``
        assert place_risk.scaled("kc", 0.13, 39.0, "NGA") == pytest.approx(2 * 0.13 * 39.0 / 32.5)


class TestOneNationalNewbornMortality:
    def test_the_published_figure_wins_over_the_database(self):
        b = baseline.Baselines([])
        b._country_rows = {"NGA": {"nmr": [baseline._Row("igme", 2024, 39.05, None, None, 0.95)]}}
        published = sources._figure("igme", "kc", "NGA")["values"]["nmr"]
        assert published != 39.05
        assert b.newborn_mortality("NGA", None).value == pytest.approx(published)

    def test_a_country_the_database_holds_nothing_for_still_has_nothing(self):
        b = baseline.Baselines([])
        assert b.newborn_mortality("NGA", None) is None

    @pytest.mark.parametrize("iso3", ["NGA", "KEN", "UGA", "IND"])
    def test_rank_countries_and_market_size_give_the_same_kc_multiple(self, iso3):
        # Market size reads the country's newborn mortality from the database (``people.attach_risk``), which can
        # hold a fresher year of the same series than the spec; both now read ``place_risk.national_nmr``
        b = baseline.Baselines([])
        held = sources._figure("igme", "kc", iso3)["values"]["nmr"] * 1.05
        b._country_rows = {iso3: {"nmr": [baseline._Row("igme", 2024, held, None, None, 0.95)]}}
        nmr = b.newborn_mortality(iso3, None).value
        place = {"name": iso3, "iso3": iso3, "units": 1000, "measures": {"nmr": nmr, "nmr_country": nmr}}
        sized = market.size("kc", {iso3: place}, {}, 6.0)["rows"][0]["multiple"]
        rank = next(p for p in results.country_places("kc") if p["iso3"] == iso3)["x"]
        assert sized == pytest.approx(rank)

    def test_the_model_runs_at_the_spec(self):
        assert engine.spec("mbw")["places"]["NGA"]["inputs"]["nmr"] == place_risk.national_nmr("NGA")
