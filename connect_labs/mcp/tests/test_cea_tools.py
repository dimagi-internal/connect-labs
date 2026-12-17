"""cea_model_run: the explorer's engine, for an agent."""

from __future__ import annotations

import pytest

from connect_labs.effectiveness import explore
from connect_labs.labs import canopy
from connect_labs.mcp import token_scopes
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools import cea


def test_it_is_the_answer_the_explorer_gives_for_the_same_inputs():
    got = cea.cea_model_run(None, model="chc", overrides={"cost": 2.5})
    want = explore.run("chc", {"cost": 2.5})
    assert got["run"]["headline"]["multiple"] == pytest.approx(want["headline"]["multiple"])
    assert got["run"]["overrides"] == {"cost": 2.5}
    assert any(r["key"] == "full_x" for r in got["run"]["chain"])


def test_it_matches_the_live_sheets_headline_at_the_models_own_inputs():
    assert cea.cea_model_run(None)["run"]["headline"]["multiple"] == pytest.approx(6.095357753901075)


def test_which_components_count_is_an_input():
    both = cea.cea_model_run(None)["run"]["headline"]["multiple"]
    ors_only = cea.cea_model_run(None, overrides={"va_on": 0, "dw_on": 0})["run"]["headline"]["multiple"]
    assert ors_only < both


def test_it_returns_a_link_to_the_page_with_the_inputs_set():
    got = cea.cea_model_run(None, model="mbw", overrides={"cost": 12})
    assert got["explorer_path"].startswith("/labs/cea/models/?")
    assert "models=mbw" in got["explorer_path"] and "i.mbw.cost=12.0" in got["explorer_path"]


def test_include_adds_what_is_asked_for_and_nothing_else():
    base = cea.cea_model_run(None)
    assert "sensitivity" in base and "scenarios" not in base and "places" not in base and "inputs" not in base
    more = cea.cea_model_run(None, include=["scenarios", "places", "inputs"])
    assert "sensitivity" not in more
    assert len(more["scenarios"]) == 6 and len(more["places"]) == 47 and all("inputs" not in p for p in more["places"])
    assert {i["key"] for i in more["inputs"]} >= {"ors", "cost", "va_on", "funging"}


def test_each_place_says_where_its_figures_come_from():
    # connect-cea-models 82fdea8 adds input_sources per place; the tool carries it read-only.
    got = {p["iso3"]: p for p in cea.cea_model_run(None, model="chc", include=["places"])["places"]}
    for iso3 in ("NGA", "SOM", "IND", "PAK"):
        assert set(got[iso3]["input_sources"]) == {"ors", "deaths", "vas", "mort659", "rota_gain", "dw_cov", "worm"}
    assert got["SOM"]["input_sources"]["vas"]["basis"] == "admin"
    assert got["PAK"]["input_sources"]["worm"] == {
        "value": 0.0291,
        "source": "GiveWell SCI worm workbook (Jan 2022)",
        "year": 2022,
        "basis": "modelled",
        "note": got["PAK"]["input_sources"]["worm"]["note"],
    }


def test_a_grid_runs_two_inputs_against_each_other():
    got = cea.cea_model_run(None, include=[], grid={"x": "cost", "xs": [1.44, 2.5], "y": "ors", "ys": [0.2, 0.6]})
    assert len(got["grid"]["multiples"]) == 2 and len(got["grid"]["multiples"][0]) == 2


@pytest.mark.parametrize(
    "kwargs, words",
    [
        ({"overrides": {"nope": 1}}, "nope"),
        ({"model": "zzz"}, "Unknown model"),
        ({"include": ["bogus"]}, "bogus"),
        ({"grid": {"x": "cost", "xs": [1], "y": "cost", "ys": [1]}}, "two different"),
    ],
)
def test_bad_requests_are_refused_with_a_reason(kwargs, words):
    with pytest.raises(MCPToolError) as err:
        cea.cea_model_run(None, **kwargs)
    assert words in str(err.value)


def test_it_is_in_the_targeting_read_scope_and_open_to_a_restricted_caller():
    """Arithmetic on vendored public models: nothing in it is a visit, so a no-visit-data token may call it."""
    assert "cea_model_run" in canopy.SCOPE_TOOLS["targeting:read"]
    assert "cea_model_run" in token_scopes.NO_USERVISIT_DATA_TOOLS


def _row(i, **kw):
    base = {
        "id": i,
        "name": f"Opp {i}",
        "org_slug": "partner-a",
        "program_id": 7,
        "service_name": "Child Health Campaign",
        "country": "NG",
        "country_name": "Nigeria",
        "active": True,
        "status": "modelled",
        "status_text": "Modelled",
        "rank": i,
        "total_usd": 1000.0 * i,
        "own_usd": 1000.0 * i,
        "reached": 500 * i,
        "reach_basis": "distinct_people",
        "cost_per_person": 2.0,
        "model_cost_per_person": 1.84,
        # the model's figures re-pricing gives these rows' own multiple and deaths at their cost ($2 a person)
        "model_x": 30.0 / i * 2.0 / 1.84,
        "model_deaths_per_100k": 400.0,
        "x": 30.0 / i,
        "clears_bar": True,
        "deaths_averted": 2.0 * i,
        "cost_per_death": 500.0,
        "baseline_level": "state or province",
        "areas_n": 1,
        "model": "chc",
    }
    base.update(kw)
    return base


class TestOpportunities:
    @pytest.fixture
    def ranking(self, monkeypatch):
        from connect_labs.effectiveness import implementation as cea

        rows = [
            _row(1),
            _row(2),
            _row(3, program_id=8, country="UG", country_name="Uganda", model="mbw"),
            _row(4, status="no_model", status_text="No model", rank=None, model=None),
        ]
        data = {"rows": rows, "bar_x": 6, "generated": "2026-11-10", "source": "src", "totals": {}, "programmes": []}
        from connect_labs.effectiveness.implementation import page

        monkeypatch.setattr(cea, "cached_ranking", lambda *a, **k: data)
        by_programme = lambda rs: [{"program_id": r["program_id"]} for r in rs]  # noqa: E731
        monkeypatch.setattr(cea, "programmes", by_programme)
        monkeypatch.setattr(page, "programmes", by_programme)
        return rows

    def test_it_ranks_filters_and_rolls_up_exactly_the_selection(self, ranking):
        got = cea.cea_opportunities(None, program_id=7)
        assert [r["id"] for r in got["rows"]] == [1, 2] and got["count"] == 2
        assert got["rollup"]["spend"] == pytest.approx(1000 + 2000)
        assert got["rollup"]["people"] == 500 + 1000
        assert got["rollup"]["portfolio_x"] == pytest.approx((30 * 1000 + 15 * 2000) / 3000)

    def test_country_matches_a_name_or_an_alpha_2_and_model_filters(self, ranking):
        assert [r["id"] for r in cea.cea_opportunities(None, country="uganda")["rows"]] == [3]
        assert [r["id"] for r in cea.cea_opportunities(None, country="NG")["rows"]] == [1, 2]
        assert [r["id"] for r in cea.cea_opportunities(None, model="mbw")["rows"]] == [3]

    def test_each_row_carries_the_pages_footnote_markers_and_its_country_link(self, ranking, monkeypatch):
        from connect_labs.effectiveness import register, sources

        monkeypatch.setattr(register, "fallbacks", lambda model, iso3, today=None: [])
        monkeypatch.setattr(sources, "spread", lambda model, iso3: [])
        got = cea.cea_opportunities(None, program_id=7, effectiveness={"confidence": "0.8"})
        assert [n["key"] for n in got["notes"]] == ["choices"]
        assert [r["notes"] for r in got["rows"]] == [[1], [1]]
        assert got["rows"][0]["country_path"].startswith("/labs/cea/countries/NGA/?models=chc&iso=NGA")
        assert "notes" not in ranking[0]  # the ranking's own rows are not touched

    def test_unmodelled_rows_are_left_out_unless_asked_for_by_id(self, ranking):
        assert 4 not in [r["id"] for r in cea.cea_opportunities(None)["rows"]]
        assert [r["id"] for r in cea.cea_opportunities(None, opportunity_ids=[4])["rows"]] == [4]

    def test_limit_caps_the_rows_but_not_the_rollup(self, ranking):
        got = cea.cea_opportunities(None, limit=1)
        assert got["shown"] == 1 and got["count"] == 3 and got["rollup"]["opportunities"] == 3

    def test_detail_needs_one_opportunity_and_returns_the_explorer_links(self, ranking, monkeypatch):
        from connect_labs.effectiveness import implementation as pulse_cea

        monkeypatch.setattr(
            pulse_cea,
            "opportunity_detail",
            lambda i, scenario=None, params=None: {
                "placement": {"areas": 1},
                "result": {"areas": [{"name": "Kaduna"}], "other_inputs": []},
                "explore": [{"path": "/labs/cea/models/?model=chc"}],
            },
        )
        got = cea.cea_opportunities(None, opportunity_ids=[1], detail=True)
        assert got["detail"]["explore"][0]["path"].startswith("/labs/cea/models/")
        with pytest.raises(MCPToolError):
            cea.cea_opportunities(None, program_id=7, detail=True)

    def test_an_unknown_opportunity_is_not_found(self, ranking):
        with pytest.raises(MCPToolError) as err:
            cea.cea_opportunities(None, opportunity_ids=[999])
        assert "999" in str(err.value)

    def test_it_is_not_open_to_a_no_visit_data_token(self):
        """It carries what each opportunity cost and how many people it reached."""
        assert "cea_opportunities" not in token_scopes.NO_USERVISIT_DATA_TOOLS
        assert "cea_model_run" in token_scopes.NO_USERVISIT_DATA_TOOLS


def test_the_sensitivity_can_be_narrowed_to_the_inputs_switched_on():
    full = cea.cea_model_run(None)["sensitivity"]
    cost_only = cea.cea_model_run(None, sensitivity_inputs=["cost"])["sensitivity"]
    assert cost_only["combined"]["n"] == 1 and full["combined"]["n"] > 1
    assert [r["key"] for r in cost_only["rows"] if r["included"]] == ["cost"]


class _FakeSelection:
    """Two countries' areas, as the baseline's selection returns them (the pure sizing needs nothing else)."""

    threshold = 80.0
    method = "subnational_igme"
    countries_unsupported = ["TUN"]
    unit_count = 3

    class _Area:
        def __init__(self, iso, name, u5):
            self.iso_code, self.country_name, self.name = iso, name, name
            self.counts = {"pop_u5": u5, "births_lbw": u5 // 10, "births": 20}
            self.regional_proxy_units = {}

    areas = [_Area("NGA", "Nigeria", 1_000_000), _Area("NGA", "Nigeria", 500_000), _Area("NER", "Niger", 200_000)]


@pytest.fixture
def fake_people(monkeypatch):
    from connect_labs.effectiveness import people

    # grouped by country whatever grain is asked: the tool only has to hand the grain on
    monkeypatch.setattr(
        people,
        "people_by_place",
        lambda question, grain="country", **_: {**people.group_selection(_FakeSelection(), "country"), "grain": grain},
    )


@pytest.mark.django_db
def test_market_size_with_a_model_is_the_market_pages_answer(fake_people):
    got = cea.cea_market_size(None, indicator="u5mr", model="chc", overrides={"cost": 3.0})
    rows = {r["iso3"]: r for r in got["market"]["rows"]}
    assert rows["NGA"]["units"] == 1_500_000 and rows["NER"]["units"] == 200_000
    assert got["market"]["totals"]["market_usd"] == pytest.approx(1_700_000 * rows["NGA"]["cost_per_person"])
    assert got["explorer_path"].startswith("/labs/cea/market/?") and "i.chc.cost=3" in got["explorer_path"]
    # the link is the page's own: the scenario it reads comes back as the one the tool sized
    from urllib.parse import parse_qsl, urlsplit

    from connect_labs.effectiveness.scenario import Scenario

    back = Scenario.from_params(dict(parse_qsl(urlsplit(got["explorer_path"]).query)))
    assert back.models == ("chc",) and back.inputs == {"chc": {"cost": 3.0}} and back.places.indicator == "u5mr"
    assert got["countries_with_no_data"] == ["TUN"] and got["overrides"] == {"cost": 3.0}


@pytest.mark.django_db
def test_the_tool_and_the_page_give_the_same_answer_for_the_same_scenario(fake_people):
    from connect_labs.effectiveness import sizing
    from connect_labs.effectiveness.scenario import Scenario

    got = cea.cea_market_size(None, indicator="u5mr", model="kc", dials={"reach": 60, "extra": -10}, target=100_000)
    page = sizing.market_of(Scenario.from_params(_params(got)))
    assert got["market"] == page["models"][0]


def _params(got):
    from urllib.parse import parse_qsl, urlsplit

    return dict(parse_qsl(urlsplit(got["explorer_path"]).query))


@pytest.mark.django_db
def test_a_target_returns_the_plan_and_links_to_market_size_where_it_is_shown(fake_people):
    got = cea.cea_market_size(None, indicator="u5mr", model="kc", target=100_000, dials={"reach": 60})
    plan = got["plan"]
    assert plan["target"] == 100_000 and plan["feasible"] and plan["totals"]["people"] == pytest.approx(100_000)
    assert got["dials"]["reach"] == 60.0 and got["explorer_path"].startswith("/labs/cea/market/?")
    assert got["market"]["place_risk"]["applies"] is True


@pytest.mark.django_db
def test_territories_and_the_flat_figures_can_be_asked_for(fake_people):
    got = cea.cea_market_size(None, indicator="all", model="kc", grain="territory", place_risk=False)
    assert got["grain"] == "territory" and got["market"]["place_risk"]["on"] is False
    assert "place_risk=0" in got["explorer_path"] and "grain=territory" in got["explorer_path"]


@pytest.mark.parametrize(
    "kw, words",
    [
        ({"dials": {"speed": 5}}, "not a dial"),
        ({"indicator": "nope"}, "Unknown indicator"),
        ({"dials": {"extra": -999}}, "above zero"),
        ({"overrides": {"nonsense": 1}}, "nonsense"),
    ],
)
@pytest.mark.django_db
def test_a_scenario_that_cannot_run_is_refused_in_words(fake_people, kw, words):
    with pytest.raises(MCPToolError) as e:
        cea.cea_market_size(None, **{"indicator": "u5mr", "model": "kc", **kw})
    assert e.value.code == "BAD_REQUEST" and words in str(e.value)


@pytest.mark.django_db
def test_every_requested_country_left_out_is_named_with_why(fake_people):
    """connect-labs#3371: a code outside Labs' scope used to vanish, neither counted nor reported."""
    got = cea.cea_market_size(None, indicator="all", model="chc", iso_codes=["NGA", "NER", "FRA", "XYZ"])
    assert got["countries_with_no_data"] == ["TUN", "France", "XYZ"]
    assert [(e["iso3"], e["why"]) for e in got["not_sized"]] == [("FRA", "out_of_scope"), ("XYZ", "unknown_code")]
    assert all(e["reason"] for e in got["not_sized"])


def test_market_size_needs_a_model_or_a_unit_cost():
    with pytest.raises(MCPToolError):
        cea.cea_market_size(None, indicator="u5mr")
    with pytest.raises(MCPToolError):
        cea.cea_market_size(None, indicator="u5mr", model="nope")


@pytest.mark.django_db
class TestSavedScenarios:
    @pytest.fixture
    def ann(self, django_user_model):
        return django_user_model.objects.create_user(username="ann", password="x")

    @pytest.fixture
    def bob(self, django_user_model):
        return django_user_model.objects.create_user(username="bob", password="x")

    SAVE = dict(
        name="Sahel",
        models=["chc", "kc"],
        indicator="u5mr",
        threshold=80,
        iso_codes=["NGA", "NER"],
        bar=8,
        dials={"chc": {"reach": 50}},
        overrides={"chc": {"cost": 3}},
    )

    def test_a_scenario_saved_with_structured_arguments_is_the_pages_link(self, ann):
        got = cea.cea_scenario_save(ann, **self.SAVE)
        assert got["created"] and got["params"] == {
            "models": "chc,kc",
            "indicator": "u5mr",
            "threshold": "80",
            "iso": "NGA,NER",
            "bar": "8",
            "chc_reach": "50",
            "i.chc.cost": "3",
        }
        assert got["open_path"] == f"/labs/cea/market/?scenario={got['id']}"

    def test_a_plan_is_saved_whole_grain_target_limits_ceilings_price_basis_and_trust(self, ann):
        got = cea.cea_scenario_save(
            ann,
            name="A million",
            models=["kc"],
            grain="territory",
            target=1_000_000,
            min_place=5000,
            max_countries=10,
            max_conflict=10,
            max_remote=40,
            cost_basis="observed",
            trust=80,
            place_risk=False,
        )
        assert got["params"] == {
            "models": "kc",
            "grain": "territory",
            "target": "1000000",
            "min_place": "5000",
            "max_countries": "10",
            "max_conflict": "10",
            "max_remote": "40",
            "cost_basis": "observed",
            "trust": "80",
            "place_risk": "0",
        }

    @pytest.mark.parametrize("off", [False, "false", "0", "no"])
    def test_the_place_risk_switch_is_off_however_the_caller_spells_false(self, ann, off):
        got = cea.cea_scenario_save(ann, name=f"flat {off}", models=["kc"], place_risk=off)
        assert got["params"]["place_risk"] == "0"

    @pytest.mark.parametrize("on", [True, "true", "1", None])
    def test_and_on_adds_nothing(self, ann, on):
        got = cea.cea_scenario_save(ann, name=f"scaled {on}", models=["kc"], place_risk=on)
        assert "place_risk" not in got["params"]

    def test_a_default_plan_adds_nothing_to_the_link(self, ann):
        got = cea.cea_scenario_save(ann, name="Plain", models=["kc"], grain="country", cost_basis="model", trust=100)
        assert got["params"] == {"models": "kc"}

    def test_it_lists_what_is_yours_and_what_is_shared_and_opens_one_with_its_numbers(self, ann, bob):
        mine = cea.cea_scenario_save(ann, **self.SAVE)
        cea.cea_scenario_save(bob, name="Open", models=["kc"], shared=True)
        listed = cea.cea_scenarios(ann)
        assert [s["name"] for s in listed["mine"]] == ["Sahel"] and [s["name"] for s in listed["shared"]] == ["Open"]
        one = cea.cea_scenarios(ann, id=mine["id"], run=True)
        assert one["name"] == "Sahel" and [m["model"] for m in one["market"]["models"]] == ["chc", "kc"]
        assert one["market"]["models"][0]["dials"]["reach"] == 50.0

    def test_the_rules_are_the_pages(self, ann, bob):
        mine = cea.cea_scenario_save(ann, **self.SAVE)
        with pytest.raises(MCPToolError) as e:
            cea.cea_scenario_save(ann, **self.SAVE)
        assert e.value.code == "CONFLICT"
        with pytest.raises(MCPToolError) as e:
            cea.cea_scenarios(bob, id=mine["id"])
        assert e.value.code == "NOT_FOUND"
        with pytest.raises(MCPToolError) as e:
            cea.cea_scenario_save(None, name="x", models=["chc"])
        assert e.value.code == "PERMISSION_DENIED"

    @pytest.mark.parametrize(
        "extra, words",
        [
            ({"dials": {"nope": {"reach": 5}}}, "not a model"),
            ({"dials": {"chc": {"speed": 5}}}, "not a dial"),
            ({"overrides": {"chc": {"nonsense": 5}}}, "nonsense"),
        ],
    )
    def test_a_scenario_that_names_nothing_real_is_refused_with_a_reason(self, ann, extra, words):
        with pytest.raises(MCPToolError) as e:
            cea.cea_scenario_save(ann, name="x", models=["chc"], **extra)
        assert e.value.code == "BAD_REQUEST" and words in str(e.value)

    def test_a_restricted_caller_can_keep_and_group_scenarios_but_not_delete_them(self):
        # A scenario holds its link's settings, the public models' results for them and its owner's name: no user
        # visit data. So the no-user-visit address reads, saves, groups and freezes them; deleting stays full-access.
        from connect_labs.mcp import tool_registry

        assert (
            tool_registry.get_tool("cea_scenario_save").is_write
            and not tool_registry.get_tool("cea_scenarios").is_write
        )
        assert {"cea_scenarios", "cea_scenario_groups"} <= token_scopes.NO_USERVISIT_DATA_TOOLS
        assert {"cea_scenario_save", "cea_scenario_group_save", "cea_scenario_freeze"} <= (
            token_scopes.DEFINITION_WRITE_TOOLS
        )
        assert "cea_scenario_delete" not in token_scopes.RESTRICTED_TOOLS


@pytest.mark.django_db
def test_the_tool_takes_the_plans_limits_and_how_far_to_trust_the_places(fake_people):
    got = cea.cea_market_size(
        None,
        indicator="u5mr",
        model="kc",
        target=100_000,
        min_place=1_000,
        max_countries=1,
        max_conflict=12,
        max_remote=30,
        trust=50,
        dials={"reach": 60},
    )
    assert got["plan"]["limits"] == {
        "min_place": 1000.0,
        "max_countries": 1,
        "caps": {"max_conflict": {"value": 12.0, "left_out": 0}, "max_remote": {"value": 30.0, "left_out": 0}},
        "left_out": 0,
        "left_out_small": 0,
    }
    assert "trust=50" in got["explorer_path"] and "max_countries=1" in got["explorer_path"]
    assert "max_conflict=12" in got["explorer_path"] and "max_remote=30" in got["explorer_path"]
    # the same scenario on the page is the same answer
    from connect_labs.effectiveness import sizing
    from connect_labs.effectiveness.scenario import Scenario

    assert got["market"] == sizing.market_of(Scenario.from_params(_params(got)))["models"][0]


@pytest.mark.django_db
def test_the_tool_can_price_from_delivered_programmes_and_says_what_it_used(fake_people, monkeypatch):
    from connect_labs.effectiveness import observed, sizing

    monkeypatch.setattr(sizing, "observed_costs", lambda: {"kc": {"NGA": observed.Observed(30.0, 400, 3, 12_000.0)}})
    got = cea.cea_market_size(None, indicator="u5mr", model="kc", cost_basis="observed")
    nga = next(r for r in got["market"]["rows"] if r["iso3"] == "NGA")
    assert nga["price_observed"] == 30.0 and nga["price_model"] == 60 and nga["cost_per_person"] == pytest.approx(42.0)
    assert "cost_basis=observed" in got["explorer_path"]
    plain = cea.cea_market_size(None, indicator="u5mr", model="kc")
    assert next(r for r in plain["market"]["rows"] if r["iso3"] == "NGA")["cost_per_person"] == 60


@pytest.mark.django_db
class TestScenarioGroupTools:
    @pytest.fixture
    def ann(self, django_user_model):
        return django_user_model.objects.create_user(username="ann", password="x")

    def test_a_group_is_made_with_its_scenarios_in_order_then_listed_and_compared(self, ann, monkeypatch):
        from connect_labs.effectiveness import scenario_groups

        monkeypatch.setattr(
            scenario_groups,
            "headline_for",
            lambda r: {"deaths": 20_000.0, "cost": 60e6, "cost_per_death": 3000.0, "multiple": 13.0},
        )
        a = cea.cea_scenario_save(ann, name="one", models=["kc"], target=1_000_000)
        b = cea.cea_scenario_save(
            ann, name="two", models=["kc"], target=1_000_000, max_remote=40, derived_from=a["id"]
        )
        g = cea.cea_scenario_group_save(
            ann, name="A million", question="How?", summary="So far.", scenario_ids=[b["id"], a["id"]]
        )
        assert g["created"] and [s["name"] for s in g["scenarios"]] == ["two", "one"]
        listed = cea.cea_scenario_groups(ann)["groups"]
        assert listed[0]["summary"] == "So far." and len(listed[0]["scenarios"]) == 2
        got = cea.cea_scenario_groups(ann, id=g["id"], reference=a["id"])
        assert got["reference"] == a["id"] and "scenario" not in got["scenarios"][0]
        assert got["scenarios"][0]["differs"] == [
            "Plan · Most people beyond two hours' walk of care: 40% of a place's people (the reference has none)"
        ]
        # each scenario described in the CEA's own terms, the same description everywhere
        desc = got["scenarios"][0]["description"]
        assert desc["programmes_text"] == "Kangaroo Care"
        assert [a["title"] for a in desc["areas"]][:4] == ["Baseline", "Counterfactual", "Effectiveness", "Cost"]
        assert [i["control"] for i in desc["plan"]["changes"]] == ["target", "max_remote"]
        assert cea.cea_scenarios(ann, id=b["id"])["description"] == desc
        assert cea.cea_scenario_groups(ann, id=g["id"], compare=False)["summary"] == "So far."
        assert cea.cea_scenario_groups(ann, id=g["id"], compare=False)["scenarios"][0]["description"] == desc
        # only the scenarios asked for, measured from the first of them when the reference is not among them
        c = cea.cea_scenario_save(ann, name="three", models=["kc"], target=1_000_000, max_conflict=10)
        cea.cea_scenario_group_save(ann, name="A million", overwrite=True, scenario_ids=[b["id"], a["id"], c["id"]])
        some = cea.cea_scenario_groups(ann, id=g["id"], scenario_ids=[c["id"], a["id"]], reference=b["id"])
        assert [s["id"] for s in some["scenarios"]] == [a["id"], c["id"]] and some["reference"] == a["id"]
        assert some["selected"] == [a["id"], c["id"]]

    def test_delete_a_scenario_or_a_group_and_only_your_own(self, ann, django_user_model):
        bob = django_user_model.objects.create_user(username="bob2", password="x")
        a = cea.cea_scenario_save(ann, name="one", models=["kc"], target=1_000_000)
        g = cea.cea_scenario_group_save(ann, name="G", scenario_ids=[a["id"]])
        with pytest.raises(MCPToolError):
            cea.cea_scenario_delete(bob, scenario_id=a["id"])
        with pytest.raises(MCPToolError):
            cea.cea_scenario_delete(ann)
        assert cea.cea_scenario_delete(ann, group_id=g["id"]) == {"deleted": "group", "id": g["id"]}
        assert cea.cea_scenarios(ann, id=a["id"])["name"] == "one"  # the scenario was kept, ungrouped
        assert cea.cea_scenario_delete(ann, scenario_id=a["id"])["deleted"] == "scenario"
        assert cea.cea_scenarios(ann)["mine"] == []

    def test_saving_into_a_group_that_is_not_yours_is_refused(self, ann, django_user_model):
        bob = django_user_model.objects.create_user(username="bob", password="x")
        theirs = cea.cea_scenario_group_save(bob, name="theirs")
        with pytest.raises(MCPToolError):
            cea.cea_scenario_save(ann, name="x", models=["kc"], group=theirs["id"])


def test_cea_investigations_returns_the_tracker_with_live_ranges_and_read_only_linked_figures():
    from connect_labs.effectiveness import investigations

    got = cea.cea_investigations(None)
    assert [t["key"] for t in got["tiers"]] == ["above_bar", "pipeline", "exploratory", "linked", "not_modelling"]
    above = {e["labs_model"]: e for e in got["tiers"][0]["entries"]}
    assert above["chc"]["range"]["base"] == pytest.approx(explore.run("chc")["headline"]["multiple"])
    assert got["linked_figures"]["smc"]["label"] == investigations.LINKED_LABEL.format(publisher="GiveWell")
    assert got["page_path"] == "/labs/cea/investigations/"
    linked = cea.cea_investigations(None, tier="linked")
    assert [t["key"] for t in linked["tiers"]] == ["linked"]
    assert all(e["range"] is None for e in linked["tiers"][0]["entries"])


def test_cea_investigations_is_in_the_targeting_read_scope_and_open_to_a_restricted_caller():
    assert "cea_investigations" in canopy.SCOPE_TOOLS["targeting:read"]
    assert "cea_investigations" in token_scopes.NO_USERVISIT_DATA_TOOLS


# ------------------------------------------------------------------------------------------- one row per country


@pytest.mark.django_db
def test_market_size_by_country_is_the_pages_table_for_several_programmes(fake_people):
    from connect_labs.effectiveness import bycountry, sizing
    from connect_labs.effectiveness.scenario import Scenario

    got = cea.cea_market_size(None, indicator="u5mr", models=["chc", "mbw", "kc"], by_country=True)
    t = got["by_country"]
    assert [c["model"] for c in t["columns"]] == ["chc", "mbw", "kc"]
    assert sorted(r["iso3"] for r in t["rows"]) == ["NER", "NGA"]
    page = sizing.market_of(Scenario.from_params(_params(got)))
    paths = [r.pop("path") for r in t["rows"]]
    assert t == bycountry.of_scenario(page)
    assert paths[0].startswith("/labs/cea/countries/") and "models=chc%2Cmbw%2Ckc" in paths[0]
    assert got["csv_path"].startswith("/labs/cea/market/by-country.csv?")
    assert all({"n", "key", "short", "text"} <= set(n) for n in t["notes"])


@pytest.mark.django_db
def test_several_programmes_need_by_country_and_overrides_need_one(fake_people):
    with pytest.raises(MCPToolError, match="by_country"):
        cea.cea_market_size(None, indicator="u5mr", models=["chc", "mbw"])
    with pytest.raises(MCPToolError, match="single model"):
        cea.cea_market_size(None, indicator="u5mr", models=["chc", "mbw"], by_country=True, overrides={"cost": 2})


@pytest.mark.django_db
class TestByCountryTools:
    @pytest.fixture
    def ann(self, django_user_model):
        return django_user_model.objects.create_user(username="ann", password="x")

    def test_a_group_by_country_has_a_column_group_per_scenario(self, ann, fake_people):
        a = cea.cea_scenario_save(ann, name="S — CHC as published", models=["chc"], indicator="u5mr")
        b = cea.cea_scenario_save(
            ann, name="S — MBW with 30 Nov changes", models=["mbw"], indicator="u5mr", iso_codes=["NGA"]
        )
        g = cea.cea_scenario_group_save(ann, name="Twelve", scenario_ids=[a["id"], b["id"]])
        got = cea.cea_scenario_groups(ann, id=g["id"], by_country=True)
        assert [c["label"] for c in got["columns"]] == ["CHC — as published", "MBW — with 30 Nov changes"]
        niger = next(r for r in got["rows"] if r["iso3"] == "NER")
        # scenarios are alternatives: a country's deaths are the most any gives, never their sum
        deaths = [c["deaths"] for c in niger["cells"].values() if c and c.get("deaths") is not None]
        assert niger["deaths"] == max(deaths) and not got["additive"]
        assert niger["path"].endswith(f"?group={g['id']}")
        assert got["csv_path"] == f"/labs/cea/groups/{g['id']}/by-country.csv"
        one = cea.cea_scenario_groups(ann, id=g["id"], by_country=True, scenario_ids=[b["id"]])
        assert (
            len(one["columns"]) == 1 and one["columns"][0]["scenario_id"] == b["id"] and one["selected"] == [b["id"]]
        )
        assert one["csv_path"] == f"/labs/cea/groups/{g['id']}/by-country.csv?sel={b['id']}"

    def test_country_inputs_list_every_input_and_what_the_scenario_changed(self, ann, fake_people):
        s = cea.cea_scenario_save(
            ann, name="Cheap CHC", models=["chc"], indicator="u5mr", overrides={"chc": {"cost": 2}}
        )
        got = cea.cea_country_inputs(ann, iso3="nga", scenario_id=s["id"])
        assert got["iso3"] == "NGA" and got["page_path"] == f"/labs/cea/countries/NGA/?scenario={s['id']}"
        reg = got["registers"][0]
        inputs = {i["key"]: i for i in reg["programmes"][0]["inputs"]}
        assert inputs["cost"]["ran_at"] == 2.0 and inputs["cost"]["changed_by"] == "this scenario"
        assert inputs["dw_cov"]["year"] == 2018 and inputs["dw_cov"]["basis"] == "survey"
        assert reg["programmes"][0]["counts"]["present"] == 1_500_000

    def test_country_inputs_take_a_link_and_a_group(self, ann, fake_people):
        got = cea.cea_country_inputs(None, iso3="SOM", params={"models": "chc", "indicator": "u5mr"})
        reg = got["registers"][0]
        assert reg["country"] in ("SOM", "Somalia") and not reg["sized"]
        weak = {w["key"] for w in reg["programmes"][0]["fallbacks"]}
        assert {"vas", "dw_cov", "worm"} <= weak

    def test_the_country_tool_reads_as_the_visitor(self):
        from connect_labs.labs import canopy

        assert "cea_country_inputs" in canopy.SCOPE_TOOLS["scenarios:read"]


# ---- regions: a country narrowed to the regions named in it ---------------------------------------------------------


@pytest.fixture
def two_states(db):
    from connect_labs.effectiveness.tests.helpers import boundary

    boundary(0, "Nigeria", "NGA", 0, 0, size=2)
    boundary(1, "Kano", "NGA-KN", 0, 0)
    boundary(1, "Kaduna", "NGA-KD", 1, 0)


def test_market_size_takes_regions_by_name_and_says_what_it_sized(fake_people, two_states):
    got = cea.cea_market_size(
        None, indicator="all", model="chc", iso_codes=["NER"], regions=["NGA:Kano", "NGA:kaduna"]
    )
    assert _params(got)["regions"] == "NGA:NGA-KN,NGA:NGA-KD" and _params(got)["iso"] == "NER"
    assert got["places_asked"]["text"] == "Niger; Nigeria: Kano, Kaduna"


def test_regions_that_are_not_regions_are_refused_with_the_choices(two_states):
    with pytest.raises(MCPToolError, match="Its regions: Kaduna, Kano"):
        cea.cea_market_size(None, indicator="all", model="chc", regions=["NGA:Atlantis"])
    with pytest.raises(MCPToolError, match="give `model`"):
        cea.cea_market_size(None, indicator="all", basis="per_capita", unit_cost=1, regions=["NGA:Kano"])


def test_a_saved_scenario_keeps_the_regions_the_tool_was_given(two_states, django_user_model):
    ann = django_user_model.objects.create_user(username="ann", password="x")
    got = cea.cea_scenario_save(ann, name="Two states", models=["chc"], iso_codes=["NGA"], regions=["NGA:Kano"])
    # a country with regions named is those regions: it is not also kept whole
    assert got["params"] == {"models": "chc", "regions": "NGA:NGA-KN"}


def test_the_tools_offer_regions():
    from connect_labs.mcp.tool_registry import get_tool

    for name in ("cea_market_size", "cea_scenario_save"):
        assert get_tool(name).input_schema["properties"]["regions"]["items"] == {"type": "string"}
