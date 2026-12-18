"""The baseline method (``sources``): each method, the five defects the methods review of 2 Dec 2026 found, the old
``source=`` links, the review's worked numbers, frozen inputs, and no GBD figure on a page without a login.

The worked numbers are the review's (``baseline-methods-review.md``, sections 2.1, 4.3, 4.6 and 5), each produced
there by running the models' own formulas with one input changed. Where this implementation gives another number on
purpose, the test says why (KC's matched reference; CHC's rotavirus gain for a pre-2022 Nigerian death rate).

A multiple is checked against the vendored model run with the inputs the method chose (``x_at``), never typed: the
models change with each connect-cea-models version, and a version that moves a figure is not a defect here. The
review's numbers are kept in comments as the version they were worked on (MBW 1.0).
"""

from __future__ import annotations

import math

import pytest

from connect_labs.effectiveness import engine, people, result, sizing, sizing_hooks, sources
from connect_labs.effectiveness.scenario import Scenario

pytestmark = pytest.mark.django_db  # the bar is read from Labs' config


def _place(name, iso3, nmr):
    return {
        "name": name,
        "country": name,
        "iso3": iso3,
        "counts": {"pop_u5": 1_000_000, "births": 200_000, "births_lbw": 30_000},
        "partial": [],
        "proxied": [],
        "measures": {"nmr": nmr},
        "measures_how": {},
    }


@pytest.fixture
def sized(monkeypatch):
    found = {
        "places": {
            "NGA": _place("Nigeria", "NGA", 39.0),
            "COD": _place("Democratic Republic of the Congo", "COD", 23.6),
            "TCD": _place("Chad", "TCD", 30.4),
        },
        "method": "national_igme",
        "grain": "country",
        "regions": 3,
        "unsupported": [],
    }
    monkeypatch.setattr(people, "people_by_place", lambda question, grain="country", **_: {**found, "grain": grain})

    def run(params):
        return sizing.market_of(Scenario.from_params({"models": "chc,mbw,kc", **params}))

    return run


def rows(payload, model):
    return {r["iso3"]: r for m in payload["models"] if m["model"] == model for r in m["rows"]}


def x_at(model, iso3, **inputs):
    own = (engine.country(model, iso3) or {}).get("inputs") or {}
    return result.OUTPUTS[model](engine.run(model, {**own, **inputs}))[0]


#: Nigeria's newborn and infant mortality as IHME GBD 2023 gives them, the pair MBW takes from one source.
GBD_PAIR = {"nmr": 28.47, "imr": 50.392}


def gm(*xs):
    return math.exp(sum(math.log(x) for x in xs) / len(xs))


class TestSettingsAndOldLinks:
    @pytest.mark.parametrize(
        "old, new",
        [
            ("default", {}),
            ("ihme", {"sources": "gbd"}),
            ("givewell", {"sources": "givewell"}),
            ("average", {"baseline_method": "average"}),  # igme,gbd is average's own default
        ],
    )
    def test_an_old_source_link_reads_as_a_baseline_method(self, old, new):
        assert sources.from_params({"source": old}) == new
        assert Scenario.from_params({"models": "chc", "source": old}).to_params().get("source") is None

    def test_the_new_keys_win_over_an_old_one_and_unknowns_degrade_to_the_default(self):
        assert sources.from_params({"source": "ihme", "baseline_method": "average"}) == {"baseline_method": "average"}
        assert sources.from_params({"baseline_method": "median", "sources": "moon", "baseline_year": "1700"}) == {}
        assert sources.from_params({"sources": "ihme"}) == {"sources": "gbd"}  # the old family name

    def test_a_scenario_link_round_trips_the_three_keys(self):
        sc = Scenario.from_params(
            {"models": "mbw", "baseline_method": "projected", "sources": "gbd,igme", "baseline_year": "2026"}
        )
        assert sc.to_params()["baseline_method"] == "projected" and sc.to_params()["sources"] == "gbd,igme"
        assert Scenario.from_params(sc.to_params()) == sc
        # the year projects the counts too, unless the place question names its own
        assert sc.place_params()["target_year"] == "2026"
        assert Scenario.from_params({**sc.to_params(), "target_year": "2030"}).place_params()["target_year"] == "2030"

    def test_labels_are_the_reviews(self):
        labels = {c["label"] for c in sources.choices()}
        assert {
            "UN estimate (IGME 2024)",
            "IHME estimate (GBD 2023)",
            "Blend of UN and IHME estimates",
            "Lowest published estimate (conservative)",
            "UN estimate, carried to 2026 (Mother Baby Wellness and Kangaroo Care only)",
        } <= labels
        assert sources.label({"baseline_method": "conservative"}).startswith("Lowest published estimate")


class TestDefaultReproducesThePublishedResults:
    @pytest.mark.parametrize("model", ["chc", "mbw"])
    def test_every_country_at_the_default_is_the_models_own(self, model):
        for r in sizing_hooks.country_rows(model, {}):
            assert r["multiple"] == pytest.approx(result.model_country_result(model, r["iso3"])["x"])

    def test_the_default_moves_no_sizing(self, sized):
        plain = sized({})
        # the models' own UN figures, named: a country is the same under the default (newest), which moves only states
        named = sized({"baseline_method": "latest", "sources": "igme"})
        for m in ("chc", "mbw", "kc"):
            for iso, r in rows(plain, m).items():
                assert rows(named, m)[iso]["multiple"] == pytest.approx(r["multiple"])
                assert r["multiple"] == pytest.approx(x_at(m, iso)) if m != "kc" else True
        assert named["link"].get("baseline_method") == "latest"
        assert not any(k in named["link"] for k in ("sources", "source"))


class TestLatest:
    def test_the_reviews_chc_numbers_under_gbd_2023(self, sized):
        un, gbd = rows(sized({}), "chc"), rows(sized({"sources": "gbd"}), "chc")
        assert un["COD"]["multiple"] == pytest.approx(9.93, abs=0.01)
        assert gbd["COD"]["multiple"] == pytest.approx(4.84, abs=0.01)  # review: 9.9x -> 4.8x
        assert un["NGA"]["multiple"] == pytest.approx(18.69, abs=0.01)
        assert gbd["NGA"]["multiple"] == pytest.approx(11.79, abs=0.01)  # review: 18.7x -> 11.8x
        assert un["TCD"]["multiple"] == pytest.approx(15.07, abs=0.01)
        assert gbd["TCD"]["multiple"] == pytest.approx(41.12, abs=0.01)  # review: Chad 15.1x -> 41.1x

    def test_one_gbd_release_for_every_place_never_gbd_2019_for_nigeria(self, sized):
        # defect (b): the old ihme policy took GBD 2019 for Nigeria and GBD 2023 for DRC in one run
        got = rows(sized({"sources": "gbd"}), "chc")
        for iso in ("NGA", "COD", "TCD"):
            note = next(n for n in got[iso]["input_notes"] if n["input"] == "deaths")
            assert note["release"] == "IHME GBD 2023" and note["year"] == 2023
        assert next(n for n in got["NGA"]["input_notes"] if n["input"] == "deaths")["value"] == pytest.approx(157.241)

    def test_givewells_395_is_only_ever_the_givewell_source(self):
        assert sources.resolve({"sources": "gbd"}, "chc", "NGA")["values"]["deaths"] == pytest.approx(157.241)
        gw = sources.resolve({"sources": "givewell"}, "chc", "NGA")
        assert gw["values"]["deaths"] == 395.5 and gw["family"] == "givewell"

    def test_mbw_takes_newborn_and_infant_mortality_as_one_pair(self, sized):
        # defect (d): MBW was not covered by the source setting
        got = rows(sized({"sources": "gbd"}), "mbw")["NGA"]
        notes = {n["input"]: n for n in got["input_notes"]}
        assert notes["nmr"]["value"] == pytest.approx(28.47) and notes["imr"]["value"] == pytest.approx(50.392)
        assert notes["nmr"]["release"] == notes["imr"]["release"] == "IHME GBD 2023"
        assert got["multiple"] == pytest.approx(x_at("mbw", "NGA", **GBD_PAIR))  # review (MBW 1.0): 26.2x -> 18.8x

    def test_kc_risk_follows_the_source_and_keeps_the_models_own_figure_where_it_sets_the_country(self, sized):
        # the agreed rule (owner, 9 Dec 2026): 4 x NMR on any source; Uganda is the model's own 9.6% on any source,
        # its reference re-derived on the source's own NMR, so one family's NMR is never set against another's
        assert sources.kc_reference("gbd")[0] == sources.kc_reference("igme")[0] == pytest.approx(32.5)
        assert sources.kc_reference("gbd", "NGA")[0] == pytest.approx(32.5)
        uga = sources._figure("gbd", "kc", "UGA")["values"]["nmr"]
        assert sources.kc_reference("gbd", "UGA")[0] == pytest.approx(0.13 * uga / 0.096)
        un, gbd = rows(sized({}), "kc")["NGA"], rows(sized({"sources": "gbd"}), "kc")["NGA"]
        assert un["risk"] == pytest.approx(4 * 39.0 / 1000)
        assert gbd["risk"] == pytest.approx(4 * 28.47 / 1000, rel=1e-3)

    def test_a_source_with_no_figure_keeps_the_un_estimate_and_says_so(self, sized):
        got = sized({"sources": "givewell"})
        assert rows(got, "chc")["COD"]["multiple"] == pytest.approx(9.93, abs=0.01)
        chc = next(m for m in got["models"] if m["model"] == "chc")
        assert "Democratic Republic of the Congo" in chc["applied"]["baseline_fallback_countries"]
        assert rows(sized({"sources": "survey"}), "mbw")["NGA"]["multiple"] == pytest.approx(x_at("mbw", "NGA"))


class TestAverage:
    def test_it_is_the_geometric_mean_one_vote_per_family(self, sized):
        # defect (a): average was arithmetic and used GBD 2019 for Nigeria
        got = rows(sized({"baseline_method": "average"}), "chc")
        cod = next(n for n in got["COD"]["input_notes"] if n["input"] == "deaths")
        assert cod["value"] == pytest.approx(gm(157.7, 44.859)) and round(cod["value"], 1) == 84.1
        assert got["COD"]["multiple"] == pytest.approx(6.61, abs=0.01)  # review: 6.6x
        nga = next(n for n in got["NGA"]["input_notes"] if n["input"] == "deaths")
        assert round(nga["value"], 1) == 226.9 and got["NGA"]["multiple"] == pytest.approx(14.62, abs=0.01)

    def test_mbw_blends_the_parts_and_adds_them_back(self, sized):
        got = rows(sized({"baseline_method": "average"}), "mbw")["NGA"]
        notes = {n["input"]: n for n in got["input_notes"]}
        nmr, imr = gm(39.0, 28.47), gm(39.0, 28.47) + gm(30.8, 50.392 - 28.47)
        assert notes["nmr"]["value"] == pytest.approx(nmr)  # 33.3
        assert notes["imr"]["value"] == pytest.approx(imr)  # 59.3
        assert got["multiple"] == pytest.approx(x_at("mbw", "NGA", nmr=nmr, imr=imr))  # review (MBW 1.0): 22.2x

    def test_a_superseded_release_in_the_same_lineage_has_no_vote(self):
        got = sources.resolve({"baseline_method": "average", "sources": "igme,gbd,givewell"}, "chc", "NGA")
        assert got["values"]["deaths"] == pytest.approx(gm(327.53, 157.241))
        assert got["dropped"] == ["givewell"]


class TestConservative:
    def test_per_place_the_whole_family_with_the_lowest_result(self, sized):
        got = rows(sized({"baseline_method": "conservative"}), "chc")
        assert got["COD"]["multiple"] == pytest.approx(4.84, abs=0.01)  # GBD
        assert got["NGA"]["multiple"] == pytest.approx(11.79, abs=0.01)  # GBD
        assert got["TCD"]["multiple"] == pytest.approx(15.07, abs=0.01)  # IGME: GBD gives 41.1x
        assert "not for ranking" not in got["COD"]["source_bracket"]["text"]
        mbw = rows(sized({"baseline_method": "conservative"}), "mbw")["NGA"]
        # the GBD pair, never mixed (MBW 1.0: 18.8x, where mixing gave 14.5x / 30.5x)
        assert mbw["multiple"] == pytest.approx(x_at("mbw", "NGA", **GBD_PAIR))
        assert mbw["multiple"] == pytest.approx(min(x_at("mbw", "NGA"), x_at("mbw", "NGA", **GBD_PAIR)))

    def test_kc_takes_the_lower_risk(self, sized):
        got = rows(sized({"baseline_method": "conservative"}), "kc")["NGA"]
        assert got["risk"] == pytest.approx(4 * 28.47 / 1000, rel=1e-3)  # GBD, the lower of the two


class TestProjected:
    def test_the_formula_with_its_caps(self):
        v, how = sources.project({2018: 30.914, 2023: 28.47}, 2026, 2023, 28.47)
        r = math.log(28.47 / 30.914) / 5
        assert v == pytest.approx(28.47 * math.exp(r * 3)) and "trend 2018-2023" in how
        v, how = sources.project({2019: 73.34, 2021: 59.086, 2023: 44.859}, 2026, 2023, 44.859)
        assert v == pytest.approx(44.859 * math.exp(-0.05 * 3)) and "capped" in how  # DRC's -12%/yr capped at 5%
        v, how = sources.project({2018: 30.914, 2023: 28.47}, 2040, 2023, 28.47)
        assert v == pytest.approx(28.47 * math.exp(math.log(28.47 / 30.914) / 5 * 5))  # at most 5 years
        v, how = sources.project({}, 2026, 2023, 10.0)
        assert v == 10.0 and "no trend" in how

    def test_gbd_carries_mortality_and_never_coverage(self, sized):
        got = rows(sized({"baseline_method": "projected", "sources": "gbd", "baseline_year": "2026"}), "chc")["NGA"]
        deaths = next(n for n in got["input_notes"] if n["input"] == "deaths")
        r = max(-0.05, math.log(157.241 / 227.585) / 4)
        assert deaths["value"] == pytest.approx(157.241 * math.exp(r * 3)) and deaths["year"] == 2026
        ins = {i["key"]: i for i in got["baseline_inputs"]}
        for k in ("ors", "vas", "dw_cov"):
            assert ins[k]["value"] == engine.country("chc", "NGA")["inputs"][k] and ins[k]["method"] != "projected"

    def test_mbw_projects_newborn_mortality_and_holds_post_neonatal_where_no_trend(self):
        got = sources.resolve(
            {"baseline_method": "projected", "sources": "gbd", "baseline_year": "2026"}, "mbw", "NGA"
        )
        nmr = 28.47 * math.exp(math.log(28.47 / 30.914) / 5 * 3)
        assert got["values"]["nmr"] == pytest.approx(nmr)
        assert got["values"]["imr"] == pytest.approx(nmr + (50.392 - 28.47))
        assert "no earlier year" in got["how"]

    def test_the_un_diarrhoea_rate_has_no_series_so_it_stays_and_says_so(self, sized):
        got = rows(sized({"baseline_method": "projected", "baseline_year": "2026"}), "chc")["COD"]
        assert got["multiple"] == pytest.approx(9.93, abs=0.01)
        assert "no trend" in next(n for n in got["input_notes"] if n["input"] == "deaths")["how"]


class TestProjectedOnTheUnSeries:
    def test_igme_carries_newborn_and_post_neonatal_mortality_on_labs_own_series(self):
        from connect_labs.effectiveness.tests.helpers import boundary, value

        # UNICEF's series as the review quotes it: Nigeria NMR 38.96 (2019) and 39.05 (2024), 2026 = 39.08
        ng = boundary(0, "Nigeria", "NGA-0", 0, 0)
        value(ng, "nmr", 38.96, year=2019, source="igme")
        value(ng, "nmr", 39.05, year=2024, source="igme")
        value(ng, "imr", 70.5, year=2019, source="igme")
        value(ng, "imr", 69.8, year=2024, source="igme")
        sources._IGME_SERIES.clear()
        got = sources.resolve({"baseline_method": "projected", "baseline_year": "2026"}, "mbw", "NGA")
        nmr = 39.0 * math.exp(math.log(39.05 / 38.96) / 5 * 2)
        post = 30.8 * math.exp(math.log((69.8 - 39.05) / (70.5 - 38.96)) / 5 * 2)
        assert got["values"]["nmr"] == pytest.approx(nmr) and got["values"]["imr"] == pytest.approx(nmr + post)
        # The review's 2026 figures are 39.08 (Nigeria) and 23.47 (DRC). The formula on the series as printed gives
        # 39.086 and 23.477: the review carried its rate rounded to +0.04% and -0.31% a year. Within 0.01.
        v, _ = sources.project({2019: 38.96, 2024: 39.05}, 2026, 2024, 39.05)
        assert v == pytest.approx(39.086, abs=0.001) and v == pytest.approx(39.08, abs=0.01)
        v, _ = sources.project({2019: 23.98, 2024: 23.62}, 2026, 2024, 23.62)
        assert v == pytest.approx(23.477, abs=0.001) and v == pytest.approx(23.47, abs=0.01)
        sources._IGME_SERIES.clear()


class TestRotavirusGain:
    def test_a_death_rate_from_before_the_vaccine_takes_todays_coverage_out(self):
        # defect (c): rota_gain was not recomputed when the death rate's source (and year) changed
        assert sources.rota_gain_for("NGA", 2019, 0.0)[0] == 0.47  # vaccine from 2022, WUENIC 2025 coverage 47%
        assert sources.rota_gain_for("TCD", 2023, 0.25)[0] == 0.25  # introduced 2025, after GBD's 2023 too
        assert sources.rota_gain_for("COD", 2023, 0.0)[0] == 0.0  # in use from 2019: no series, model's own
        assert sources.rota_gain_for("CAF", 2019, 0.0)[0] == 0.0  # no vaccine

    def test_givewells_2019_nigeria_figure_carries_its_gain(self, sized):
        got = rows(sized({"sources": "givewell"}), "chc")["NGA"]
        gain = next(n for n in got["input_notes"] if n["input"] == "rota_gain")
        assert gain["value"] == 0.47
        assert got["multiple"] == pytest.approx(x_at("chc", "NGA", deaths=395.5, rota_gain=0.47))
        # deaths alone gave the review's 21.4x; with the gain it is 20.5x
        assert x_at("chc", "NGA", deaths=395.5) == pytest.approx(21.45, abs=0.01)
        assert got["multiple"] == pytest.approx(20.46, abs=0.01)


class TestSpread:
    def test_every_model_shows_each_sources_result_and_the_bracket(self, sized):
        got = sized({})
        cod = rows(got, "chc")["COD"]
        assert cod["source_bracket"]["text"] == (
            "9.9x using the UN estimate (IGME 2024). Other published estimates give 4.8x to 9.3x. "
            "Published estimates of under-five diarrhoea deaths differ by more than 2x (IHME GBD 2023 44.9, "
            "WHO GHE 2021 144.3, UN IGME / CA CODE 2024 157.7 per 100,000). Check before quoting."
        )
        gbd = {s["source"]: s for s in cod["source_spread"]}["gbd"]
        assert gbd["multiple_low"] == pytest.approx(3.7, abs=0.05) and gbd["multiple_high"] == pytest.approx(
            6.9, abs=0.05
        )  # review: 4.8x (3.7x to 6.9x)
        for m in ("mbw", "kc"):
            assert {s["source"] for s in rows(got, m)["NGA"]["source_spread"]} == {"igme", "gbd"}
        un, gbd = x_at("mbw", "NGA"), x_at("mbw", "NGA", **GBD_PAIR)  # MBW 1.0: 26.2x and 18.8x
        assert rows(got, "mbw")["NGA"]["source_bracket"]["text"].startswith(
            f"{un:.1f}x using the UN estimate (IGME 2024). Another published estimate gives {gbd:.1f}x."
        )

    def test_a_superseded_release_is_shown_but_kept_out_of_the_bracket(self, sized):
        nga = rows(sized({}), "chc")["NGA"]
        spread = {s["source"]: s for s in nga["source_spread"]}
        assert spread["givewell"]["superseded"]
        assert spread["who_ghe"]["shown_only"]
        assert nga["source_bracket"]["low"] == pytest.approx(11.79, abs=0.01)
        assert nga["source_bracket"]["high"] == pytest.approx(spread["who_ghe"]["multiple"])


class TestFrozenInputs:
    def test_freezing_keeps_every_location_input_with_its_source(self, sized, django_user_model):
        from connect_labs.effectiveness import frozen, saved

        user = django_user_model.objects.create_user(username="fz", password="x")
        record, _ = saved.save(
            user, "DRC on GBD", Scenario.from_params({"models": "chc", "sources": "gbd"}).to_params()
        )
        frozen.freeze(user, record.pk, note="Sent to a funder", link="")
        record.refresh_from_db()
        got = record.saved_against["frozen"]
        assert got["baseline"]["label"] == "IHME estimate (GBD 2023)"
        cod = got["inputs"]["chc"]["places"]["COD"]
        ins = {i[0]: dict(zip(got["inputs"]["chc"]["fields"], i)) for i in cod["inputs"]}
        assert ins["deaths"]["value"] == pytest.approx(44.859) and ins["deaths"]["release"] == "IHME GBD 2023"
        assert ins["deaths"]["source"] == "gbd" and ins["deaths"]["method"] == "latest"
        assert ins["ors"]["source"] == "model" and ins["rota_gain"]["source"] == "gbd"
        shown = frozen.view(record)
        assert shown["inputs_kept"] and any(r["key"] == "deaths" for r in shown["inputs_table"])


class TestPages:
    @pytest.fixture
    def signed_in(self, client, django_user_model, sized):
        client.force_login(django_user_model.objects.create_user(username="bm", password="x"))
        return client

    def test_the_plan_spreadsheet_names_the_baseline_and_each_places_sources(self, signed_in):
        from django.urls import reverse

        r = signed_in.get(reverse("cea:market_plan_csv"), {"models": "chc", "target": "100000", "sources": "gbd"})
        lines = r.content.decode().splitlines()
        assert "baseline inputs (source, release)" in lines[0]
        assert any(line.startswith("baseline,IHME estimate (GBD 2023),method latest,sources gbd") for line in lines)
        # Chad, the best place under GBD 2023 (41.1x), with its range under the other published estimates
        assert any(
            line.startswith("1,Chad,") and "deaths 729.6 (IHME GBD 2023),15.1x to 19.9x" in line for line in lines
        )

    def test_the_market_api_carries_the_baseline_control(self, signed_in):
        from django.urls import reverse

        got = signed_in.get(reverse("cea:market_data"), {"models": "chc", "baseline_method": "average"}).json()
        b = got["choices"]["baseline"]
        assert b["method"] == "average" and b["sources"] == ["igme", "gbd"] and not b["default"]
        assert "Baseline: Blend of published estimates (UN IGME, IHME GBD 2023)" in got["choices"]["used"]
        assert got["link"]["baseline_method"] == "average"

    def test_rank_countries_lists_each_country_under_every_source(self, signed_in):
        import json
        import re

        from django.urls import reverse

        for model in engine.MODELS:
            body = signed_in.get(reverse("cea:rank"), {"model": model}).content.decode()
            d = json.loads(
                re.search(r'<script id="planner-data" type="application/json">(.*?)</script>', body, re.S)[1]
            )
            spread = [p for p in d["places"] if p.get("by_source")]
            assert spread, model
            for p in spread:
                assert len(p["by_source"]) >= 1 and p["lowest"] == min(s["x"] for s in p["by_source"])
            assert {s["short"] for p in spread for s in p["by_source"]} >= {"UN", "IHME"}
