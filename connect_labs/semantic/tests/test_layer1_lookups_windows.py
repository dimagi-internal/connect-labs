"""Layer 1 lookups (fields from another pipeline's own rows) and window visit columns.

MBW is the case that needed both. Its audit reads two CommCare HQ form pipelines
beside the Connect visits -- Register Mother (eligibility, visit schedules) and a
supervisor app's Gold Standard checklist (a score per worker) -- and its GPS metrics
compare each visit with the PREVIOUS visit to the same mother. None of that could
reach the semantic layer:

  * `extra_fields` evaluates another pipeline's field paths against the entity
    pipeline's OWN visit rows, so an HQ form's paths read NULL;
  * Layer 1 had no window, so "the previous visit" could not be expressed;
  * and Layer 1 read EVERY raw-cache slot of the opportunity, so the HQ forms cached
    for it arrived as visits.

Everything here executes the generated SQL against Postgres -- the bar is the rows,
not the text.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
import yaml
from canopy_sdk.testing.built_once import built_once

from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT, AnalysisPipelineConfig, DataSourceConfig
from connect_labs.labs.analysis.config import FieldComputation as F
from connect_labs.semantic.compiler import model_problems
from connect_labs.semantic.layer1 import LOOKUPS_KEY, build_visit_sql

OPP, OTHER_OPP = 977001, 977002
REG_PIPELINE, GS_PIPELINE = 5501, 5502
FUTURE = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)


def _visits_config():
    config = AnalysisPipelineConfig(
        grouping_key="username",
        fields=[
            F(name="mother_case_id", path="form.parents.parent.case.@case_id"),
            F(name="latitude", path="form.lat"),
            F(name="longitude", path="form.lon"),
        ],
    )
    config.pipeline_id = 22143  # any id: a visits pipeline reads the shared slot
    return config


def _hq_config(pipeline_id, form_name, fields):
    config = AnalysisPipelineConfig(
        grouping_key="username",
        fields=fields,
        data_source=DataSourceConfig(type="cchq_forms", form_name=form_name, app_id_source="opportunity"),
    )
    config.pipeline_id = pipeline_id
    return config


def _registrations_config():
    return _hq_config(
        REG_PIPELINE,
        "Register Mother",
        [
            F(name="mother_case_id", path="form.mother_case_id"),
            F(name="eligible_full_intervention_bonus", path="form.eligible_full_intervention_bonus"),
        ],
    )


def _gs_config():
    return _hq_config(GS_PIPELINE, "Gold Standard Visit Checklist", [F(name="gs_score", path="form.gs_score")])


PROPS = {
    "entity": {"name": "mother", "plural": "mothers", "key": "mother_case_id", "cohort_date": "first_visit"},
    "visit_columns": [
        {
            "name": "prev_visit_date",
            "previous": {"column": "visit_date", "partition_by": ["mother_case_id"], "order_by": "visit_date"},
        },
        {
            "name": "metres_from_prev",
            "distance_from_previous": {
                "lat": "latitude",
                "lon": "longitude",
                "partition_by": ["mother_case_id"],
                "order_by": "visit_date",
            },
        },
        # A row-level column may read a window column and a lookup column.
        {"name": "far_from_prev", "sql": "metres_from_prev > 1000"},
        {"name": "is_eligible", "sql": "eligible_at_reg = 'yes'"},
    ],
    "pipelines": {
        "entity": "visits",
        "lookups": {
            "registration": {
                "pipeline": "registrations",
                "on": "mother_case_id",
                "key": "mother_case_id",
                "fields": {"eligible_at_reg": "eligible_full_intervention_bonus"},
                "pick": "latest",
            },
            "gs": {
                "pipeline": "gs_forms",
                "on": "username",
                "key": "username",
                "fields": {"gs_score": "gs_score"},
                "pick": "max",
            },
        },
    },
    "aggregates": [{"name": "first_visit", "sql": "MIN(visit_date)"}],
}


def _lookups():
    return {LOOKUPS_KEY: {"registration": _registrations_config(), "gs": _gs_config()}}


def _row(opp, slot, visit_id, username, date, form, count=1):
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

    RawVisitCache.objects.create(
        opportunity_id=opp,
        pipeline_id=slot,
        visit_count=count,
        expires_at=FUTURE,
        visit_id=visit_id,
        username=username,
        status="approved",
        visit_date=dt.date.fromisoformat(date),
        form_json={"form": form},
    )


def _visit(opp, visit_id, username, date, mother, lat=None, lon=None):
    form = {"parents": {"parent": {"case": {"@case_id": mother}}}}
    if lat is not None:
        form.update(lat=str(lat), lon=str(lon))
    _row(opp, USER_VISITS_RAW_SLOT, visit_id, username, date, form)


@built_once
def mbw_cache(db):
    # Mother m1: three visits, the middle one with no GPS reading, the last by a
    # DIFFERENT worker. Mother m2: one visit. Roughly 1.1 km between m1's two fixes.
    _visit(OPP, "v1", "ada", "2026-09-01", "m1", 9.0000, 7.0000)
    _visit(OPP, "v2", "ada", "2026-09-05", "m1")
    _visit(OPP, "v3", "bola", "2026-09-10", "m1", 9.0100, 7.0000)
    _visit(OPP, "v4", "bola", "2026-09-02", "m2", 9.5000, 7.5000)
    # The same mother id on ANOTHER opportunity: must never pair with OPP's visits.
    _visit(OTHER_OPP, "w1", "ada", "2026-09-03", "m1", 10.0, 8.0)

    # Register Mother (HQ), in its own slot. m1 registered twice: the later form wins.
    _row(
        OPP,
        REG_PIPELINE,
        "r1",
        "ada",
        "2026-08-01",
        {"mother_case_id": "m1", "eligible_full_intervention_bonus": "no"},
    )
    _row(
        OPP,
        REG_PIPELINE,
        "r2",
        "ada",
        "2026-08-15",
        {"mother_case_id": "m1", "eligible_full_intervention_bonus": "yes"},
    )
    # m2 has no registration form at all.
    # Gold Standard (HQ, separate app): text scores, where "100" must beat "90".
    _row(OPP, GS_PIPELINE, "g1", "ada", "2026-08-20", {"gs_score": "90"})
    _row(OPP, GS_PIPELINE, "g2", "ada", "2026-08-25", {"gs_score": "100"})
    _row(OPP, GS_PIPELINE, "g3", "bola", "2026-08-25", {"gs_score": "n/a"})
    return True


def _rows(sql, *cols):
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(f"SELECT visit_id, {', '.join(cols)} FROM ({sql}) q ORDER BY opportunity_id, visit_id")
        return {r[0]: r[1:] for r in cur.fetchall()}


def _sql(opps=(OPP,), **kw):
    return build_visit_sql(_visits_config(), list(opps), extra_fields=_lookups(), props_doc=PROPS, **kw)


# ── the slot leak ──────────────────────────────────────────────────────────────


def test_another_sources_rows_never_arrive_as_visits(mbw_cache):
    """Register Mother and Gold Standard forms are cached for the SAME opportunity,
    in their own slots. They are not visits and must not be counted as visits."""
    got = _rows(_sql(), "username")
    assert sorted(got) == ["v1", "v2", "v3", "v4"]


# ── lookups ────────────────────────────────────────────────────────────────────


def test_a_lookup_joins_the_latest_registration_and_leaves_the_unmatched_null(mbw_cache):
    got = _rows(_sql(), "eligible_at_reg", "is_eligible")
    assert got["v1"] == ("yes", True), "the later of m1's two registrations"
    assert got["v3"] == ("yes", True)
    assert got["v4"] == (None, None), "m2 has no registration: the visit stays, with NULLs"


def test_a_lookup_never_multiplies_visits(mbw_cache):
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(f"SELECT COUNT(*), COUNT(DISTINCT visit_id) FROM ({_sql()}) q")
        assert cur.fetchone() == (4, 4)


def test_max_compares_numbers_not_text_and_ignores_non_numbers(mbw_cache):
    got = _rows(_sql(), "gs_score")
    assert got["v1"][0] == 100, "'100' beats '90' as a number"
    assert got["v3"][0] is None, "bola's only score is 'n/a'"


def test_earliest_count_and_min_picks(mbw_cache):
    props = {**PROPS, "pipelines": {**PROPS["pipelines"], "lookups": {}}}
    props["visit_columns"] = []
    for pick, expected in (("earliest", "no"), ("count", 2), ("min", None)):
        props["pipelines"]["lookups"] = {
            "registration": {
                "pipeline": "registrations",
                "on": "mother_case_id",
                "key": "mother_case_id",
                "fields": {"reg_value": "eligible_full_intervention_bonus"},
                "pick": pick,
            }
        }
        sql = build_visit_sql(
            _visits_config(),
            [OPP],
            extra_fields={LOOKUPS_KEY: {"registration": _registrations_config()}},
            props_doc=props,
        )
        assert _rows(sql, "reg_value")["v1"][0] == expected, pick


def test_a_lookup_does_not_cross_opportunities(mbw_cache):
    # OTHER_OPP has a visit to a mother also called m1, and no registration.
    got = _rows(_sql(opps=(OPP, OTHER_OPP)), "eligible_at_reg")
    assert got["w1"] == (None,)


def test_a_lookup_whose_pipeline_the_workflow_lacks_is_refused_by_name(mbw_cache):
    with pytest.raises(ValueError, match="registration.*registrations"):
        build_visit_sql(_visits_config(), [OPP], extra_fields={LOOKUPS_KEY: {"gs": _gs_config()}}, props_doc=PROPS)


def test_a_python_computed_field_cannot_be_looked_up(mbw_cache):
    reg = _registrations_config()
    reg.fields.append(F(name="schedules", path="form.x", extractor=lambda v: v))
    props = {**PROPS, "pipelines": {**PROPS["pipelines"]}}
    props["pipelines"]["lookups"] = {
        "registration": {**PROPS["pipelines"]["lookups"]["registration"], "fields": {"s": "schedules"}}
    }
    props["visit_columns"] = []
    with pytest.raises(ValueError, match="computed in Python"):
        build_visit_sql(_visits_config(), [OPP], extra_fields={LOOKUPS_KEY: {"registration": reg}}, props_doc=props)


# ── windows ────────────────────────────────────────────────────────────────────


def test_previous_reads_the_same_mothers_earlier_visit(mbw_cache):
    got = _rows(_sql(opps=(OPP, OTHER_OPP)), "prev_visit_date")
    assert got["v1"] == (None,)
    assert got["v2"] == (dt.date(2026, 9, 1),)
    assert got["v3"] == (dt.date(2026, 9, 5),)
    assert got["v4"] == (None,), "m2's first visit"
    assert got["w1"] == (None,), "the same case id on another opportunity is another mother"


def test_distance_skips_a_visit_without_gps_and_pairs_with_the_last_fix(mbw_cache):
    got = _rows(_sql(), "metres_from_prev", "far_from_prev")
    assert got["v1"] == (None, None)
    assert got["v2"] == (None, None), "no reading of its own"
    metres, far = got["v3"]
    assert 1100 < metres < 1125, "0.01 deg of latitude from v1, v2 skipped"
    assert far is True


def test_a_workers_evaluation_keeps_other_workers_previous_visits(mbw_cache):
    """v3 is bola's; the visit it pairs with is ada's. Filtering the scan to bola
    would make v3 its mother's first fixed visit and its distance NULL."""
    sql = _sql(visit_filter={"opportunity_id": OPP, "username": "bola"})
    assert _rows(sql, "metres_from_prev")["v3"][0] > 1100
    where = sql[sql.index("WHERE opportunity_id IN") : sql.index("ORDER BY opportunity_id, visit_id")]
    assert "username" not in where, "with windows the compiler applies the worker filter, after Layer 1"


# ── validation ─────────────────────────────────────────────────────────────────


def test_the_mbw_shaped_model_validates():
    assert model_problems(PROPS) == []


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda p: p["pipelines"]["lookups"]["gs"].update(pick="avg"), "pick"),
        (lambda p: p["pipelines"]["lookups"]["gs"].update(on="username; DROP"), "on"),
        (lambda p: p["pipelines"]["lookups"]["gs"].update(fields={}), "fields"),
        (lambda p: p["pipelines"]["lookups"]["gs"].update(fields={"prev_visit_date": "gs_score"}), "already"),
        (lambda p: p["visit_columns"][0]["previous"].pop("partition_by"), "partition_by"),
        (lambda p: p["visit_columns"][1]["distance_from_previous"].update(lat="lat)"), "lat"),
        (lambda p: p["visit_columns"][1]["distance_from_previous"].update(skip_null=True), "skip_null"),
        (lambda p: p["visit_columns"][0]["previous"].update(skip_null="yes"), "skip_null"),
    ],
)
def test_a_malformed_lookup_or_window_is_refused(mutate, message):
    import copy

    props = copy.deepcopy(PROPS)
    mutate(props)
    problems = model_problems(props)
    assert any(message in p for p in problems), problems


# ── end to end: the compiler reads lookup and window columns ───────────────────


@pytest.mark.parametrize("sent", ["yaml", "json"])
def test_a_lookup_whose_on_yaml_read_as_true_says_to_quote_it(sent):
    """Bare `on` is YAML for true, so the key never arrives; as JSON it arrives as "true"."""
    spec = yaml.safe_load("{pipeline: registrations, on: mother_case_id, key: mother_case_id, fields: {reg: reg}}")
    if sent == "json":
        spec = json.loads(json.dumps(spec))
    props = {**PROPS, "pipelines": {**PROPS["pipelines"], "lookups": {"registration": spec}}}
    assert any("registration.on" in p and "in quotes" in p for p in model_problems(props)), model_problems(props)


def test_indicators_over_lookup_and_window_columns_run(mbw_cache):
    """The whole chain: Layer 1 with lookups and windows, compiled and executed."""
    from django.db import connection

    from connect_labs.semantic.runtime import evaluate

    props = {
        **PROPS,
        "aggregates": [
            {"name": "first_visit", "sql": "MIN(visit_date)"},
            {"name": "any_far", "sql": "BOOL_OR(far_from_prev)"},
            {"name": "eligible", "sql": "BOOL_OR(is_eligible)"},
        ],
        "properties": [
            {"name": "was_far", "type": "bool", "sql": "COALESCE(any_far, FALSE)"},
            {"name": "was_eligible", "type": "bool", "sql": "COALESCE(eligible, FALSE)"},
        ],
    }
    indicators = {
        "version": 1,
        "cube": "mbw_mother",
        "defaults": {"min_denominator": 1},
        "series": ["M"],
        "measures": [
            {
                "name": "m01",
                "type": "number",
                "sql": "100.0 * {m01_numerator} / NULLIF({m01_denominator}, 0)",
                "meta": {"indicator": "M01", "unit": "%", "direction": "higher"},
            },
            {"name": "m01_numerator", "type": "count", "filters": [{"sql": "{CUBE}.was_eligible"}]},
            {"name": "m01_denominator", "type": "count"},
            {
                "name": "m02",
                "type": "number",
                "sql": "100.0 * {m02_numerator} / NULLIF({m02_denominator}, 0)",
                "meta": {"indicator": "M02", "unit": "%", "direction": "lower"},
            },
            {"name": "m02_numerator", "type": "count", "filters": [{"sql": "{CUBE}.was_far"}]},
            {"name": "m02_denominator", "type": "count"},
        ],
    }
    rows = evaluate(
        _visits_config(),
        [OPP],
        extra_fields=_lookups(),
        registry_documents=(props, indicators),
        scope="programme",
        as_of="DATE '2026-09-30'",
        connection=connection,
    )
    assert len(rows) == 1
    row = rows[0]
    # Two mothers: m1 eligible and far-moved, m2 neither.
    assert float(row["m01"]) == pytest.approx(50.0)
    assert float(row["m02"]) == pytest.approx(50.0)


def test_an_ordinary_transform_is_looked_up_in_sql(mbw_cache):
    """A float-cast transform is the engine's SQL, not Python: only an extractor or a
    whole-visit transform is refused."""
    gs = _gs_config()
    gs.fields = [F(name="gs_score", path="form.gs_score", transform=lambda x: float(x) if x else None)]
    sql = build_visit_sql(
        _visits_config(),
        [OPP],
        extra_fields={LOOKUPS_KEY: {"registration": _registrations_config(), "gs": gs}},
        props_doc=PROPS,
    )
    assert _rows(sql, "gs_score")["v1"][0] == 100


# ── near_other: any other row close by, before or after ────────────────────────

NEAR = {
    "name": "near_v",
    "near_other": {
        "lat": "latitude",
        "lon": "longitude",
        "within_m": 20,
        "differs": "mother_case_id",
        "partition_by": ["username", "visit_date"],
    },
}
DEG_M = 1 / 111194.93  # degrees of latitude in one metre, on haversine_meters' sphere


def _near_sql(props=None, lookups=None, opps=(OPP,)):
    props = props or {**PROPS, "visit_columns": [NEAR, {"name": "near_twice", "sql": "near_v * 2"}]}
    assert model_problems(props) == []
    return build_visit_sql(_visits_config(), list(opps), extra_fields=lookups or _lookups(), props_doc=props)


def test_near_other_counts_visits_before_and_after_to_another_mother_only(db):
    day = "2026-10-01"
    _visit(OPP, "a1", "ada", day, "m1", 9.0, 7.0)
    _visit(OPP, "a2", "ada", day, "m2", 9.5, 7.5)  # far away, and between the two close ones
    _visit(OPP, "a3", "ada", day, "m3", 9.0 + 19 * DEG_M, 7.0)
    _visit(OPP, "b1", "bola", day, "m4", 8.0, 6.0)  # the same mother twice is not another mother
    _visit(OPP, "b2", "bola", day, "m4", 8.0, 6.0)
    _visit(OPP, "b3", "bola", day, "m5", 8.0 + 21 * DEG_M, 6.0)  # just outside
    _visit(OPP, "c1", "ada", "2026-10-02", "m6", 9.0, 7.0)  # another day
    _visit(OPP, "c2", "ada", "2026-10-02", "m7")  # no reading
    _visit(OPP, "c3", "bola", "2026-10-02", "m8", 9.0, 7.0)  # another worker
    _visit(OTHER_OPP, "w1", "ada", day, "m9", 9.0, 7.0)  # another opportunity
    got = _rows(_near_sql(opps=(OPP, OTHER_OPP)), "near_v", "near_twice")
    assert {k: v[0] for k, v in got.items()} == {
        "a1": 1, "a2": 0, "a3": 1, "b1": 0, "b2": 0, "b3": 0, "c1": 0, "c2": None, "c3": 0, "w1": 0,
    }  # fmt: skip
    assert got["a1"][1] == 2, "a row-level column may read it"


def test_near_other_measures_longitude_too(db):
    _visit(OPP, "a1", "ada", "2026-10-01", "m1", 9.0, 7.0)
    _visit(OPP, "a2", "ada", "2026-10-01", "m2", 9.0, 7.001)  # the same latitude, about 110 m east
    assert {v[0] for v in _rows(_near_sql(), "near_v").values()} == {0}


def test_near_other_matches_comparing_every_pair(db):
    import random

    from django.db import connection

    rng = random.Random(7)
    for i in range(150):
        _visit(
            OPP, f"v{i:03}", rng.choice(["ada", "bola"]), f"2026-10-0{rng.randint(1, 3)}", f"m{rng.randint(1, 60)}",
            9 + rng.random() * 0.001, 7 + rng.random() * 0.001,
        )  # fmt: skip
    sql = _near_sql()
    with connection.cursor() as cur:
        cur.execute(f"""WITH q AS ({sql}) SELECT a.visit_id, a.near_v, (SELECT COUNT(*) FROM q o
            WHERE o.username = a.username AND o.visit_date = a.visit_date AND o.mother_case_id <> a.mother_case_id
            AND haversine_meters(o.latitude::float, o.longitude::float, a.latitude::float, a.longitude::float) <= 20)
            FROM q a""")
        rows = cur.fetchall()
    assert len(rows) == 150
    assert [v for v, near, n in rows if near != (1 if n else 0)] == []
    assert {near for _, near, _ in rows} == {0, 1}


def test_near_other_reads_text_that_is_no_number_as_no_reading(db):
    _visit(OPP, "a1", "ada", "2026-10-01", "m1", 9.0, 7.0)
    _visit(OPP, "a2", "ada", "2026-10-01", "m2", 9.0, 7.0)
    _visit(OPP, "a3", "ada", "2026-10-01", "m3", "n/a", 7.0)
    raw = {**PROPS, "visit_columns": [{**NEAR, "near_other": {**NEAR["near_other"], "lat": "raw_lat"}}]}
    sql = _near_sql(raw).replace("b.raw_lat", "(CASE b.visit_id WHEN 'a3' THEN 'n/a' ELSE '9.0' END)")
    sql = sql.replace("n.raw_lat", "(CASE n.visit_id WHEN 'a3' THEN 'n/a' ELSE '9.0' END)")
    assert _rows(sql, "near_v") == {"a1": (1,), "a2": (1,), "a3": (None,)}


def test_near_other_keeps_a_tiny_distance_in_its_frame(db):
    col = {**NEAR, "near_other": {**NEAR["near_other"], "within_m": 1e-8}}
    sql = _near_sql({**PROPS, "visit_columns": [col]})
    assert "BETWEEN 0.000000000000 PRECEDING" not in sql
    _visit(OPP, "a1", "ada", "2026-10-01", "m1", 9.0, 7.0)
    _visit(OPP, "a2", "ada", "2026-10-01", "m2", 9.0, 7.0)
    assert set(_rows(sql, "near_v").values()) == {(1,)}


def test_an_optional_near_other_is_null_until_the_pipeline_has_its_input(db):
    col = {**NEAR, "optional": True, "near_other": {**NEAR["near_other"], "lat": "not_yet"}}
    _visit(OPP, "a1", "ada", "2026-10-01", "m1", 9.0, 7.0)
    sql = _near_sql({**PROPS, "visit_columns": [col, {"name": "near_twice", "sql": "near_v * 2"}]})
    assert _rows(sql, "near_v", "near_twice") == {"a1": (None, None)}


@pytest.mark.parametrize("name", ["near_day", "near_out", "lookup_key", "opportunity_id", "near__lat"])
def test_a_near_other_name_the_engine_uses_itself_is_refused(name):
    props = _home_props()
    props["pipelines"]["lookups"]["reg"]["near_other"]["name"] = name
    assert any("uses itself" in p for p in model_problems(props))


def _home_config():
    return _hq_config(
        REG_PIPELINE,
        "Register Mother",
        [F(name=n, path=f"form.{n}") for n in ("mother_case_id", "reg_lat", "reg_lon", "place")],
    )


def _home_props():
    import copy

    props = copy.deepcopy(PROPS)
    props["visit_columns"] = [{"name": "clustered", "sql": "near_home_since <= CAST('2026-09-05' AS DATE)"}]
    props["pipelines"]["lookups"] = {
        "reg": {
            "pipeline": "registrations",
            "on": "mother_case_id",
            "key": "mother_case_id",
            "fields": {"home_lat": "reg_lat", "home_lon": "reg_lon", "reg_place": "place"},
            "near_other": {
                "name": "near_home_since",
                "lat": "home_lat",
                "lon": "home_lon",
                "within_m": 20,
                "where": {"reg_place": "home"},
            },
        }
    }
    return props


def test_a_lookup_dates_the_first_other_home_nearby(db):
    def register(mother, date, lat, place="home", visit=None):
        _row(OPP, REG_PIPELINE, f"r-{mother}-{date}", "ada", date,
             {"mother_case_id": mother, "reg_lat": str(lat), "reg_lon": "7.0", "place": place})  # fmt: skip

    register("m1", "2026-09-01", 9.0)
    register("m2", "2026-09-10", 9.0 + 10 * DEG_M)
    register("m3", "2026-09-03", 9.0 - 15 * DEG_M)
    register("m4", "2026-09-02", 9.0, place="health_facility")  # not a home: neither side counts
    register("m5", "2026-09-01", 9.2)
    register("m5", "2026-09-02", 9.2)  # registered twice is still one mother
    for i in range(1, 7):
        _visit(OPP, f"v{i}", "ada", "2026-09-20", f"m{i}", 9.0, 7.0)
    got = _rows(_near_sql(_home_props(), {LOOKUPS_KEY: {"reg": _home_config()}}), "near_home_since", "clustered")
    d = dt.date
    assert got["v1"] == (d(2026, 9, 3), True), "m3 came first, m2 a week later"
    assert got["v2"] == (d(2026, 9, 1), True), "25 m from m3, 10 m from m1"
    assert got["v3"] == (d(2026, 9, 1), True)
    assert got["v4"] == got["v5"] == got["v6"] == (None, None)


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda w: w.update(within_m=0), "within_m"),
        (lambda w: w.update(within_m="20; DROP"), "within_m"),
        (lambda w: w.update(within_m=5000), "within_m"),
        (lambda w: w.pop("differs"), "differs"),
        (lambda w: w.update(order_by="visit_date"), "order_by"),
        (lambda w: w.update(partition_by=[]), "partition_by"),
    ],
)
def test_a_malformed_near_other_is_refused(mutate, message):
    import copy

    col = copy.deepcopy(NEAR)
    mutate(col["near_other"])
    problems = model_problems({**PROPS, "visit_columns": [col]})
    assert any(message in p for p in problems), problems


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda r: r["near_other"].update(lat="reg_lat"), "lat"),
        (lambda r: r["near_other"].update(name="home_lat"), "already"),
        (lambda r: r["near_other"].update(where={"reg_place": "a b'"}), "where"),
        (lambda r: r.update(pick="max"), "pick"),
        (lambda r: r["near_other"].update(within_m=True), "within_m"),
    ],
)
def test_a_malformed_lookup_near_other_is_refused(mutate, message):
    props = _home_props()
    mutate(props["pipelines"]["lookups"]["reg"])
    problems = model_problems(props)
    assert any(message in p for p in problems), problems
