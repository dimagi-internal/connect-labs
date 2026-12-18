"""Results by country: the page renders each programme with its countries, and every country's figure is the same
engine's as CEA models (a country run through the shared run endpoint gives the figure the page lists)."""

import json
import re

import pytest
from django.urls import reverse

from connect_labs.effectiveness import engine, explore, place_risk
from connect_labs.effectiveness.views.results import TOP_INPUTS, country_places


def _data(body: str) -> dict:
    return json.loads(
        re.search(r'<script id="results-data" type="application/json">(.*?)</script>', body, re.S).group(1)
    )


@pytest.mark.django_db
class TestResultsPage:
    @pytest.fixture
    def client_in(self, client, django_user_model):
        client.force_login(django_user_model.objects.create_user(username="rbc", password="x"))
        return client

    def test_it_needs_a_login(self, client):
        assert client.get(reverse("cea:results")).status_code == 302

    @pytest.mark.parametrize("model", engine.MODELS)
    def test_each_programme_renders_with_its_countries_and_top_inputs(self, client_in, model):
        resp = client_in.get(reverse("cea:results"), {"model": model})
        body = resp.content.decode()
        assert resp.status_code == 200 and "Results by country" in body and 'data-testid="cea-tabs"' in body
        d = _data(body)
        assert d["model"] == model and d["places"] and 0 < len(d["top"]) <= TOP_INPUTS
        keys = {i["key"] for i in d["inputs"]}
        assert set(d["top"]) <= keys
        assert d["sensitivity"]["base"] == pytest.approx(d["published"]["headline"]["multiple"]) and d["deaths_label"]
        assert d["published"]["headline"]["multiple"] == pytest.approx(explore.run(model)["headline"]["multiple"])

    def test_an_unknown_programme_falls_back_to_chc(self, client_in):
        assert _data(client_in.get(reverse("cea:results"), {"model": "nope"}).content.decode())["model"] == "chc"

    def test_live_models_pass_no_version_and_an_unknown_one_is_refused(self, client_in):
        assert _data(client_in.get(reverse("cea:results")).content.decode())["model_version"] == ""
        assert client_in.get(reverse("cea:results"), {"model_version": "no-such-draft"}).status_code == 400

    @pytest.mark.parametrize("model", engine.MODELS)
    def test_a_country_run_through_the_shared_endpoint_gives_the_listed_figure(self, client_in, model):
        d = _data(client_in.get(reverse("cea:results"), {"model": model}).content.decode())
        for p in d["places"][:5]:
            q = {"model": model, **{f"i_{k}": v for k, v in p["inputs"].items()}}
            got = client_in.get(reverse("cea:models_run"), q).json()["run"]["headline"]["multiple"]
            assert got == pytest.approx(p["x"])


class TestKcCountries:
    def test_the_agreed_rule_sets_each_countrys_risk(self):
        rows = {r["iso3"]: r for r in country_places("kc")}
        for iso in ("NGA", "LBR"):
            assert "4 x newborn mortality" in rows[iso]["input_sources"]["post_ref"]["source"]
        assert rows["UGA"]["inputs"]["post_ref"] == pytest.approx(place_risk.MODEL_SETS["kc"]["UGA"])
        other = next(r for k, r in rows.items() if k not in place_risk.MODEL_SETS["kc"])
        assert "4 x newborn mortality" in other["input_sources"]["post_ref"]["source"]


class TestSwitchesReadAsWords:
    def test_a_switch_gives_its_choices_and_a_label_without_codes(self):
        by_key = {i["key"]: i for i in explore.inputs("chc", named=True)}
        assert by_key["dw_on"]["label"] == "Deworming included"
        assert by_key["dw_on"]["options"] == [{"value": 1.0, "text": "Yes"}, {"value": 0.0, "text": "No"}]
        assert [o["text"] for o in by_key["arm"]["options"]] == ["Door to door", "Free pickup"]
        assert by_key["cost"]["options"] is None

    def test_a_page_that_prints_the_number_keeps_the_codes_in_the_label(self):
        # The country input table and the other pages show "2", so the label must still say 2 is free pickup.
        by_key = {i["key"]: i for i in explore.inputs("chc")}
        assert "2 = free pickup" in by_key["arm"]["label"]
        assert by_key["arm"]["options"] is None

    def test_a_coded_row_of_the_working_carries_its_word(self):
        rows = {r["key"]: r for r in explore.run("chc", {"dw_on": 0})["chain"]}
        coded = [r for r in rows.values() if "text" in r]
        assert coded and all("=" not in r["label"] for r in coded)
        assert any(r["text"] == "No" for r in coded)


@pytest.mark.django_db
class TestDataSource:
    @pytest.fixture
    def client_in(self, client, django_user_model):
        client.force_login(django_user_model.objects.create_user(username="rbc-src", password="x"))
        return client

    @pytest.mark.parametrize("model", engine.MODELS)
    def test_a_country_takes_the_chosen_sources_figure(self, client_in, model):
        own = {
            p["iso3"]: p
            for p in _data(client_in.get(reverse("cea:results"), {"model": model}).content.decode())["places"]
        }
        d = _data(
            client_in.get(
                reverse("cea:results"), {"model": model, "baseline_method": "latest", "sources": "gbd"}
            ).content.decode()
        )
        assert d["source"]["label"] == "IHME estimate (GBD 2023)" and d["source"]["params"]
        moved = [p for p in d["places"] if abs(p["x"] - own[p["iso3"]]["x"]) > 1e-6]
        assert moved, "IHME's figures move at least one country"
        # the page's figure for a country is the engine's at the inputs it sends: the same run as CEA models
        p = moved[0]
        q = {"model": model, **{f"i_{k}": v for k, v in p["inputs"].items()}}
        got = client_in.get(reverse("cea:models_run"), q).json()["run"]["headline"]["multiple"]
        assert got == pytest.approx(p["x"])

    def test_a_setting_the_list_does_not_offer_is_offered_too(self, client_in):
        q = {"model": "chc", "baseline_method": "projected", "sources": "igme", "baseline_year": "2030"}
        d = _data(client_in.get(reverse("cea:results"), q).content.decode())
        assert d["source"]["key"] in [o["key"] for o in d["source"]["options"]]

    @pytest.mark.parametrize("model", engine.MODELS)
    def test_changing_source_on_a_countrys_numbers_moves_them_with_it(self, model):
        from connect_labs.effectiveness import sources
        from connect_labs.effectiveness.views import results

        un = results.country_places(model, {})
        ihme = {
            p["iso3"]: p
            for p in results.country_places(
                model, sources.from_params({"baseline_method": "latest", "sources": "gbd"})
            )
        }
        keys = results.moved_inputs(model)
        p = next(p for p in un if any(abs(ihme[p["iso3"]]["inputs"][k] - p["inputs"][k]) > 1e-9 for k in keys))
        carried = {k: p["inputs"][k] for k in keys}
        got = results.swap_source_inputs(model, {**carried, "other": 1.5}, list(ihme.values()), p["iso3"])
        assert all(got[k] == ihme[p["iso3"]]["inputs"][k] for k in keys) and got["other"] == 1.5
        # no country named, or a place it does not know: the reader's numbers stay as they are
        assert results.swap_source_inputs(model, carried, list(ihme.values()), "") == carried
        assert results.swap_source_inputs(model, {}, list(ihme.values()), p["iso3"]) == {}

    def test_cea_models_swaps_a_countrys_death_rates_when_the_source_changes(self, client_in):
        from connect_labs.effectiveness.views import results

        un = {p["iso3"]: p for p in results.country_places("chc", {})}
        key = results.moved_inputs("chc")[0]
        q = {
            "models": "chc",
            # what Results by country carries: every one of the country's inputs, under the old source
            **{f"i.chc.{k}": v for k, v in un["NGA"]["inputs"].items()},
            "baseline_method": "latest",
            "sources": "gbd",
            "swap": "NGA",
        }
        body = client_in.get(reverse("cea:models"), q).content.decode()
        d = json.loads(re.search(r'<script id="explore-data" type="application/json">(.*?)</script>', body, re.S)[1])
        nga = next(p for p in d["places"] if p["iso3"] == "NGA")
        assert d["overrides"][key] == pytest.approx(nga["inputs"][key]) != pytest.approx(un["NGA"]["inputs"][key])
        assert d["run"]["headline"]["multiple"] == pytest.approx(nga["x"], rel=1e-3)

    def test_the_default_moves_nothing(self, client_in):
        d = _data(client_in.get(reverse("cea:results"), {"model": "chc"}).content.decode())
        # each country also carries its result on every source (``results.with_sources``), beside the model's own
        own = [{k: v for k, v in p.items() if k not in ("by_source", "lowest")} for p in d["places"]]
        listed = [
            {k: v for k, v in p.items() if k not in ("source_spread", "source_bracket")} for p in country_places("chc")
        ]
        assert d["source"]["params"] == {} and own == json.loads(json.dumps(listed))
        assert any(p.get("by_source") for p in d["places"])
