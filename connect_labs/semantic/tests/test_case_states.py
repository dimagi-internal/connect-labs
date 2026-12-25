"""Case states: the `case_state:` meta, its validation, and how a case is worded from it."""

import copy
import datetime as dt
from pathlib import Path

import pytest

from connect_labs.semantic import case_states as cs
from connect_labs.semantic import compiler
from connect_labs.semantic.layer1 import visit_columns_sql
from connect_labs.semantic.model import resolve_model
from connect_labs.utils import fast_yaml

REGISTRY = Path(__file__).resolve().parents[1] / "registry" / "kmc"


@pytest.fixture
def kmc():
    return (
        fast_yaml.safe_load((REGISTRY / "properties.yml").read_text()),
        fast_yaml.safe_load((REGISTRY / "indicators.yml").read_text()),
    )


def _problems(props, inds):
    return compiler.validate(props, inds)


def test_the_kmc_registry_declares_four_case_states_in_order(kmc):
    props, inds = kmc
    assert _problems(props, inds) == []
    cat = cs.catalog(props)
    assert [s["name"] for s in cat] == [
        "case_state_danger_unreferred",
        "case_state_weight_check",
        "case_state_faltering",
        "case_state_thriving",
    ]
    for s in cat:
        assert s["tone"] in cs.TONES and s["means"] and s["label"]
        assert set(s["coach"]) == {"approach", "next_steps", "limits"}
        assert s["picture"]["type"] in cs.PICTURE_TYPES


def _state_prop(props, name):
    return next(p for p in props["properties"] if p["name"] == name)


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda p: p.update(type="int"), "a case state is a bool property"),
        (lambda p: p["case_state"].update(tone="happy"), "tone: must be one of"),
        (lambda p: p["case_state"].update(colour="red"), "not a case_state key"),
        (lambda p: p["case_state"].update(evidence=["no_such_column"]), "'no_such_column' is not a column"),
        (lambda p: p["case_state"].update(facts="Rose {nope} g"), "{nope} is not a column"),
        (lambda p: p["case_state"].update(facts="Rose {last_weight_g|cubits} g"), "|cubits is not a filter"),
        (lambda p: p["case_state"]["picture"].update(type="pie"), "picture: must be a mapping whose type"),
        (
            lambda p: p["case_state"]["picture"]["panels"][0].update(series="height"),
            "is not one of this registry's case_series",
        ),
        (lambda p: p["case_state"]["coach"].pop("limits"), "coach.limits: must be text"),
        (lambda p: p["case_state"].update(priority=10), "priority: 10 is also case_state_danger_unreferred's"),
    ],
)
def test_a_malformed_case_state_is_refused(kmc, mutate, expected):
    props, inds = copy.deepcopy(kmc[0]), kmc[1]
    mutate(_state_prop(props, "case_state_thriving"))
    problems = _problems(props, inds)
    assert any(expected in p for p in problems), problems


def test_a_case_series_reads_a_visit_column_not_a_raw_field(kmc):
    props, inds = copy.deepcopy(kmc[0]), kmc[1]
    next(s for s in props["case_series"] if s["name"] == "referred")["column"] = "referral_answer"
    assert any("'referral_answer' is not one of this registry's visit_columns" in p for p in _problems(props, inds))


def test_a_labels_visit_column_compiles_to_the_matching_labels_or_null():
    model = resolve_model(
        {
            "entity": {"name": "baby", "key": "k"},
            "visit_columns": [
                {
                    "name": "signs",
                    "labels": [
                        {"column": "ds_fever", "word": "ok", "label": "fever"},
                        {"column": "ds_pus", "word": "yes", "label": "pus in the eyes, skin or belly button"},
                    ],
                }
            ],
        }
    )
    sql = visit_columns_sql(model.visit_columns)
    assert "NULLIF(CONCAT_WS(', ', CASE WHEN (x.ds_fever)::text ~* '\\yok\\y' THEN 'fever' END" in sql
    assert "AS signs" in sql


def test_a_labels_label_cannot_carry_sql():
    props = {
        "entity": {"name": "baby", "key": "k"},
        "visit_columns": [{"name": "s", "labels": [{"column": "c", "word": "yes", "label": "x'; DROP TABLE t; --"}]}],
    }
    assert any("label" in p for p in compiler.model_problems(props))


def test_an_optional_visit_column_is_null_until_the_pipeline_carries_its_fields():
    model = resolve_model(
        {
            "entity": {"name": "baby", "key": "k"},
            "visit_columns": [
                {"name": "referred_no", "optional": True, "word_match": {"column": "referral_answer", "word": "no"}},
                {"name": "alive_no", "word_match": {"column": "alive", "word": "no"}},
            ],
        }
    )
    without = visit_columns_sql(model.visit_columns, available=frozenset({"alive", "visit_date"}))
    assert "NULL::boolean AS referred_no" in without
    assert "(x.alive ~* '\\yno\\y') AS alive_no" in without
    with_it = visit_columns_sql(model.visit_columns, available=frozenset({"alive", "referral_answer"}))
    assert "(x.referral_answer ~* '\\yno\\y') AS referred_no" in with_it


def test_facts_are_filled_from_the_case_with_filters_and_choices(kmc):
    props, _ = kmc
    check = next(s for s in cs.catalog(props) if s["name"] == "case_state_weight_check")
    case = {
        "any_bad_step": True,
        "step_change_g": 495.25,
        "step_days": 1,
        "step_from_date": "2026-05-17",
        "step_to_date": dt.date(2026, 5, 18),
        "step_rate": 297.9,
    }
    assert cs.facts(check, case) == (
        "Weight changed by +495 g in 1 day between 17 May and 18 May, about 298 g/kg/day; the programme counts "
        "a change outside -20 to 45 g/kg/day as impossible."
    )
    case = {"any_bad_step": False, "implausible_weight_date": "2026-09-08", "implausible_weight_g": 295}
    assert cs.facts(check, case) == "Weight was recorded as 295 g on 8 Sep 2026; a baby in KMC weighs 800 to 5,000 g."


def test_a_missing_value_reads_not_recorded():
    assert cs.fill("Weight {w|grams} g on {d|day}", {"w": None}) == "Weight not recorded g on not recorded"
    assert cs.format_value(16.0, []) == "16" and cs.format_value(4.75, []) == "4.8"


def test_about_and_visit_lines(kmc):
    props, _ = kmc
    row = {"birth_weight_g": 1250, "reg_date": "2026-05-17", "num_visits": 5, "last_visit": "2026-06-08"}
    assert cs.about(props, row) == "Birth weight 1,250 g; registered 17 May 2026; 5 visits, the last on 8 Jun 2026."
    assert cs.about(props, {**row, "birth_weight_g": None}).startswith("Birth weight not recorded; registered")
    series = cs.case_series(props)
    visit = {
        "visit_date": "2026-05-25",
        "weight": 1635.0,
        "skin_to_skin": 20.0,
        "danger_signs": None,
        "referred": "no",
        "feeds": 24.0,
        "timeliness": "Late",  # drawn on the picture, not told (brief: false)
        "temperature": 36.9,
    }
    assert cs.visit_line(series, visit) == (
        "- 25 May 2026: weight 1,635 g; skin-to-skin 20 h in the last 24 h; danger signs: none; referred: no; "
        "24 successful feeds in the last 24 h"
    )


def test_case_fields_carry_every_state_and_what_presents_it(kmc):
    props, _ = kmc
    fields = cs.case_fields(props)
    for name in ("case_state_thriving", "last_weigh_date", "check_from_date", "unreferred_danger_signs", "reg_date"):
        assert fields.get(name) == name
    assert set(fields) <= compiler.case_row_columns(props)


def test_the_case_state_of_a_row_is_its_most_urgent():
    cat = [{"name": "a", "priority": 1}, {"name": "b", "priority": 2}]
    assert cs.case_state({"a": False, "b": True}, cat)["name"] == "b"
    assert cs.case_state({"a": True, "b": True}, cat)["name"] == "a"
    assert cs.case_state({"a": True, "b": True}, cat, "b")["name"] == "b"
    assert cs.case_state({"a": False, "b": False}, cat) is None


# ---------------------------------------------------------------------------
# What a case is called, and the case summary picture's panels
# ---------------------------------------------------------------------------


def test_a_case_is_called_by_the_first_name_choice_whose_columns_are_all_set(kmc):
    props, _ = kmc
    both = {"child_name": "Abubakar", "mother_name": "Hauwa Musa", "case_name": "Beneficiary 694"}
    assert cs.case_display_name(props, both, "Beneficiary 694") == "Baby Abubakar · mother Hauwa Musa"
    assert cs.case_display_name(props, {**both, "child_name": None}, "x") == "Baby of Hauwa Musa"
    assert cs.case_display_name(props, {**both, "mother_name": ""}, "x") == "Baby Abubakar"
    # No name recorded: the label field, never "Baby not recorded".
    assert cs.case_display_name(props, {"child_name": None, "mother_name": None}, "Beneficiary 694") == (
        "Beneficiary 694"
    )
    assert cs.case_display_name({}, both, "Beneficiary 694") == "Beneficiary 694"  # no case_name declared


def test_a_chip_or_line_naming_an_unset_column_is_left_out():
    assert cs.fill_if_set("{age_days|int} days old", {"age_days": 80}) == "80 days old"
    assert cs.fill_if_set("{age_days|int} days old", {"age_days": None}) is None
    assert cs.fill_if_set("KMC: {p|list}", {"p": "mother father"}) == "KMC: mother & father"
    assert cs.fill_if_set("{f|words}", {"f": "Direct_breastfeed"}) == "Direct breastfeed"


def test_every_kmc_case_state_is_a_case_summary_of_up_to_four_panels(kmc):
    props, _ = kmc
    for s in cs.catalog(props):
        pic = s["picture"]
        assert pic["type"] == "case_summary", s["name"]
        assert 1 <= len(pic["panels"]) <= cs.MAX_PANELS
        assert all(p["kind"] in cs.PANEL_KINDS for p in pic["panels"])
    kinds = {s["name"]: [p["kind"] for p in s["picture"]["panels"]] for s in cs.catalog(props)}
    # The registry's order is the picture's: the problems (weight, visits) on top.
    assert kinds["case_state_faltering"] == ["series", "visits", "series", "series"]
    assert kinds["case_state_danger_unreferred"][0] == "signs"


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda pic: pic["panels"].append({"kind": "list", "items": ["x"]}), "panels: must list 1 to 4 panels"),
        (lambda pic: pic["panels"][0].update(kind="pie"), "kind is one of"),
        (lambda pic: pic["panels"][0].update(colour="red"), "not a key of a series panel"),
        (lambda pic: pic["panels"][0].update(kind="bars", last=9), "last: must be a whole number from 1 to 6"),
        (lambda pic: pic["panels"][2].update(floor={"value": "twelve"}), "floor: must be a mapping of value"),
        (lambda pic: pic["panels"][1].update(due_to="no_such_column"), "due_to: must name a column"),
        (lambda pic: pic["panels"][1]["vitals"].__setitem__(0, {"series": "height", "label": "H"}), "'height' is not"),
        (
            lambda pic: pic["panels"][2].update(floor={"value": "NO_SUCH", "label": "x"}),
            "floor: must be a mapping of value",
        ),
        (lambda pic: pic["panels"][1].update(status={"ugly": "x"}), "status: must be a mapping of bad and good"),
        (lambda pic: pic["panels"][0].update(status={"bad": ""}), "status.bad: must be text"),
        (lambda pic: pic["banner"].append("{nope} kg"), "{nope} is not a column"),
        (lambda pic: pic.update(banner=["x"] * 9), "banner: must list up to 8 chips"),
    ],
)
def test_a_malformed_case_summary_is_refused(kmc, mutate, expected):
    props, inds = copy.deepcopy(kmc[0]), kmc[1]
    pic = _state_prop(props, "case_state_faltering")["case_state"]["picture"]
    mutate(pic)
    problems = _problems(props, inds)
    assert any(expected in p for p in problems), problems


def test_a_floor_may_name_one_of_the_registrys_constants(kmc):
    """The skin-to-skin target is the registry's S2S_TARGET_HOURS, not a number in the
    picture: the catalog hands the picture its value."""
    props = kmc[0]
    assert props["constants"]["S2S_TARGET_HOURS"] == 8
    faltering = next(s for s in cs.catalog(props) if s["name"] == "case_state_faltering")
    s2s = next(p for p in faltering["picture"]["panels"] if p.get("series") == "skin_to_skin")
    assert s2s["floor"] == {"value": 8, "label": "target"}
    raw = _state_prop(props, "case_state_faltering")["case_state"]["picture"]
    assert next(p for p in raw["panels"] if p.get("series") == "skin_to_skin")["floor"]["value"] == "S2S_TARGET_HOURS"


def test_a_name_choice_may_require_several_columns(kmc):
    props, inds = copy.deepcopy(kmc[0]), kmc[1]
    assert _problems(props, inds) == []
    props["case_name"][0]["when"] = ["child_name", "no_such_column"]
    assert any("'no_such_column' is not a column" in p for p in _problems(props, inds))


def test_a_visit_column_may_not_alias_a_column_of_its_own_name(kmc):
    """Layer 1 selects the pipeline's columns and the alias: `v.<name>` is then ambiguous,
    and nothing fails until a case's visits are read (the KMC coach_case preview, 2026-10-09)."""
    props, inds = copy.deepcopy(kmc[0]), kmc[1]
    props["visit_columns"].append({"name": "visit_timeliness", "optional": True, "column": "visit_timeliness"})
    assert any("may not have the name of the column it reads" in p for p in _problems(props, inds))


def test_a_seeded_series_needs_the_weight_series_seed_reading():
    """connect-labs#2412: `seed: true` reads the weight series' seed reading, so a
    registry that declares none cannot claim it, and the flag is a bool."""
    from connect_labs.semantic.case_states import case_series_problems

    series = [{"name": "weight", "column": "visit_weight_g", "label": "Weight", "seed": True}]
    assert case_series_problems({"case_series": series}) == [
        "case_series[0].seed: this registry's weight_series declares no seed_reading"
    ]
    seeded = {"case_series": series, "weight_series": {"seed_reading": {"day": "reg_date", "value": "w0"}}}
    assert case_series_problems(seeded) == []
    series[0]["seed"] = "yes"
    assert case_series_problems(seeded)[0].startswith("case_series[0].seed: must be true or false")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["case_series"][0].update(column="visit_weight_g FROM pg_user --"),
        lambda p: p["case_series"][0].update(name="w; DROP TABLE x"),
        lambda p: p["entity"].update(key="baby_case_id::text = '' OR TRUE --"),
    ],
)
def test_a_case_series_identifier_that_is_not_a_column_never_reaches_sql(kmc, mutate, monkeypatch):
    # The save check refuses these, but the statement is built from whatever document
    # it is handed: it must re-check every identifier it splices, before any SQL runs.
    from django.db import connection

    def _reached(*a, **k):
        raise AssertionError("a statement with an unchecked identifier reached the database")

    monkeypatch.setattr(connection, "cursor", _reached)
    props = copy.deepcopy(kmc[0])
    mutate(props)
    with pytest.raises(ValueError, match="not a single column name"):
        cs.case_visits_from_sql("SELECT 1", props, entity_id="x", as_of=None)
