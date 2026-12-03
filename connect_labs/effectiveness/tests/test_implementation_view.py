"""The Implementation view: the scenario's dials, the page's price, filters, ranking and roll-up, worked out on the
server (``implementation.pageview``, ``page.view``).

The page used to do this in JavaScript. ``test_it_agrees_with_the_formulas_the_page_used`` is written from that
JavaScript's own arithmetic and holds the server to it across a grid of settings, so moving the arithmetic did not
change a number. The rest pin what the server now owns.
"""

from __future__ import annotations

import itertools

import pytest

from connect_labs.effectiveness import implementation as cea
from connect_labs.effectiveness.implementation import page

BAR = 6.0


def _row(i, **kw):
    """A modelled row, hand-worked: 1,000 people for $4,000 is $4 each; the model gives 20x at a $2 price."""
    base = {
        "id": i,
        "name": f"Opp {i}",
        "org_slug": "partner-a",
        "program_id": 7,
        "service_name": "Child Health Campaign",
        "country": "NG",
        "country_name": "Nigeria",
        "active": True,
        "status": cea.STATUS_MODELLED,
        "status_text": "Modelled",
        "model": "chc",
        "total_usd": 4000.0,
        "own_usd": 4000.0,
        "reached": 1000,
        "model_x": 20.0,
        "model_cost_per_person": 2.0,
        "model_deaths_per_100k": 50.0,
        "cost_per_person": 4.0,
        "x": 10.0,
        "deaths_averted": 0.5,
        "cost_per_death": 8000.0,
        "clears_bar": True,
        "rank": i,
    }
    base.update(kw)
    return base


def _unmodelled(i):
    return _row(
        i,
        status="no_model",
        status_text="No model",
        model=None,
        x=None,
        deaths_averted=None,
        cost_per_death=None,
        clears_bar=None,
        model_x=None,
        model_cost_per_person=None,
        model_deaths_per_100k=None,
        rank=None,
        reached=0,
    )


def _priced(rows, **params):
    """``rows`` under the scenario and the page's view a link sets, as the page's view prices them."""
    sc = cea.scenario_of(params)
    return cea.reprice_rows(rows, sc, cea.view_from(params)["price"], sc.resolved_bar(BAR))


class TestTheDialsAndThePrice:
    def test_the_defaults_change_no_number(self):
        (r,) = _priced([_row(1)])
        assert r["x"] == pytest.approx(10.0) and r["deaths_averted"] == pytest.approx(0.5)
        assert r["cost_per_death"] == pytest.approx(8000.0) and r["reached"] == 1000 and r["clears_bar"] is True

    def test_half_the_effect_halves_the_multiple_and_the_deaths(self):
        (r,) = _priced([_row(1)], chc_effect="50")
        assert r["x"] == pytest.approx(5.0) and r["deaths_averted"] == pytest.approx(0.25)
        assert r["clears_bar"] is False  # 5x is under the 6x bar

    def test_extra_cost_lowers_the_multiple(self):
        (r,) = _priced([_row(1)], chc_extra="4")
        assert r["cost_per_person"] == pytest.approx(8.0) and r["x"] == pytest.approx(5.0)

    def test_the_models_own_price_values_the_people_at_the_models_multiple(self):
        (r,) = _priced([_row(1)], price="model")
        assert r["x"] == pytest.approx(20.0) and r["cost_used"] == pytest.approx(2.0 * 1000)

    def test_counting_fewer_people_for_the_same_spend_raises_their_cost(self):
        (r,) = _priced([_row(1)], chc_counted="50")
        assert r["reached"] == pytest.approx(500) and r["cost_per_person"] == pytest.approx(8.0)

    def test_the_bar_moves_who_clears_it(self):
        rows = [_row(1), _row(2, x=4.0, model_x=8.0)]
        assert [r["clears_bar"] for r in _priced(rows, bar="12")] == [False, False]
        assert [r["clears_bar"] for r in _priced(rows, bar="3")] == [True, True]

    def test_an_unmodelled_row_is_left_alone_and_the_input_rows_are_not_mutated(self):
        base = _row(1)
        out = _priced([base, _unmodelled(2)], chc_effect="10")
        assert base["x"] == 10.0 and out[1]["x"] is None and out[1]["status"] == "no_model"

    def test_it_agrees_with_the_formulas_the_page_used(self):
        """The old ``compute()`` in cea.html, as the page wrote it, against the server across a grid of settings."""

        def page(base, basis, extra, effect, reach):
            eff, people = effect / 100, base["reached"] * reach / 100
            cost = base["model_cost_per_person"] * people if basis == "model" else base["total_usd"] + extra * people
            cpp = cost / people
            x = base["model_x"] * eff * base["model_cost_per_person"] / cpp
            deaths = people * base["model_deaths_per_100k"] / 100000 * eff
            return x, deaths, cost / deaths, cost, cpp, people

        base = _row(1, reached=1234, total_usd=2900.0)
        for basis, extra, effect, reach in itertools.product(
            ("actual", "model"), (0, 0.7, 3), (25, 100, 140), (40, 100)
        ):
            (r,) = _priced([base], price=basis, chc_extra=str(extra), chc_effect=str(effect), chc_counted=str(reach))
            x, deaths, cpd, cost, cpp, people = page(base, basis, extra, effect, reach)
            assert (
                r["x"],
                r["deaths_averted"],
                r["cost_per_death"],
                r["cost_used"],
                r["cost_per_person"],
                r["reached"],
            ) == (
                pytest.approx(x),
                pytest.approx(deaths),
                pytest.approx(cpd),
                pytest.approx(cost),
                pytest.approx(cpp),
                pytest.approx(people),
            )


class TestParsing:
    """The dials are the scenario's (``Scenario.from_params``, as Market size reads them); the price, the ranking and
    the filters are the page's own view (``pageview.view_from``)."""

    def test_a_bad_value_falls_back_to_the_default(self):
        sc = cea.scenario_of({"bar": "-3", "chc_effect": "lots", "mbw_counted": "nan"})
        assert sc.resolved_bar(BAR) == BAR
        assert sc.dials_for("chc")["effect"] == 100.0 and sc.dials_for("mbw")["counted"] == 100.0
        shown = cea.view_from({"price": "nonsense", "rank": "whatever"})
        assert shown["price"] == "actual" and shown["rank"] == "x"

    def test_good_values_are_kept_and_extra_cost_may_be_below_zero(self):
        sc = cea.scenario_of({"bar": "8", "kc_effect": "80", "chc_extra": "-1"})
        assert (sc.resolved_bar(BAR), sc.dials_for("kc")["effect"], sc.dials_for("chc")["extra"]) == (8.0, 80.0, -1.0)
        assert cea.view_from({"price": "model", "rank": "cost_per_death"})["rank"] == "cost_per_death"

    def test_basis_is_the_old_name_of_price(self):
        assert cea.view_from({"basis": "model"})["price"] == "model"

    def test_every_programme_unless_the_link_names_some(self):
        assert sorted(cea.scenario_of({}).models) == sorted(cea.models()["models"])
        assert cea.scenario_of({"models": "chc,zzz"}).models == ("chc",)

    def test_filters(self):
        flt = cea.view_from({"country": " Nigeria ", "active": "1", "min_spend": "500", "q": " Ruwoyd "})
        assert flt["country"] == "Nigeria" and flt["active"] is True
        assert flt["min_spend"] == 500.0 and flt["q"] == "ruwoyd" and flt["modelled"] is False


class TestSelectAndRank:
    ROWS = [
        _row(1, name="Alpha CHC", org_slug="ruwoyd", total_usd=5000.0),
        _row(
            2, name="Beta MBW", model="mbw", country="UG", country_name="Uganda", active=False, total_usd=100.0, x=3.0
        ),
        _row(
            3,
            name="Gamma",
            reached=8000,
            total_usd=32000.0,
            own_usd=32000.0,
            x=20.0,
            cost_per_death=1000.0,
            deaths_averted=4.0,
        ),
        _unmodelled(4),
    ]

    def _select(self, **params):
        sc, flt = cea.scenario_of(params), cea.view_from(params)
        return [r["id"] for r in self.ROWS if cea.passes(r, flt, sc.models)]

    def test_each_filter(self):
        assert self._select() == [1, 2, 3, 4]
        assert self._select(models="chc") == [1, 3, 4]  # an unmodelled row has no model to switch off
        assert self._select(country="Uganda") == [2]
        assert self._select(active="1") == [1, 3, 4]
        assert self._select(modelled="1") == [1, 2, 3]
        assert self._select(min_spend="1000") == [1, 3, 4]
        assert self._select(q="ruwoyd") == [1]

    def test_ranking_by_multiple_puts_the_highest_first_and_unmodelled_last_unranked(self):
        out = cea.rank_rows([dict(r) for r in self.ROWS], "x")
        assert [r["id"] for r in out] == [3, 1, 2, 4] and [r["rank"] for r in out] == [1, 2, 3, None]

    def test_ranking_by_cost_per_death_puts_the_cheapest_first(self):
        out = cea.rank_rows([dict(r) for r in self.ROWS], "cost_per_death")
        assert [r["id"] for r in out][:3] == [3, 1, 2]

    def test_view_returns_the_selection_ranked_and_rolled_up(self, monkeypatch):
        monkeypatch.setattr(page, "programmes", lambda rows: [{"program_id": 7, "n": len(rows)}])
        data = {"rows": [dict(r) for r in self.ROWS], "bar_x": BAR}
        params = {"models": "chc", "rank": "deaths_averted"}
        got = cea.view(cea.scenario_of(params), params, data)
        assert [r["id"] for r in got["rows"]] == [3, 1, 4] and got["totals"]["opportunities"] == 3
        assert got["totals"] == cea.rollup(got["rows"]) and got["programmes"] == [{"program_id": 7, "n": 3}]
        assert got["view"]["rank"] == "deaths_averted" and got["bar_x"] == BAR

    def test_the_multiple_of_a_rollup_is_weighted_by_the_cost_it_was_valued_at(self, monkeypatch):
        monkeypatch.setattr(page, "programmes", lambda rows: [])
        rows = [
            _row(1),
            _row(
                2,
                total_usd=1000.0,
                own_usd=1000.0,
                reached=1000,
                x=40.0,
                deaths_averted=0.5,
                cost_per_death=2000.0,
                model_x=20.0,
            ),
        ]
        got = cea.view(cea.scenario_of({}), {"price": "model"}, {"rows": rows, "bar_x": BAR})
        # Valued at the models' price both rows cost $2,000 and give the model's 20x.
        assert got["totals"]["portfolio_x"] == pytest.approx(20.0)
        assert got["totals"]["cost_per_death"] == pytest.approx(4000.0 / 1.0)
        # The spend shown is what was actually paid, whatever the price.
        assert got["totals"]["spend"] == pytest.approx(5000.0)


@pytest.mark.django_db
class TestPageAndApi:
    @pytest.fixture
    def client_in(self, client, django_user_model):
        from django.core.cache import cache

        cache.clear()
        client.force_login(django_user_model.objects.create_user(username="impl-view", password="x"))
        return client

    def test_the_api_returns_the_view(self, client_in):
        from django.urls import reverse

        got = client_in.get(reverse("cea:implementation_view"), {"price": "model", "rank": "total_usd"}).json()
        assert set(got) >= {"rows", "totals", "programmes", "view", "bar_x", "description", "stances"}
        assert got["view"]["price"] == "model" and got["view"]["rank"] == "total_usd"

    def test_the_page_embeds_the_view_the_url_asks_for(self, client_in):
        from django.urls import reverse

        body = client_in.get(reverse("cea:implementation"), {"bar": "9", "chc_effect": "60"}).content.decode()
        assert '"api_url"' in body and '"bar_x": 9.0' in body and '"effect": 60.0' in body

    def test_both_need_a_login(self, client):
        from django.urls import reverse

        assert client.get(reverse("cea:implementation_view")).status_code == 302


class TestFootnotes:
    """The Implementations ranking marks each multiple with the footnotes Market size and a group use (one vocabulary,
    ``footnotes``), numbered once under the table, and links each country to its inputs under the page's settings."""

    @pytest.fixture
    def inputs(self, monkeypatch):
        from connect_labs.effectiveness import register, sources

        weak = {
            ("chc", "NGA"): [
                {"label": "Deworming", "why": "median of other countries used", "source": None, "basis": "median"}
            ]
        }
        figs = [
            {"source": "igme", "release": "UN IGME 2024", "values": {"u5_diar": 100.0}},
            {"source": "gbd", "release": "IHME GBD 2023", "values": {"u5_diar": 300.0}},
        ]
        monkeypatch.setattr(register, "fallbacks", lambda model, iso3, today=None: weak.get((model, iso3), []))
        monkeypatch.setattr(sources, "spread", lambda model, iso3: figs if (model, iso3) == ("chc", "NGA") else [])

    def test_each_figure_carries_the_notes_that_apply_numbered_once(self, inputs):
        rows = [
            _row(1),
            _row(2, x=3.0, clears_bar=False),
            _row(3, country="UG", country_name="Uganda", model="mbw"),
            _unmodelled(4),
        ]
        notes = page.footnote(rows, {"confidence": "0.8"}, BAR)
        kind = {n["n"]: n["key"] for n in notes}
        assert [kind[n] for n in rows[0]["notes"]] == ["input_fallback", "sources_disagree", "stances"]
        assert [kind[n] for n in rows[1]["notes"]] == ["below_bar", "input_fallback", "sources_disagree", "stances"]
        assert [kind[n] for n in rows[2]["notes"]] == ["stances"]
        assert rows[3]["notes"] == []
        # one number per note, however many rows it marks; each note marked at least once (no orphans)
        assert len({n["text"] for n in notes}) == len(notes)
        assert {n["n"] for n in notes} == {m for r in rows for m in r["notes"]}
        below = next(n for n in notes if n["key"] == "below_bar")
        assert below["text"] == "Below the bar: under 6x GiveWell's benchmark."
        stance = [n["text"] for n in notes if n["key"] == "stances"]
        assert stance[0] == "CHC runs under the stances set on this page: Dimagi delivery confidence: 0.8."
        disagree = next(n for n in notes if n["key"] == "sources_disagree")
        # many countries share one list under the table: a country's input notes name it
        assert disagree["text"].startswith("Nigeria: CHC: published estimates of ")
        assert "UN IGME 2024 100.0" in disagree["text"]
        assert next(n for n in notes if n["key"] == "input_fallback")["text"].startswith(
            "Nigeria: CHC input: Deworming"
        )

    def test_the_models_as_published_carry_no_stance_note_and_a_country_links_with_the_settings(self, inputs):
        from urllib.parse import parse_qs, urlparse

        rows = [_row(1), _unmodelled(2)]
        notes = page.footnote(rows, {}, BAR)
        assert "stances" not in {n["key"] for n in notes}
        rows = [_row(1)]
        page.footnote(rows, {"confidence": "0.8", "baseline_method": "average"}, BAR)
        url = urlparse(rows[0]["country_path"])
        assert url.path == "/labs/cea/countries/NGA/" and rows[0]["iso3"] == "NGA"
        assert parse_qs(url.query) == {
            "models": ["chc"],
            "iso": ["NGA"],
            "st.confidence": ["0.8"],
            "baseline_method": ["average"],
        }

    def test_the_view_returns_the_notes_with_the_rows_and_marks_the_bar_it_was_asked_for(self, inputs, monkeypatch):
        monkeypatch.setattr(page, "programmes", lambda rows: [])  # programme names are the database's
        data = {"rows": [_row(1)], "bar_x": BAR}
        got = page.view(cea.scenario_of({"bar": "12"}), {}, data)  # re-priced, it is 10x
        assert [n["key"] for n in got["notes"]][0] == "below_bar"
        assert "under 12x" in got["notes"][0]["text"] and got["rows"][0]["notes"][0] == 1
        assert "notes" not in data["rows"][0]  # the cached ranking's own rows are not touched
