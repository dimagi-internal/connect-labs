"""Rank countries, What matters most, Compare programs and Deploy funding: the pages render, and one budget shared by
several programmes goes to the best results first."""

import json
import re

import pytest
from django.urls import reverse

from connect_labs.effectiveness import budget, engine, explore, funding, market
from connect_labs.effectiveness.scenario import PlanLimits
from connect_labs.effectiveness.views import planning, results

PEOPLE = {
    "NGA": {"name": "Nigeria", "iso3": "NGA", "units": 2_000_000, "measures": {"nmr": 39.0}},
    "NER": {"name": "Niger", "iso3": "NER", "units": 1_000_000, "measures": {"nmr": 32.8}},
    "ZAF": {"name": "South Africa", "iso3": "ZAF", "units": 1_000_000, "measures": {"nmr": 11.0}},
}


@pytest.fixture(scope="module")
def sized():
    return [market.size(m, PEOPLE, {}, 6.0, {"reach": 50.0}) for m in engine.MODELS]


def test_a_budget_is_spent_once_on_the_best_results_first(sized):
    p = funding.plan(sized, 20e6)
    xs = [line["multiple"] for line in p["lines"]]
    assert xs == sorted(xs, reverse=True)
    assert p["totals"]["cost"] == pytest.approx(20e6) and p["unspent"] == pytest.approx(0)
    assert all(line["full"] for line in p["lines"][:-1])
    best = max(r["multiple"] for m in sized for r in m["rows"])
    assert xs[0] == pytest.approx(best)


def test_a_line_is_what_market_size_says_of_that_country(sized):
    rows = {(m["model"], r["iso3"]): r for m in sized for r in m["rows"]}
    for line in funding.plan(sized, 1e12)["lines"]:
        r = rows[line["model"], line["iso3"]]
        assert line["cost"] == pytest.approx(r["market_usd"])
        assert line["deaths_averted"] == pytest.approx(r["deaths_averted"])


def test_the_limits_hold(sized):
    def isos(**limits):
        return {line["iso3"] for line in funding.plan(sized, 20e6, funding.Limits(**limits))["lines"]}

    assert all(line["multiple"] >= 12 for line in funding.plan(sized, 1e12, funding.Limits(floor=12))["lines"])
    assert len(isos(max_countries=1)) == 1
    assert "NGA" in isos() and "NGA" not in isos(exclude=frozenset({"NGA"}))


def test_a_country_under_the_smallest_amount_gets_nothing(sized):
    p = funding.plan(sized, 1e12, funding.Limits(min_country=40e6))
    by_iso = {}
    for line in p["lines"]:
        by_iso[line["iso3"]] = by_iso.get(line["iso3"], 0) + line["cost"]
    assert p["left_out_small"] and all(v >= 40e6 * 0.9999 for v in by_iso.values())


def test_more_money_never_buys_less_and_this_budget_is_marked(sized):
    steps = funding.steps(sized, 20e6)
    deaths = [s["totals"]["deaths_averted"] for s in steps]
    assert deaths == sorted(deaths)
    assert [s["budget"] for s in steps if s["mine"]] == [20e6] and steps[-1]["most"]
    assert funding.steps([], 20e6) == []


def _lopsided(model: str) -> dict:
    # the best country can take only a few people, so "the first country by multiple" and "the country the best plan
    # leans on most" differ: the two allocators once disagreed exactly here
    people = {k: {**v, "units": 5_000_000} for k, v in PEOPLE.items()}
    best = max(market.size(model, people, {}, 6.0)["rows"], key=lambda r: r["multiple"])["iso3"]
    people[best] = {**people[best], "units": 1_000}
    return market.size(model, people, {}, 6.0, {"reach": 50.0})


@pytest.mark.parametrize("model", engine.MODELS)
@pytest.mark.parametrize("lopsided", [False, True])
@pytest.mark.parametrize("budget_usd,most", [(20e6, None), (20e6, 1), (1e12, None), (5e6, 2)])
def test_one_programmes_funding_plan_is_market_sizes_budget_plan(sized, model, lopsided, budget_usd, most):
    # Deploy funding and Market size answer "what does this budget buy" with one allocator (budget.plan ->
    # market.plan): the same places, in the same order, the same people and dollars, under the same most-countries
    # rule.
    m = _lopsided(model) if lopsided else next(s for s in sized if s["model"] == model)
    mine = funding.plan([m], budget_usd, funding.Limits(max_countries=most))
    theirs = budget.plan([dict(r) for r in m["rows"]], budget_usd, PlanLimits(max_countries=most))
    assert [(line["key"], line["model"]) for line in mine["lines"]] == [(p["key"], model) for p in theirs["places"]]
    for line, p in zip(mine["lines"], theirs["places"]):
        assert line["reached"] == pytest.approx(p["reached"]) and line["cost"] == pytest.approx(p["cost"])
    for k in ("cost", "people", "deaths_averted", "countries"):
        assert mine["totals"][k] == pytest.approx(theirs["totals"][k])
    assert mine["unspent"] == pytest.approx(theirs["budget"]["unspent"])


def test_several_programmes_share_one_plan_and_a_country_can_carry_each(sized):
    p = funding.plan(sized, 1e12)
    assert {line["model"] for line in p["lines"]} == set(engine.MODELS)
    assert len({(line["model"], line["iso3"]) for line in p["lines"]}) == len(p["lines"])


def test_a_chc_place_is_priced_in_one_unit_at_country_and_region_grain(monkeypatch):
    # Rank countries quotes CHC per child per campaign (result.OUTPUTS); Market size's rows carry it per child a year
    # (market.UNITS). By region the rows came from Market size, so a region's price, and its "Cost for", read twice a
    # country's at two campaigns a year. A place at its country's own figures is priced the same at either grain.
    whole_country = {"NGA": {"name": "Nigeria", "iso3": "NGA", "country": "Nigeria", "units": 1_000_000}}
    monkeypatch.setattr(
        planning.sizing,
        "market_of",
        lambda scenario: {"models": [market.size("chc", whole_country, {}, 6.0)]},
    )
    region = planning.region_places("chc", {"iso": "NGA"})[0]
    country = next(p for p in results.country_places("chc") if p["iso3"] == "NGA")
    assert region["price"] == pytest.approx(country["price"])
    assert region["x"] == pytest.approx(country["x"])
    assert planning.per_counted_person("chc") == pytest.approx(1 / engine.defaults("chc")["campaigns"])
    assert planning.per_counted_person("kc") == planning.per_counted_person("mbw") == 1


def _data(body: str) -> dict:
    return json.loads(
        re.search(r'<script id="planner-data" type="application/json">(.*?)</script>', body, re.S).group(1)
    )


PAGES = ("rank", "matters", "compare", "funding")


@pytest.mark.django_db
class TestPages:
    @pytest.fixture
    def client_in(self, client, django_user_model):
        client.force_login(django_user_model.objects.create_user(username="plan", password="x"))
        return client

    @pytest.mark.parametrize("name", [*PAGES, "funding_data"])
    def test_each_needs_a_login(self, client, name):
        assert client.get(reverse(f"cea:{name}")).status_code == 302

    @pytest.mark.parametrize("name", PAGES)
    def test_each_renders_under_the_menu(self, client_in, name):
        resp = client_in.get(reverse(f"cea:{name}"))
        body = resp.content.decode()
        assert resp.status_code == 200 and 'data-testid="cea-tabs"' in body and _data(body)["page"] == name

    @pytest.mark.parametrize("name", PAGES)
    def test_only_rank_countries_draws_a_map(self, client_in, name):
        body = client_in.get(reverse(f"cea:{name}")).content.decode()
        on_rank = name == "rank"
        assert ("mapbox-gl.js" in body) is on_rank and ("effectiveness/areamap" in body) is on_rank
        assert ("shapes_url" in _data(body)) is on_rank
        if on_rank:
            assert _data(body)["shapes_url"] == reverse("cea:workspace_shapes")

    @pytest.mark.parametrize(
        "model, noun", [("chc", "children under 5"), ("mbw", "births"), ("kc", "low-birthweight")]
    )
    def test_each_country_carries_everyone_the_programme_is_for(self, client_in, monkeypatch, model, noun):
        from connect_labs.effectiveness.views import planning

        seen = []
        made_up = {"people": 1234.0, "people_partial": False}
        monkeypatch.setattr(planning, "people_counts", lambda m, isos: seen.append((m, isos)) or {"ZZZ": made_up})
        d = _data(client_in.get(reverse("cea:rank"), {"model": model}).content.decode())
        # counted for exactly the countries ranked, wherever they are (a scenario alone would count Africa only)
        assert seen == [(model, [p["iso3"] for p in d["places"]])]
        assert noun in d["counts"]["noun"] and d["counts"]["how"] and d["counts"]["short"]
        # a country with no count says so, rather than leaving the column out
        assert all(p["people"] is None and p["people_partial"] is False for p in d["places"] if p["iso3"] != "ZZZ")

    def test_people_counts_are_market_sizes_whole_count_by_country(self, monkeypatch):
        from connect_labs.effectiveness.views import planning

        found = {"places": {}}
        asked = []
        monkeypatch.setattr(
            planning.people, "people_by_place", lambda q, grain, everywhere: asked.append(q.iso_codes) or found
        )
        monkeypatch.setattr(
            planning.people,
            "for_model",
            lambda f, m: {
                "AAA": {"iso3": "AAA", "units": 500.0, "partial": True},
                "BBB": {"iso3": "BBB", "units": None, "partial": False},
            },
        )
        got = planning.people_counts("chc", ["IND", "BEN", "IND"])
        assert got == {"AAA": {"people": 500.0, "people_partial": True}}
        # the countries named are the ones counted, India included
        assert [sorted(c.upper() for c in a) for a in asked] == [["BEN", "IND"]]
        assert planning.people_counts("chc", []) == {}

    @pytest.mark.parametrize("model", engine.MODELS)
    def test_the_ranking_is_the_results_pages_countries_best_first(self, client_in, model):
        d = _data(client_in.get(reverse("cea:rank"), {"model": model}).content.decode())
        xs = [p["x"] for p in d["places"]]
        assert xs and xs == sorted(xs, reverse=True)
        top = d["places"][0]
        assert top["x"] == pytest.approx(explore.run(model, top["inputs"])["headline"]["multiple"])
        # saving and opening scenarios here uses the same saved scenarios as Market size
        assert d["scenarios_url"] == reverse("cea:scenarios") and d["csrf"]

    def test_by_region_it_ranks_each_region_of_the_countries_picked_with_every_source_and_its_year(
        self, client_in, monkeypatch
    ):
        from connect_labs.effectiveness.views import planning

        def row(name, x, un, ihme):
            spread = [
                {"source": "igme", "short": "UN IGME", "multiple": un, "year": 2024},
                {"source": "gbd", "short": "IHME GBD", "multiple": ihme, "year": 2023},
                {"source": "who_ghe", "short": "WHO GHE", "multiple": 99.0, "year": 2021, "shown_only": True},
            ]
            return {
                "iso3": "BEN",
                "country": "Benin",
                "key": name,
                "name": name,
                "multiple": x,
                "modelled": True,
                "cost_per_person": 3.68,
                "source_spread": spread,
                "units_all": 1000.0 if name == "Alibori" else None,
                "partial": name == "Alibori",
            }

        asked = []
        rows = [row("Littoral", 6.5, 6.5, 4.1), row("Alibori", 11.6, 11.6, 8.1)]
        monkeypatch.setattr(
            planning.sizing, "market_of", lambda s: asked.append(s) or {"models": [{"model": "chc", "rows": rows}]}
        )
        q = {"model": "chc", "grain": "territory", "iso": "ben", "baseline_method": "latest"}
        d = _data(client_in.get(reverse("cea:rank"), q).content.decode())
        assert d["grain"] == "territory" and d["iso"] == ["BEN"]
        assert [r["name"] for r in d["regions"]] == ["Alibori, Benin", "Littoral, Benin"]
        top = d["regions"][0]
        # Market size's $3.68 a child a year, quoted per child per campaign as the country rows are
        assert top["x"] == 11.6 and top["price"] == pytest.approx(3.68 / engine.defaults("chc")["campaigns"])
        assert top["lowest"] == 8.1
        # each region's whole eligible population (100%), and whether it is only a floor
        assert (top["people"], top["people_partial"]) == (1000.0, True)
        assert (d["regions"][1]["people"], d["regions"][1]["people_partial"]) == (None, False)
        # the figure shown beside only is left out; each source carries its data year
        assert top["by_source"] == [
            {"short": "UN", "x": 11.6, "year": 2024},
            {"short": "IHME", "x": 8.1, "year": 2023},
        ]
        s = asked[0]
        assert s.places.grain == "territory" and s.places.iso == ("BEN",) and s.models == ("chc",)

    def test_by_region_with_no_country_picked_sizes_nothing(self, client_in, monkeypatch):
        from connect_labs.effectiveness.views import planning

        monkeypatch.setattr(planning.sizing, "market_of", lambda s: pytest.fail("sized with no country picked"))
        d = _data(client_in.get(reverse("cea:rank"), {"model": "chc", "grain": "territory"}).content.decode())
        assert d["grain"] == "territory" and d["regions"] == [] and d["iso"] == []
        d = _data(client_in.get(reverse("cea:rank"), {"model": "chc", "iso": "BEN"}).content.decode())
        assert d["grain"] == "country" and d["regions"] == []

    def test_the_plan_is_made_over_the_people_market_size_counts(self, client_in, monkeypatch, sized):
        from connect_labs.effectiveness.views import planning

        asked = []
        monkeypatch.setattr(planning.sizing, "market_of", lambda s: asked.append(s) or {"models": sized})
        j = client_in.get(reverse("cea:funding_data"), {"budget": "20000000", "share": "30"}).json()
        assert j["totals"]["cost"] == pytest.approx(20e6) and set(j["nouns"]) == set(engine.MODELS)
        assert asked[0].models == tuple(engine.MODELS)
        assert all(asked[0].dials_for(m)["reach"] == 30 for m in engine.MODELS)

    @pytest.mark.parametrize("name", ["matters", "compare", "funding"])
    def test_each_offers_the_data_source_and_keeps_the_one_picked(self, client_in, name):
        d = _data(client_in.get(reverse(f"cea:{name}"), {"sources": "gbd"}).content.decode())
        assert d["source"]["key"] == "latest|gbd|" and d["source"]["params"] == {"sources": "gbd"}
        assert len(d["source"]["options"]) > 2

    def test_compare_puts_each_programme_under_the_source_picked_with_every_sources_figure_beside(self, client_in):
        un = _data(client_in.get(reverse("cea:compare")).content.decode())["by_model"]["chc"]
        ihme = _data(client_in.get(reverse("cea:compare"), {"sources": "gbd"}).content.decode())["by_model"]["chc"]
        nga_un, nga_ihme = (next(p for p in got if p["iso3"] == "NGA") for got in (un, ihme))
        assert nga_ihme["x"] < nga_un["x"]  # the source picked moves the figure
        shorts = [s["short"] for s in nga_un["by_source"]]
        assert "UN" in shorts and "IHME" in shorts and nga_un["lowest"] == min(s["x"] for s in nga_un["by_source"])

    def test_the_plan_is_made_on_the_source_picked_and_carries_every_sources_figure(
        self, client_in, monkeypatch, sized
    ):
        from connect_labs.effectiveness.views import planning

        asked = []
        monkeypatch.setattr(planning.sizing, "market_of", lambda s: asked.append(s) or {"models": sized})
        j = client_in.get(reverse("cea:funding_data"), {"budget": "20000000", "sources": "gbd"}).json()
        assert asked[0].baseline.method == {"sources": "gbd"}
        assert set(j["by_source"]) == set(engine.MODELS) and "NGA" in j["by_source"]["chc"]


def test_a_countrys_sources_are_said_with_the_lowest_and_a_warning_where_they_disagree():
    from connect_labs.effectiveness.views import results

    def got(un, ihme):
        return {"by_source": [{"short": "UN", "x": un, "year": 2024}, {"short": "IHME", "x": ihme, "year": 2023}]}

    s = results.source_summary(got(12.0, 13.0), 6.0)
    assert s["text"] == "UN 2024 12.0x · IHME 2023 13.0x · Lowest 12.0x" and s["warn"] == "" and s["ihme"]
    assert results.source_summary(got(10.0, 6.0), 6.0)["warn"] == (
        "The lowest is 40% below the highest. Check before quoting."
    )
    assert "whether it clears the 6.0x bar" in results.source_summary(got(6.5, 5.9), 6.0)["warn"]
    assert results.source_summary({}, 6.0) is None
