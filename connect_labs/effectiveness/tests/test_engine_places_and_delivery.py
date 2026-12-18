"""The engine, the place layer and one delivery valued, end to end: the models' own formulas, invented places.

Places and figures are invented; the model specs are the real vendored ones.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from decimal import Decimal

import pytest
from django.urls import reverse

from connect_labs.effectiveness import baseline, engine
from connect_labs.effectiveness import implementation as cea
from connect_labs.effectiveness import place_risk, places, result
from connect_labs.effectiveness.tests.helpers import value as _value
from connect_labs.labs.indicators.models import IndicatorValue
from connect_labs.pulse import costs
from connect_labs.pulse.models import PulseEvent, PulseOpportunity, PulseWork

#: The agreed rule (owner, 9 and 15 Dec 2026): the model sets no figure for Nigeria, so a place in it is 4 x its
#: newborn mortality: the reference 13% is scaled by is 32.5.
NGA_REF = place_risk.reference("kc", "NGA")

SUMMARY = json.loads((cea.DATA).read_text(encoding="utf-8"))


# --------------------------------------------------------------------- engine
class TestEngine:
    @pytest.mark.parametrize("model", engine.MODELS)
    def test_every_column_the_spec_worked_out_is_reproduced(self, model):
        s = engine.spec(model)
        base = engine.defaults(model)
        want = s["results"]
        got = {"Your inputs": engine.run(model)}
        for j, sc in enumerate(s["scenarios"]):
            got[f"Scenario {j + 1}: {sc['name']}"] = engine.run(model, sc["sets"])
        for j in (0, 1):
            got[f"Check {j + 1}"] = engine.run(model, column=f"check{j}")
        assert base  # the spec carries its inputs
        for col, rows in want.items():
            for key, v in rows.items():
                assert got[col][key] == pytest.approx(v, rel=1e-12, abs=1e-12), (col, key)

    def test_the_grey_columns_give_givewells_published_multiples(self):
        assert round(engine.run("chc", column="check0")["full_x"], 2) == 6.12
        assert round(engine.run("chc", column="check1")["full_x"], 2) == 12.22
        assert round(engine.run("kc", column="check0")["x"], 1) == 6.0
        assert round(engine.run("kc", column="check1")["x"], 1) == 12.5
        assert round(engine.run("mbw", column="check0")["x"], 2) == 17.73
        assert round(engine.run("mbw", column="check1")["x"], 2) == 13.54

    def test_the_per_country_summary_is_derived_from_the_specs(self):
        # effectiveness/data/cea_models.json is written by `effectiveness_vendor` from the specs, never typed.
        for iso2, c in SUMMARY["countries"].items():
            for m in engine.MODELS:
                r = result.model_country_result(m, c["iso3"])
                assert r["x"] == pytest.approx(c[m]["x"], rel=1e-12), (iso2, m)
                assert r["price"] == pytest.approx(c[m]["unit_cost"], rel=1e-12)
                assert r["deaths_per_100k"] == pytest.approx(c[m]["deaths_per_100k"], rel=1e-12)

    def test_kangaroo_care_by_country_follows_the_place_risk_rule_not_one_flat_figure(self):
        # The summary once gave KC 10.31x in every country (the model's 13% everywhere). Under the default rule
        # (choices.PLACE_RISK, owner 9 and 15 Dec 2026) it is 4 x the country's newborn mortality, so it varies.
        kc = {c["iso3"]: c["kc"]["x"] for c in SUMMARY["countries"].values()}
        assert len({round(v, 6) for v in kc.values()}) > len(kc) // 2
        # Uganda is the model's own case: its 9.6% risk, at the model's other inputs
        own = place_risk.MODEL_SETS["kc"]["UGA"]
        assert kc["UGA"] == pytest.approx(engine.run("kc", {"post_ref": own})["x"], rel=1e-12)
        # Nigeria: 4 x its UN IGME newborn mortality (per 1,000), the figure Results by country shows
        nmr = engine.country("mbw", "NGA")["inputs"]["nmr"]
        assert kc["NGA"] == pytest.approx(engine.run("kc", {"post_ref": 4 * nmr / 1000})["x"], rel=1e-12)
        assert kc["NGA"] != pytest.approx(engine.run("kc")["x"])

    def test_india_and_pakistan_are_places_beside_the_45(self):
        # connect-cea-models 3f012ac adds IND and PAK (its EXTRA_PLACES) to the CHC and MBW specs, from the same
        # sources and scripts as the 45. Their multiples are not pinned here: connect-cea-models publishes them in
        # non_ssa_results.json, which is not vendored, and each model version moves them (at MBW 1.0, Labs gave
        # CHC 1.84x / 4.81x and MBW 7.25x / 14.36x for IND / PAK, the same as that file).
        for m in ("chc", "mbw"):
            assert len(engine.spec(m)["places"]) == 47
            for iso3 in ("IND", "PAK"):
                place = engine.country(m, iso3)
                got = engine.run(m, place["inputs"])["full_x" if m == "chc" else "x"]
                assert math.isfinite(got) and got > 0, (m, iso3, got)

    def test_each_place_input_says_where_it_comes_from_and_matches_the_number_run(self):
        # connect-cea-models' input_sources: per input its value, source, data year and basis (a closed set).
        bases = {"survey", "admin", "modelled", "median", "default"}
        for m in ("chc", "mbw"):
            for iso3, place in engine.spec(m)["places"].items():
                src = engine.place_input_sources(m, iso3)
                assert set(src) == set(place["inputs"]), (m, iso3)
                for k, s in src.items():
                    assert s["value"] == place["inputs"][k], (m, iso3, k)
                    assert s["basis"] in bases and s["source"], (m, iso3, k)
        nga = engine.place_input_sources("chc", "NGA")
        assert nga["ors"]["basis"] == "survey" and nga["deaths"]["source"].startswith("UN IGME / CA CODE 2024")
        assert engine.place_input_sources("chc", "IND")["worm"]["basis"] == "median"
        assert engine.place_input_sources("kc", "NGA") == {} and engine.place_input_sources("chc", "XXX") == {}

    def test_kc_risk_in_the_model_itself_is_one_13_percent(self):
        # the spec's own default; a country's figure scales it (place_risk), see the test above
        assert engine.defaults("kc")["post_ref"] == 0.13

    def test_a_formula_can_only_do_arithmetic(self):
        with pytest.raises(ValueError):
            engine.evaluate("__import__('os').system('true')", {})
        assert engine.evaluate("IF(i_a>1,MIN(i_a,3),0)", {"i_a": 5}) == 3


# ---------------------------------------------------------------- place layer
@pytest.mark.django_db
class TestBaseline:
    def test_an_area_takes_its_own_figure_and_says_where_it_came_from(self, nigeria):
        v = baseline.Baselines([nigeria["kano"]]).for_area("chc", "NGA", nigeria["kano"])
        assert v["ors"].value == pytest.approx(0.20)
        assert v["ors"].level == "state or province"
        assert v["ors"].measured_at == "Kano"
        assert v["ors"].country_value == engine.country("chc", "NGA")["inputs"]["ors"]

    def test_diarrhoea_deaths_scale_with_the_areas_child_mortality_as_the_model_does(self, nigeria):
        country = engine.country("chc", "NGA")["inputs"]["deaths"]
        v = baseline.Baselines([nigeria["kano"], nigeria["lagos"]])
        assert v.for_area("chc", "NGA", nigeria["kano"])["deaths"].value == pytest.approx(country * 1.5)
        assert v.for_area("chc", "NGA", nigeria["lagos"])["deaths"].value == pytest.approx(country * 0.5)

    def test_with_nothing_local_it_takes_the_models_country_figure_not_another_sources(self, nigeria):
        # Labs holds a national vitamin A figure, but the model's own country figure wins at country level,
        # so a place with nothing more local is valued exactly as the published per-country result.
        _value(nigeria["ng"], "vitamin_a_coverage", 90.0)
        v = baseline.Baselines([nigeria["kano"]]).for_area("chc", "NGA", nigeria["kano"])
        assert v["vas"].value == engine.country("chc", "NGA")["inputs"]["vas"]
        assert v["vas"].level == "model country figure"
        # An input with no recipe at all says so (worm burden has one since Dec 2026: ESPEN's prevalence pattern).
        assert "no area figure" in v["rota_gain"].how
        # worm burden's recipe with no ESPEN figure for the area: the country's figure, said plainly
        assert v["worm"].level == "model country figure"

    def test_mbw_scales_the_countrys_newborn_mortality_by_the_areas(self, nigeria):
        v = baseline.Baselines([nigeria["kano"]]).for_area("mbw", "NGA", nigeria["kano"])
        country = engine.country("mbw", "NGA")["inputs"]["nmr"]
        assert v["nmr"].value == pytest.approx(country * 40 / 30)
        assert v["nmr"].level == "state or province"
        # the infant rate is made with it: Kano's newborn rate + the country's later deaths x its 1-59 month gap
        inputs = engine.country("mbw", "NGA")["inputs"]
        gap = (150 - 40) / (100 - 30)
        assert v["imr"].value == pytest.approx(v["nmr"].value + (inputs["imr"] - inputs["nmr"]) * gap)
        assert v["imr"].level == "state or province"

    def test_mbws_infant_rate_never_comes_from_another_source_than_its_newborn_rate(self, nigeria):
        # A survey's low infant rate used to be set against IGME's newborn rate, and the model subtracts them.
        _value(nigeria["ng"], "imr", 70.0, source="igme")
        _value(nigeria["kano"], "imr", 20.0, source="dhs_calibrated")
        with_survey = baseline.Baselines([nigeria["kano"]]).for_area("mbw", "NGA", nigeria["kano"])
        assert with_survey["imr"].value > with_survey["nmr"].value
        IndicatorValue.objects.filter(indicator="imr").delete()
        without = baseline.Baselines([nigeria["kano"]]).for_area("mbw", "NGA", nigeria["kano"])
        assert with_survey["imr"].value == pytest.approx(without["imr"].value)

    def test_mbw_with_no_newborn_figure_scales_both_by_under_five_mortality(self, nigeria):
        v = baseline.Baselines([nigeria["lagos"]]).for_area("mbw", "NGA", nigeria["lagos"])
        inputs = engine.country("mbw", "NGA")["inputs"]
        assert v["nmr"].value == pytest.approx(inputs["nmr"] * 0.5)
        assert v["imr"].value == pytest.approx(inputs["imr"] * 0.5)

    def test_mbw_under_five_mortality_below_the_newborn_rate_never_gives_negative_deaths(self, nigeria):
        IndicatorValue.objects.filter(boundary=nigeria["kano"], indicator="u5mr").update(value=35.0)
        v = baseline.Baselines([nigeria["kano"]]).for_area("mbw", "NGA", nigeria["kano"])
        assert v["imr"].value > v["nmr"].value

    def test_a_ratio_is_only_taken_within_one_series(self, nigeria):
        # A DHS survey figure for the area has no national DHS figure to compare with here.
        lagos = nigeria["lagos"]
        IndicatorValue.objects.filter(boundary=lagos, indicator="u5mr").delete()
        _value(lagos, "u5mr", 40.0, source="dhs")
        v = baseline.Baselines([lagos]).for_area("chc", "NGA", lagos)
        assert v["deaths"].level == "model country figure"

    def test_kc_risk_is_scaled_to_the_areas_newborn_mortality(self, nigeria):
        # Owner decision 2026-12-02: a delivered Kangaroo Care opportunity is valued at the newborn mortality of the
        # places it worked in, as Market size sizes one (``place_risk``): the model's 13% x local NMR / Nigeria's
        # reference (NGA_REF).
        v = baseline.Baselines([nigeria["kano"], nigeria["lagos"]])
        kano = v.for_area("kc", "NGA", nigeria["kano"])["post_ref"]
        assert kano.value == pytest.approx(0.13 * 40 / NGA_REF)
        assert kano.level == "state or province"
        assert kano.measured_at == "Kano"
        assert kano.country_value == pytest.approx(0.13 * 30 / NGA_REF)
        # Lagos has no newborn mortality of its own: the country's, scaled by its under-five mortality (50 / 100).
        lagos = v.for_area("kc", "NGA", nigeria["lagos"])["post_ref"]
        assert lagos.value == pytest.approx(0.13 * 15 / NGA_REF)

    def test_kc_at_country_figures_takes_the_countrys_newborn_mortality(self, nigeria):
        v = baseline.Baselines([], countries=["NGA"]).for_area("kc", "NGA", None)["post_ref"]
        assert v.value == pytest.approx(0.13 * 30 / NGA_REF)
        assert v.level == "country"

    def test_kc_with_no_newborn_mortality_keeps_the_models_own_risk(self):
        assert baseline.Baselines([]).for_area("kc", "NGA", None) == {}


# ------------------------------------------------------------- one delivery
def _opp(oid, service="chc", country="NG"):
    return PulseOpportunity.objects.create(
        opportunity_id=oid,
        name=f"Opp {oid}",
        org_slug=f"org-{oid}",
        service_slug=service,
        country=country,
        currency="USD",
        usd_rate=Decimal("1"),
        end_date=dt.date(2026, 1, 1),
    )


_seq = [0]


def _visit(oid, lat, lon, status="approved"):
    _seq[0] += 1
    PulseEvent.objects.create(
        connect_visit_id=70000 + _seq[0],
        opportunity_id=oid,
        field_ts=dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc),
        sync_ts=dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc),
        lat=lat,
        lon=lon,
        status=status,
    )


def _work(oid, usd, who):
    _seq[0] += 1
    PulseWork.objects.create(
        work_key=f"imp-w{_seq[0]}",
        opportunity_id=oid,
        worker_hash="w",
        payment_unit_id=1,
        beneficiary_key=who,
        status="approved",
        approved_count=1,
        created_ts=dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc),
        usd_to_worker=Decimal(str(usd)),
        usd_to_org=Decimal("0"),
    )


@pytest.fixture(autouse=True)
def _fresh():
    costs.invalidate()
    yield
    costs.invalidate()


@pytest.mark.django_db
class TestPlaces:
    def test_visits_are_placed_in_their_area_and_shared_by_count(self, nigeria):
        _opp(1)
        for _ in range(3):
            _visit(1, 0.5, 0.5)  # Kano
        _visit(1, 0.5, 1.5)  # Lagos
        _visit(1, 0.5, 1.6, status="rejected")  # not approved: not counted
        _visit(1, 5.0, 5.0)  # outside every area
        assert places.opportunity_places([1]) == {}  # nothing stored until the timer runs
        places.refresh({1: "NGA"})
        p = places.opportunity_places([1])[1]
        assert [(a.boundary.name, a.visits) for a in p.areas] == [("Kano", 3), ("Lagos", 1)]
        assert p.areas[0].share == pytest.approx(0.75)
        assert (p.visits, p.unplaced) == (5, 1)
        from connect_labs.pulse.models import PulseScalar

        # The level used is stored with the placement, so a page can say which it was.
        assert PulseScalar.objects.get(key=places.SCALAR_KEY).value["opps"]["1"]["level"] == 1


@pytest.mark.django_db
@pytest.mark.usefixtures("un_default")
class TestEndToEnd:
    def test_a_campaign_in_kano_is_valued_with_kanos_figures(self, nigeria):
        _opp(1)
        for i in range(10):
            _visit(1, 0.5, 0.5)
            _work(1, 1.0, f"child-{i}")
        from connect_labs.effectiveness.tasks import refresh_opportunity_places

        assert refresh_opportunity_places() == 1  # the timed task places every modelled opportunity
        row = next(r for r in cea.ranking()["rows"] if r["id"] == 1)
        country = result.model_country_result("chc", "NGA")
        # Kano: more child deaths and less ORS than Nigeria as a whole, so more to avert.
        assert row["model_x"] > country["x"]
        # ORS, diarrhoea deaths and child mortality are Kano's own; the rest are Nigeria's.
        assert row["baseline_level"] == "state or province · 3 of 9"
        assert row["x"] == pytest.approx(row["model_x"] * country["price"] / 1.0)

    def test_without_placed_visits_it_is_valued_at_the_countrys_figures(self, nigeria):
        _opp(2)
        for i in range(10):
            _work(2, 1.0, f"child-{i}")
        row = next(r for r in cea.ranking()["rows"] if r["id"] == 2)
        assert row["model_x"] == pytest.approx(result.model_country_result("chc", "NGA")["x"])
        assert row["baseline_level"] == "country"

    def test_the_end_to_end_page_shows_every_step(self, nigeria, client, django_user_model):
        _opp(3)
        for i in range(4):
            _visit(3, 0.5, 0.5)
            _work(3, 1.0, f"child-{i}")
        places.refresh({3: "NGA"})
        client.force_login(django_user_model.objects.create_user(username="u", email="u@x.org", password="x"))
        url = reverse("cea:implementation_opp", args=[3])
        page = client.get(url)
        assert page.status_code == 200
        body = page.content.decode()
        for text in ("Where it was delivered", "Baseline in those places", "The model, run there", "Kano", "Result"):
            assert text in body
        data = client.get(url + "?format=json").json()
        assert data["result"]["areas"][0]["name"] == "Kano"
        assert data["result"]["areas"][0]["inputs"]["ors"]["value"] == pytest.approx(0.20)
        assert any(c["key"] == "full_x" for c in data["result"]["areas"][0]["chain"])
        assert client.get(reverse("cea:implementation_opp", args=[999])).status_code == 404

    def test_kangaroo_care_in_kano_is_valued_at_kanos_newborn_mortality(self, nigeria, client, django_user_model):
        # Owner decision 2026-12-02: delivered Kangaroo Care is valued at the newborn mortality where it worked.
        _opp(4, service="kmc")
        for i in range(10):
            _visit(4, 0.5, 0.5)
            _work(4, 60.0, f"baby-{i}")
        places.refresh({4: "NGA"})
        row = next(r for r in cea.ranking()["rows"] if r["id"] == 4)
        flat = {"x": engine.run("kc")["x"]}  # the model's one 13%, which NGA_REF scales
        # Kano's newborn mortality (40) is above the reference (NGA_REF, 32.5): worth more than at the
        # flat 13%.
        assert row["model_x"] == pytest.approx(flat["x"] * 40 / NGA_REF, rel=0.02)
        assert row["baseline_level"] == "state or province · 1 of 1"
        client.force_login(django_user_model.objects.create_user(username="k", email="k@x.org", password="x"))
        data = client.get(reverse("cea:implementation_opp", args=[4]) + "?format=json").json()
        post_ref = data["result"]["areas"][0]["inputs"]["post_ref"]
        assert post_ref["value"] == pytest.approx(0.13 * 40 / NGA_REF)
        assert post_ref["measured_at"] == "Kano"

    def test_kangaroo_care_with_no_gps_takes_its_countrys_newborn_mortality(self, nigeria):
        _opp(5, service="kmc")
        for i in range(10):
            _work(5, 60.0, f"baby-{i}")
        row = next(r for r in cea.ranking()["rows"] if r["id"] == 5)
        flat = {"x": engine.run("kc")["x"]}  # the model's one 13%, which NGA_REF scales
        assert row["model_x"] == pytest.approx(flat["x"] * 30 / NGA_REF, rel=0.02)
        assert row["baseline_level"] == "country"


@pytest.mark.django_db
class TestCountrySetByHand:
    """An opportunity whose visits carry no GPS gets the country a person recorded (``PulseCountryOverride``)."""

    def test_an_opportunity_with_no_gps_takes_the_hand_set_country_and_is_valued(self, nigeria):
        from connect_labs.pulse import ingest
        from connect_labs.pulse.models import PulseCountryOverride

        _opp(6, country="")
        for i in range(10):
            _work(6, 1.0, f"child-{i}")
        assert next(r for r in cea.ranking()["rows"] if r["id"] == 6)["status"] == "no_country_data"
        PulseCountryOverride.objects.create(opportunity_id=6, country="ng", note="programme names Nigeria")
        ingest.refresh_opportunity_countries()
        assert PulseOpportunity.objects.get(opportunity_id=6).country == "NG"
        row = next(r for r in cea.ranking()["rows"] if r["id"] == 6)
        assert row["status"] == "modelled"
        assert row["country_basis"] == "set by hand"
        assert row["baseline_level"] == "country"

    def test_gps_wins_over_a_hand_set_country(self, nigeria):
        from connect_labs.pulse import ingest
        from connect_labs.pulse.models import PulseCountryOverride

        _opp(7, country="")
        PulseEvent.objects.create(
            connect_visit_id=99001,
            opportunity_id=7,
            field_ts=dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc),
            sync_ts=dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc),
            lat=0.5,
            lon=0.5,
            status="approved",
            country="NG",
        )
        PulseCountryOverride.objects.create(opportunity_id=7, country="ZM", note="a wrong guess")
        ingest.refresh_opportunity_countries()
        assert PulseOpportunity.objects.get(opportunity_id=7).country == "NG"
        assert next(r for r in cea.ranking()["rows"] if r["id"] == 7)["country_basis"] == "gps"

    def test_the_command_sets_lists_and_clears(self, nigeria):
        from io import StringIO

        from django.core.management import CommandError, call_command

        from connect_labs.pulse.models import PulseCountryOverride

        _opp(8, country="")
        with pytest.raises(CommandError):
            call_command("pulse_set_country", "8", "NG")  # no evidence given
        with pytest.raises(CommandError):
            call_command("pulse_set_country", "8", "XX", note="not a country")
        out = StringIO()
        call_command("pulse_set_country", "8", "ng", note="programme names Nigeria", by="me", stdout=out)
        assert "8 -> NG; the opportunity now reads NG" in out.getvalue()
        out = StringIO()
        call_command("pulse_set_country", list=True, stdout=out)
        assert "8\tNG\tme\tprogramme names Nigeria" in out.getvalue()
        call_command("pulse_set_country", "8", clear=True, stdout=StringIO())
        assert not PulseCountryOverride.objects.filter(opportunity_id=8).exists()


@pytest.mark.django_db
def test_a_district_knows_its_state_and_a_state_itself(nigeria):
    from connect_labs.effectiveness.tests.helpers import boundary

    ward = boundary(2, "Kano Municipal", "NGA-KN-1", 0.2, 0.2, size=0.3)
    got = places.adm1_names([nigeria["kano"], ward])
    assert got == {nigeria["kano"].pk: "Kano", ward.pk: "Kano"}
