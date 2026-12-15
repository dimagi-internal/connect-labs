"""Rank countries, What matters most, Compare programs and Deploy funding: the pages render, and one budget shared by
several programmes goes to the best results first."""

import json
import re

import pytest
from django.urls import reverse

from connect_labs.effectiveness import engine, explore, funding, market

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

    @pytest.mark.parametrize("model", engine.MODELS)
    def test_the_ranking_is_the_results_pages_countries_best_first(self, client_in, model):
        d = _data(client_in.get(reverse("cea:rank"), {"model": model}).content.decode())
        xs = [p["x"] for p in d["places"]]
        assert xs and xs == sorted(xs, reverse=True)
        top = d["places"][0]
        assert top["x"] == pytest.approx(explore.run(model, top["inputs"])["headline"]["multiple"])

    def test_the_plan_is_made_over_the_people_market_size_counts(self, client_in, monkeypatch, sized):
        from connect_labs.effectiveness.views import planning

        asked = []
        monkeypatch.setattr(planning.sizing, "market_of", lambda s: asked.append(s) or {"models": sized})
        j = client_in.get(reverse("cea:funding_data"), {"budget": "20000000", "share": "30"}).json()
        assert j["totals"]["cost"] == pytest.approx(20e6) and set(j["nouns"]) == set(engine.MODELS)
        assert asked[0].models == tuple(engine.MODELS)
        assert all(asked[0].dials_for(m)["reach"] == 30 for m in engine.MODELS)
