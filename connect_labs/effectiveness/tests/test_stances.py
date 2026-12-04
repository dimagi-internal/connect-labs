"""Stances, the source policy and the stated range: defaults move nothing, each option does what it says, and every
result carries its range."""

from __future__ import annotations

import pytest

from connect_labs.effectiveness import compare, engine, people, ranges, result, sizing, sources, stances
from connect_labs.effectiveness.scenario import Scenario

#: Births per woman Labs holds for Nigeria (DHS 2024, read from labs.connect.dimagi.com on 1 Dec 2026). The DRC place
#: here deliberately has none, to show the fall-back.
NGA_TFR = 4.6

pytestmark = pytest.mark.django_db  # the bar is read from Labs' config


def _place(name, iso3, nmr, tfr=None):
    measures = {"nmr": nmr}
    how = {}
    if tfr is not None:
        measures["tfr"], how["tfr"] = tfr, "the country's, dhs 2024"
    return {
        "name": name,
        "country": name,
        "iso3": iso3,
        "counts": {"pop_u5": 1_000_000, "births": 200_000, "births_lbw": 30_000},
        "partial": [],
        "proxied": [],
        "measures": measures,
        "measures_how": how,
    }


@pytest.fixture
def sized(monkeypatch):
    found = {
        "places": {
            "NGA": _place("Nigeria", "NGA", 39.0, NGA_TFR),
            "COD": _place("Democratic Republic of the Congo", "COD", 26.0),
        },
        "method": "national_igme",
        "grain": "country",
        "regions": 2,
        "unsupported": [],
    }
    monkeypatch.setattr(people, "people_by_place", lambda question, grain="country", **_: {**found, "grain": grain})

    def run(params):
        return sizing.market_of(Scenario.from_params({"models": "chc,mbw,kc", "place_risk": "0", **params}))

    return run


def rows(payload, model):
    return {r["iso3"]: r for m in payload["models"] if m["model"] == model for r in m["rows"]}


def x_at(model, iso3, **inputs):
    own = (engine.country(model, iso3) or {}).get("inputs") or {}
    return result.OUTPUTS[model](engine.run(model, {**own, **inputs}))[0]


class TestDefaultsMoveNothing:
    def test_naming_every_default_gives_the_published_result_and_an_empty_link(self, sized):
        plain = sized({})
        named = sized({**{f"st.{s.key}": s.default for s in stances.STANCES}, "source": "default"})
        for m in ("chc", "mbw", "kc"):
            for iso, r in rows(plain, m).items():
                assert rows(named, m)[iso]["multiple"] == pytest.approx(r["multiple"])
        assert not any(k.startswith("st.") or k == "source" for k in named["link"])
        # only the fixture's own place_risk=0 (KC's existing switch, listed as a stance) is reported
        assert named["stances"]["used"] == ["Kangaroo Care risk by place: The model's 13% everywhere"]

    def test_every_default_is_the_vendored_models_own_and_says_its_value(self):
        # connect-cea-models changes the models over time (MBW 1.1: diarr_red 16% -> 12.6%, later 2.0 -> 1.5). A
        # default option sets nothing, so it is whatever the vendored version uses, and its label reads that value from
        # the spec, so no stance can go stale when a new version is vendored.
        for s in stances.STANCES:
            d = s.default_option
            assert not d.sets and d.factor == 1.0 and not d.per_place, s.key
        assert (
            stances.BY_KEY["mbw_effect"].default_option.label
            == f"The model's own ({engine.defaults('mbw')['diarr_red']:.1%})"
        )
        assert (
            stances.BY_KEY["later"].default_option.label == f"The model's own ({engine.defaults('mbw')['later']:.1f})"
        )

    def test_an_alternative_the_model_has_adopted_says_it_changes_nothing(self, monkeypatch):
        effect = stances.BY_KEY["mbw_effect"]
        shown = next(x for x in stances.describe({})["stances"] if x["key"] == "mbw_effect")["options"]
        assert all("same_as_model" in o for o in shown)
        own = engine.defaults("mbw")
        for value, adopted in ((0.16, "all6"), (0.126, "home")):
            monkeypatch.setattr(engine, "defaults", lambda m, v=value: {**own, "diarr_red": v})
            assert [o.key for o in effect.options if o.same_as_model()] == [adopted]
        assert not effect.default_option.same_as_model()  # the default sets nothing: it is the model

    def test_the_default_is_each_models_own_country_result(self, sized):
        got = rows(sized({}), "mbw")["NGA"]["multiple"]
        assert got == pytest.approx(x_at("mbw", "NGA"))


class TestStances:
    def test_delivery_confidence_scales_every_models_multiple_and_deaths_in_one_place(self, sized):
        plain, sure = sized({}), sized({"st.confidence": "0.8"})
        for m in ("chc", "mbw", "kc"):
            for iso, r in rows(plain, m).items():
                assert rows(sure, m)[iso]["multiple"] == pytest.approx(r["multiple"] * 0.8)
                assert rows(sure, m)[iso]["deaths_averted"] == pytest.approx(r["deaths_averted"] * 0.8)
        # the person's own effect dial is still theirs: the factor is not written into it
        assert all(m["dials"]["effect"] == 100.0 for m in sure["models"])
        assert "Dimagi delivery confidence: 0.8" in sure["stances"]["used"]

    def test_the_home_based_trials_set_mbws_effect_size(self, sized):
        got = rows(sized({"st.mbw_effect": "home"}), "mbw")["NGA"]["multiple"]
        assert got == pytest.approx(x_at("mbw", "NGA", diarr_red=0.126))

    def test_later_children_flat(self, sized):
        assert rows(sized({"st.later": "1.5"}), "mbw")["NGA"]["multiple"] == pytest.approx(
            x_at("mbw", "NGA", later=1.5)
        )
        assert rows(sized({"st.later": "1"}), "mbw")["NGA"]["multiple"] == pytest.approx(x_at("mbw", "NGA", later=1))

    def test_later_children_by_richmonds_rule_per_country_and_a_visible_fall_back(self, sized):
        got = rows(sized({"st.later": "richmond"}), "mbw")
        # the MBW model's own formula (MBW 1.1): 1 + (births per woman / 2 - 1) x 0.75 x (1 - 0.5)
        assert stances.later_richmond(NGA_TFR) == pytest.approx(1 + (NGA_TFR / 2 - 1) * 0.75 * 0.5)  # 1.49
        assert got["NGA"]["multiple"] == pytest.approx(x_at("mbw", "NGA", later=stances.later_richmond(NGA_TFR)))
        note = got["NGA"]["stance_notes"][0]
        assert note["kind"] == "later" and note["births_per_woman"] == NGA_TFR and not note["fallback"]
        # DRC has no fertility figure here: the model's own value (MBW 1.0: 2.0), and the row says why
        cod, own = got["COD"]["stance_notes"][0], engine.defaults("mbw")["later"]
        assert cod["fallback"] and cod["value"] == own and "no fertility figure" in cod["how"]
        assert f"the model's own {own:.1f} is used" in cod["how"]
        assert got["COD"]["multiple"] == pytest.approx(x_at("mbw", "COD"))

    def test_richmonds_rule_takes_the_repeat_enrolment_share_and_is_capped_at_two(self):
        assert stances.later_richmond(3.0, 0.0) == pytest.approx(1 + (3.0 / 2 - 1) * 0.75)
        assert stances.later_richmond(12, 0.0) == 2.0
        assert stances.later_richmond(1.0) == 1.0

    def test_repeat_enrolment_travels_in_the_link(self, sized):
        got = sized({"st.later": "richmond", "st.repeat_enrol": "0.2"})
        assert got["link"]["st.repeat_enrol"] == "0.2"
        assert rows(got, "mbw")["NGA"]["stance_notes"][0]["value"] == pytest.approx(stances.later_richmond(4.6, 0.2))

    def test_an_input_the_person_sets_wins_over_a_stance(self, sized):
        got = rows(sized({"st.later": "1", "i.mbw.later": "1.8"}), "mbw")["NGA"]["multiple"]
        assert got == pytest.approx(x_at("mbw", "NGA", later=1.8))

    def test_the_breastfeeding_gap(self, sized):
        assert rows(sized({"st.gap": "on"}), "mbw")["NGA"]["multiple"] == pytest.approx(x_at("mbw", "NGA", gap_on=1))

    def test_funging_harmonised(self, sized):
        plain, same = sized({}), sized({"st.funging": "all_093"})
        assert rows(same, "chc")["NGA"]["multiple"] == pytest.approx(rows(plain, "chc")["NGA"]["multiple"])
        assert rows(same, "mbw")["NGA"]["multiple"] == pytest.approx(x_at("mbw", "NGA", funging=0.93))
        one = sized({"st.funging": "all_1"})
        assert rows(one, "chc")["NGA"]["multiple"] == pytest.approx(x_at("chc", "NGA", funging=1.0))

    def test_kc_risk_by_place_is_the_existing_switch_listed_as_a_stance(self, sized):
        st = {s["key"]: s for s in sized({})["stances"]["stances"]}["kc_place_risk"]
        assert st["link_key"] == "place_risk" and st["default"] == "on" and st["current"] == "off"

    def test_an_unknown_option_degrades_to_the_default(self):
        assert Scenario.from_params({"st.later": "7", "st.nope": "x", "source": "moon", "range": "-3"}).judgement == {}

    def test_every_stance_names_who_raised_and_decided_it_and_its_effect(self):
        for s in stances.describe({})["stances"]:
            assert s["raised"] and s["decided"] and s["effects"]
        mbw = stances.effects(stances.BY_KEY["later"])["mbw"]
        own = engine.defaults("mbw")["later"]  # MBW 1.0: 2.0, so "1" was -50%
        assert {r["option"]: r.get("change_pct") for r in mbw}["1"] == pytest.approx((1 / own - 1) * 100)

    def test_a_scenarios_summary_says_which_stances_it_used(self):
        sc = Scenario.from_params({"models": "mbw", "st.later": "1.5", "range": "10"})
        assert compare.settings(sc)["Effectiveness · MBW later children"] == "1.5 everywhere"
        assert compare.settings(sc)["Other assumptions · Stated range"] == "±10%"
        own = engine.defaults("mbw")["later"]
        assert f"MBW later children: 1.5 everywhere (model: {own:.1f})" in compare.sets(sc)
        assert sc.changes()["assumptions"] == 2

    def test_the_judgement_calls_ride_in_the_pages_state_apart_from_the_place_extras(self):
        sc = Scenario.from_params({"models": "mbw", "st.gap": "on", "source": "ihme", "method": "dhs"})
        state = sc.to_state(6.0)
        assert state["judgement"] == {"st.gap": "on", "sources": "gbd"} and state["extras"] == {"method": "dhs"}
        assert Scenario.from_params(sc.to_params()) == sc


class TestSourcePolicy:
    """An old link's source= is read as a baseline method (the full method tests are test_baseline_method.py)."""

    def test_the_notes_drc_figures_reproduce_through_the_old_links(self, sized):
        assert rows(sized({}), "chc")["COD"]["multiple"] == pytest.approx(9.93, abs=0.01)
        assert rows(sized({"source": "ihme"}), "chc")["COD"]["multiple"] == pytest.approx(4.84, abs=0.01)
        # GiveWell's Nigeria figure is GBD 2019: before Nigeria's 2022 rotavirus vaccine, so today's 47% coverage is
        # taken out (rule 2), 20.5x; deaths alone gave 21.45x
        assert rows(sized({"source": "givewell"}), "chc")["NGA"]["multiple"] == pytest.approx(20.46, abs=0.01)

    def test_a_policy_with_no_figure_for_a_place_keeps_the_models_and_says_so(self, sized):
        got = sized({"source": "givewell"})
        chc = next(m for m in got["models"] if m["model"] == "chc")
        assert rows(got, "chc")["COD"]["multiple"] == pytest.approx(9.93, abs=0.01)
        assert chc["judgement"]["baseline_fallback_countries"] == ["Democratic Republic of the Congo"]

    def test_average_is_now_the_geometric_blend_of_igme_and_gbd_2023(self):
        got = sources.resolve(sources.from_params({"source": "average"}), "chc", "NGA")
        assert got["values"]["deaths"] == pytest.approx((327.53 * 157.241) ** 0.5)

    def test_each_place_carries_its_result_under_every_source(self, sized):
        spread = {s["source"]: s for s in rows(sized({}), "chc")["COD"]["source_spread"]}
        assert set(spread) == {"igme", "who_ghe", "gbd"}
        assert spread["igme"]["multiple"] == pytest.approx(9.93, abs=0.01)
        assert spread["gbd"]["multiple"] == pytest.approx(4.84, abs=0.01)
        assert spread["gbd"]["release"] == "IHME GBD 2023" and "ihme_gbd2023" in spread["gbd"]["citation"]
        assert rows(sized({}), "mbw")["NGA"]["source_spread"]

    def test_every_alternative_figure_has_a_named_source(self):
        for entry in sources.registry()["inputs"].values():
            for figs in entry["figures"].values():
                for f in figs:
                    assert f["citation"] and f["release"] and f["year"] and f["source"] in sources.families()


class TestRange:
    def test_the_rule_at_twenty_percent(self):
        f = ranges.factors(20)
        assert f["low"]["multiple"] == pytest.approx(0.64 / 1.2) and f["high"]["multiple"] == pytest.approx(1.44 / 0.8)
        assert f["low"]["deaths_averted"] == pytest.approx(0.64) and f["high"]["deaths_averted"] == pytest.approx(1.44)
        assert ranges.band(10, "cost_per_death", 20) == pytest.approx(
            {"low": 10 * 0.8 / 1.44, "high": 10 * 1.2 / 0.64}
        )

    def test_every_result_carries_a_range_and_mbws_is_downside_only(self, sized):
        got = sized({})
        chc, mbw = rows(got, "chc")["NGA"], rows(got, "mbw")["NGA"]
        assert chc["range"]["multiple"]["low"] == pytest.approx(chc["multiple"] * 0.64 / 1.2)
        assert chc["range"]["multiple"]["high"] == pytest.approx(chc["multiple"] * 1.44 / 0.8)
        assert mbw["range"]["multiple"]["high"] == pytest.approx(mbw["multiple"])
        assert mbw["range"]["multiple"]["low"] < mbw["multiple"]
        o = got["overall"]
        for k in ("multiple", "deaths_averted", "cost_per_death"):
            assert o["range"][k]["low"] <= o[k] <= o["range"][k]["high"]
        assert (
            got["range"]["shapes"] == {"chc": "both", "mbw": "downside", "kc": "both"}
            and "11 Nov" in got["range"]["rule"]
        )
        for m in got["models"]:
            assert m["totals"]["range"]["multiple"]

    def test_x_is_a_setting(self, sized):
        got = rows(sized({"range": "10"}), "chc")["NGA"]
        assert got["range"]["multiple"]["low"] == pytest.approx(got["multiple"] * 0.81 / 1.1)

    def test_a_plan_and_its_places_carry_the_range(self, sized):
        got = sized({"models": "chc", "target": "500000"})
        plan = got["models"][0]["plan"]
        assert plan["totals"]["range"]["deaths_averted"]["low"] == pytest.approx(
            plan["totals"]["deaths_averted"] * 0.64
        )
        assert all(p["range"]["multiple"] for p in plan["places"])


@pytest.mark.django_db
def test_a_place_carries_its_fertility_for_richmonds_rule(nigeria):
    from connect_labs.effectiveness.tests.helpers import value

    value(nigeria["ng"], "tfr", 4.6, source="dhs", year=2024)
    value(nigeria["kano"], "tfr", 6.1, source="dhs", year=2024)
    found = people.attach_risk(
        {"places": {"NGA": {"iso3": "NGA", "name": "Nigeria"}}, "grain": "country", "boundaries": {}}
    )
    assert found["places"]["NGA"]["measures"]["tfr"] == 4.6
    territories = people.attach_risk(
        {
            "places": {"KN": {"iso3": "NGA", "name": "Kano"}, "LA": {"iso3": "NGA", "name": "Lagos"}},
            "grain": "territory",
            "boundaries": {"KN": nigeria["kano"], "LA": nigeria["lagos"]},
        }
    )["places"]
    assert territories["KN"]["measures"]["tfr"] == 6.1
    # Lagos has no figure of its own: it takes its country's, and says so
    assert territories["LA"]["measures"]["tfr"] == 4.6 and "country" in territories["LA"]["measures_how"]["tfr"]


class TestPages:
    @pytest.fixture
    def signed_in(self, client, django_user_model, sized):
        client.force_login(django_user_model.objects.create_user(username="st", password="x"))
        return client

    def test_the_plan_spreadsheet_carries_the_range_and_the_stances(self, signed_in):
        from django.urls import reverse

        r = signed_in.get(reverse("cea:market_plan_csv"), {"models": "mbw", "target": "100000", "st.gap": "on"})
        lines = r.content.decode().splitlines()
        assert "multiple range low,multiple range high,deaths averted range low,deaths averted range high" in lines[0]
        assert any(line.startswith("range rule,") and "11 Nov" in line for line in lines)
        assert any(line.startswith("stances,MBW breastfeeding gap: Scale by the gap") for line in lines)

    def test_the_api_answer_carries_the_stances_panel_and_the_range(self, signed_in):
        from django.urls import reverse

        got = signed_in.get(reverse("cea:market_data"), {"models": "chc", "source": "ihme"}).json()
        assert got["stances"]["baseline"]["sources"] == ["gbd"] and got["overall"]["range"]["multiple"]
        assert got["link"]["sources"] == "gbd" and "source" not in got["link"]

    def test_the_models_page_shows_the_stances_and_the_range_rule(self, signed_in):
        from django.urls import reverse

        r = signed_in.get(reverse("cea:models"), {"model": "mbw"})
        assert r.status_code == 200
        body = r.content.decode()
        assert "Dimagi delivery confidence" in body and "effectiveness/stances.js" in body and "downside" in body
