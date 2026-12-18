"""One description of a scenario, by the CEA's own areas: every setting has exactly one place, and each area says
what the scenario changes there and the values that matter even when nothing changed."""

import pytest

from connect_labs.effectiveness import choices, describe, engine, groups, sources
from connect_labs.effectiveness.scenario import CAPS, Scenario

AREAS = set(describe.SECTION_ORDER)


def sc(**params):
    return Scenario.from_params(params)


def area(desc, key):
    return next(a for a in desc["areas"] if a["key"] == key)


def changed(desc, key):
    return [i["key"] for i in area(desc, key)["changes"]]


class TestEverySettingHasAPlace:
    def test_the_scenario_is_organised_by_the_sections(self):
        """``Scenario`` holds the programmes, one part per section, and the per-programme dials and inputs: nothing
        else (owner, 2026-12-04)."""
        sections = set(describe.SECTION_ORDER) - {describe.PROGRAMMES}
        assert describe.placed_fields() == sections | {"models", "dials", "inputs"}

    def test_every_setting_a_link_can_carry_has_a_section(self):
        missing = describe.placed_settings() - set(describe.SECTION_OF)
        assert not missing, f"Give these a section: {sorted(missing)}"
        assert set(describe.SECTION_OF.values()) <= AREAS

    def test_a_listed_input_is_held_in_its_own_section(self):
        for c in choices.CHOICES:
            v = next(o.key for o in c.options if o.key != c.default)
            part = getattr(Scenario.from_params({c.key: v}), c.section)
            got = part.method if c.section == "baseline" else part.values
            assert got == {c.key: v}, c.key
        assert Scenario.from_params({"baseline_method": "average"}).baseline.method == {"baseline_method": "average"}
        assert Scenario.from_params({"range": "10"}).other.range == "10"

    def test_no_two_settings_share_a_link_key(self):
        """A listed input's key is the link key itself, so it must not be a dial's ``<model>_<dial>`` (MBW's effect
        size is ``mbw_trials``, not ``mbw_effect``, the effect dial) or any other setting's key."""
        from connect_labs.effectiveness.scenario import KNOBS

        dials = [f"{m}_{k}" for m in engine.MODELS for k in KNOBS]
        others = [k for k in describe.SECTION_OF if not k.startswith("dial.")]
        keys = dials + others
        assert len(keys) == len(set(keys)), sorted(k for k in set(keys) if keys.count(k) > 1)

    def test_an_older_links_st_spelling_is_still_read(self):
        assert Scenario.from_params({"st.mbw_effect": "home"}).effectiveness.values == {"mbw_trials": "home"}
        # without the prefix, mbw_effect is the effect dial
        assert Scenario.from_params({"mbw_effect": "80"}).dials == {"mbw": {"effect": 80.0}}
        assert Scenario.from_params({"st.confidence": "0.8"}).effectiveness.values == {"confidence": "0.8"}
        assert "st.confidence" not in Scenario.from_params({"st.confidence": "0.8"}).to_params()

    def test_a_listed_input_sits_in_the_section_the_models_own_lists_put_the_inputs_it_sets(self):
        for s in choices.CHOICES:
            for opt in s.options:
                for model, inputs in opt.sets.items():
                    for key in inputs:
                        assert groups.group_of(model, key) == describe.SECTION_OF[s.key], (s.key, model, key)

    def test_a_changed_assumption_is_placed_by_the_models_own_lists(self):
        d = describe.describe(sc(models="chc", **{"i.chc.cost": "2", "i.chc.ors": "0.5", "i.chc.benchmark": "0.004"}))
        assert changed(d, "cost") == ["i.chc.cost"]
        assert changed(d, "counterfactual") == ["i.chc.ors"]
        assert changed(d, "other") == ["i.chc.benchmark"]
        item = area(d, "cost")["changes"][0]
        assert item["kind"] == "override" and item["control"] == "i.chc.cost"
        assert item["value"] == "$2.00" and item["model_value"] == "$1.80"


class TestEachArea:
    def test_the_models_as_published_change_nothing_but_still_say_each_areas_values(self):
        d = describe.describe(sc(models="mbw"))
        assert d["summary"]["changed"] == 0 and d["summary"]["badges"] == []
        heads = {a["key"]: [h["value"] for h in a["headline"]] for a in d["areas"]}
        assert heads["baseline"] == ["Most recent estimate per place (UN IGME, IHME GBD 2023)"]
        assert heads["effectiveness"] == [f"{engine.defaults('mbw')['diarr_red']:.1%}"]  # MBW 1.0: 16.0%
        assert heads["cost"][0] == "$10.00 per mother and baby pair, all visits"
        assert area(d, "cost")["reads"][0]["label"] == "Cost"
        assert heads["counterfactual"] == ["1.000"]
        # an unchanged value is plain: nothing in the summary ends "(model)"
        assert not [
            r for a in d["areas"] for r in a["reads"] if "(model" in r["value"] or "(the default)" in r["value"]
        ]

    def test_the_mbw_30_nov_set_is_three_effectiveness_changes(self):
        # the effect size the model does NOT use, at whichever version is vendored (MBW 1.0 used all 6 trials' 16%,
        # MBW 1.1 the home-based trials' 12.6%), so the set always changes three things
        own = engine.defaults("mbw")["diarr_red"]
        effect, value = ("all6", "16.0%") if own == pytest.approx(0.126) else ("home", "12.6%")
        d = describe.describe(sc(models="mbw", **{"later": "richmond", "confidence": "0.8", "mbw_trials": effect}))
        assert changed(d, "effectiveness") == ["confidence", "mbw_trials", "later"]
        assert d["summary"]["badges"] == [{"area": "effectiveness", "title": "Effectiveness", "count": 3}]
        later = next(i for i in area(d, "effectiveness")["items"] if i["key"] == "later")
        assert later["kind"] == "choice" and later["control"] == "later"
        assert later["value"] == "Per country (Richmond's rule)"
        assert later["model_value"] == f"{engine.defaults('mbw')['later']:.1f}"  # MBW 1.0: 2.0
        # the effect the model now uses, said where effectiveness is read
        assert area(d, "effectiveness")["headline"][0]["value"] == f"{value} (chosen)"
        # read once: a changed headline value is said by its change, not twice
        reads = [r["label"] for r in area(d, "effectiveness")["reads"]]
        assert reads == ["Dimagi delivery confidence", "MBW effect size: which trials", "MBW later children"]
        # repeat enrolment rides with Richmond's rule, unchanged
        assert any(i["key"] == "repeat_enrol" and not i["changed"] for i in area(d, "effectiveness")["items"])

    def test_kangaroo_care_flat_risk_is_a_baseline_change(self):
        d = describe.describe(sc(models="kc", place_risk="0"))
        assert changed(d, "baseline") == ["place_risk"]
        item = area(d, "baseline")["changes"][0]
        assert item["control"] == "place_risk" and item["value"] == "The model's 13% everywhere"
        assert "13.0%, the same everywhere" in [h["value"] for h in area(d, "baseline")["headline"]]

    def test_a_baseline_blend_is_a_baseline_change_of_kind_source(self):
        d = describe.describe(sc(models="chc", baseline_method="average"))
        item = area(d, "baseline")["changes"][0]
        assert item["kind"] == "source" and item["control"] == sources.METHOD_KEY
        assert (
            item["value"].startswith("Blend of published estimates")
            and item["model_value"] == "UN estimate (IGME 2024)"
        )

    def test_funging_is_counterfactual_and_the_dials_are_cost_and_effectiveness(self):
        d = describe.describe(sc(models="kc", **{"funging": "all_093", "kc_effect": "80", "kc_extra": "5"}))
        assert changed(d, "counterfactual") == ["funging"]
        assert changed(d, "effectiveness") == ["dial.kc.effect"]
        assert changed(d, "cost") == ["dial.kc.extra"]
        effect = area(d, "effectiveness")["changes"][0]
        assert effect["kind"] == "dial" and effect["control"] == "kc_effect"
        assert effect["value"] == "80% of the model's" and effect["model_value"] == "100%"

    def test_kangaroo_cares_lower_starting_reach_is_not_a_change(self):
        d = describe.describe(sc(models="kc"))
        reach = next(i for i in area(d, "cost")["items"] if i["key"] == "dial.kc.reach")
        assert reach["value"] == "50% of a place's cases" and not reach["changed"]

    def test_the_plan_is_kept_apart_from_the_areas(self):
        d = describe.describe(sc(models="kc", target="1000000", max_remote="40", budget="5000000"))
        assert d["summary"]["changed"] == 0
        assert [i["key"] for i in d["plan"]["changes"]] == ["target", "budget", "max_remote"]
        assert {i["kind"] for i in d["plan"]["items"]} == {"limit"}
        assert len(d["plan"]["items"]) == 4 + len(CAPS)
        assert d["summary"]["badges"] == [{"area": "plan", "title": "Plan", "count": 3}]

    def test_several_programmes_name_whose_setting_it_is(self):
        d = describe.describe(sc(models="chc,kc", chc_effect="90"))
        assert area(d, "effectiveness")["changes"][0]["label"] == "Effect (Child Health Campaign)"
        assert d["programmes_text"] == "Child Health Campaign + Kangaroo Care"


class TestTheModelsValue:
    """Beside a change the summary says "(model: X)": X is the models' own value, and never says "model" again."""

    @pytest.mark.parametrize(
        "params",
        [
            {"baseline_method": "average"},
            {"baseline_method": "average", "sources": "igme,gbd,givewell"},
            {"baseline_method": "conservative"},
            {"baseline_method": "projected", "baseline_year": "2026"},
            {"baseline_method": "latest", "sources": "gbd"},
            {"baseline_method": "latest", "sources": "givewell"},
        ],
    )
    def test_a_changed_baseline_is_shown_beside_the_models_own_un_estimate(self, params):
        d = describe.describe(sc(models="mbw", **params))
        item = next(i for i in area(d, "baseline")["changes"] if i["key"] == sources.METHOD_KEY)
        assert item["model_value"] == "UN estimate (IGME 2024)" == sources.label(sources.MODEL_OWN)

    @pytest.mark.parametrize("params", [{}, {"baseline_method": "latest", "sources": "igme"}])
    def test_the_pages_default_and_the_models_own_baseline_are_not_changes(self, params):
        d = describe.describe(sc(models="mbw", **params))
        assert changed(d, "baseline") == []

    def test_no_model_value_says_model(self):
        params = {
            "models": "chc,kc,mbw",
            "baseline_method": "average",
            "place_risk": "0",
            "cost_basis": "observed",
            "trust": "50",
            "bar": "8",
            "range": "10",
            **{s.key: next(o.key for o in s.options if o.key != s.default) for s in choices.CHOICES},
            **{f"{m}_{k}": "70" for m in ("chc", "kc", "mbw") for k in ("effect", "reach")},
            **{f"{m}_extra": "3" for m in ("chc", "kc", "mbw")},
        }
        d = describe.describe(sc(**params))
        said = [i["model_value"] for i in describe.changes(d)]
        assert len(said) > 12
        assert not [v for v in said if "model" in str(v).lower()], said

    @pytest.mark.parametrize(
        "raw,want",
        [
            ("Model default (2.0)", "2.0"),
            ("100% of the model's", "100%"),
            ("As each model has it (CHC 0.93, MBW and KC 1.0)", "CHC 0.93, MBW and KC 1.0"),
            ("The model's 13% everywhere", "13% everywhere"),
            ("the model's", "its own"),
            ("Off (1.0)", "Off (1.0)"),
            ("UN estimate (IGME 2024)", "UN estimate (IGME 2024)"),
            ("$1.80", "$1.80"),
        ],
    )
    def test_model_text(self, raw, want):
        assert describe.model_text(raw) == want


class TestPlaces:
    def test_named_countries_by_name(self):
        d = describe.describe(sc(models="kc", iso="NGA,NER", grain="territory"))
        assert d["places"]["countries"] == ["Nigeria", "Niger"]
        assert d["places"]["text"] == "2 countries · territories (states and provinces)"
        assert d["summary"]["text"] == "Kangaroo Care · 2 countries · territories (states and provinces)"

    def test_everywhere(self):
        assert describe.describe(sc())["places"]["how"] == "every country with data"

    def test_a_sized_answer_adds_how_many_places_came_back(self):
        payload = {"selection": {"countries": 3, "places": 41}}
        d = describe.describe(sc(models="kc", grain="territory"), payload)
        assert d["places"]["text"] == "3 countries · 41 territories"


@pytest.mark.parametrize(
    "value,fmt,want",
    [(0.126, "0.0%", "12.6%"), (10, '"$"#,##0.00', "$10.00"), (1234.5, "#,##0.0", "1,234.5"), (None, "", "–")],
)
def test_values_read_as_the_models_page_writes_them(value, fmt, want):
    assert describe.fmt(value, fmt) == want
