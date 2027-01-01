"""Indicators read from a workflow's stored pipeline rows give the number the visits give.

Real rows both ways: the KMC program report's own two pipeline schemas are run over raw visits by
the pipeline backend, exactly as a run stores them, and every query is made as the reader role.
The visits' answer is always the reference.
"""

from __future__ import annotations

import datetime as dt
import random
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.cache import cache
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql.models import ComputedEntityCache, ComputedVisitCache, RawVisitCache
from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
from connect_labs.labs.integrations.connect.api_client import LabsAPIError
from connect_labs.labsdata import engine, origin, pipeline_fields, semantic_relations, service, stored_indicators
from connect_labs.labsdata.pipelines import PipelineRelation
from connect_labs.labsdata.scope import Opportunity
from connect_labs.semantic.runtime import load_deployment_facts, load_registry
from connect_labs.semantic.tests.test_end_to_end import _config
from connect_labs.workflow.templates.kmc_programme_metrics import CASE_PROPERTIES_SCHEMA, WEIGHT_SERIES_SCHEMA

pytestmark = pytest.mark.django_db

OPPS = [Opportunity(id=999301, name="First", llo="A"), Opportunity(id=999302, name="Second", llo="B")]
CHILDREN, WEIGHTS = 999311, 999312


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


def _visits(opp: int, seed: int, babies: int = 40) -> list[RawVisitCache]:
    """Babies with the mess real ones have: deaths, referrals, missed answers, two workers,
    weights that do not make sense, a second visit on one day."""
    rng = random.Random(seed)
    today = timezone.now().date()
    rows = []
    for b in range(babies):
        first = today - dt.timedelta(days=rng.randint(5, 150))
        weight = rng.uniform(1.1, 2.6)
        birth = "" if rng.random() < 0.1 else f"{weight:.3f}"
        for i in range(rng.randint(1, 7)):
            day = min(today, first + dt.timedelta(days=0 if i == 1 and b % 9 == 0 else i * rng.randint(3, 9)))
            weight += rng.uniform(-0.05, 0.25)
            form = {
                "@name": "Child Registration Form" if i == 0 else "KMC Visit",
                "kmc_beneficiary_case_id": f"baby-{b}",
                "anthropometric": {"child_weight_visit": f"{rng.choice([round(weight, 1), weight, 9.9]):.3f}"},
                "child_alive": rng.choice(["yes"] * 9 + ["no", ""]),
                "danger_signs_checklist": {
                    "jaundice_grp": {"jaundice": rng.choice(["yes", "no", "no"])},
                    "child_referred": rng.choice(["yes", "no", ""]),
                },
                "kmc_24-hour_recall": {
                    "kmc_hours": str(rng.randint(0, 20)),
                    "total_kmc_hours": str(rng.randint(0, 24)),
                },
            }
            if i == 0:
                form["reg_date"] = first.isoformat()
                form["child_details"] = {
                    "birth_weight_group": {"child_weight_birth": birth},
                    "birth_weight_reg": {"child_weight_reg": f"{weight * rng.choice([1, 0.95]):.3f}"},
                    "child_age_at_reg_discharge_date": str(rng.randint(0, 6)),
                }
                form["mothers_details"] = {"gestational_age_at_birth_lmp": str(rng.randint(26, 41))}
            rows.append(
                RawVisitCache(
                    opportunity_id=opp,
                    pipeline_id=USER_VISITS_RAW_SLOT,
                    visit_count=1,
                    expires_at=timezone.now() + dt.timedelta(hours=6),
                    visit_id=f"{opp}-{b}-{i}",
                    username=rng.choice(["asha", "asha", "ravi"]),
                    entity_id=f"baby-{b}",
                    entity_name=f"Baby {b}",
                    visit_date=day,
                    status="approved",
                    form_json={"form": form},
                )
            )
    for r in rows:
        r.visit_count = len(rows)
    return rows


def _run_pipelines(children, weights):
    """Both pipelines run and stored for every opportunity, by the backend a workflow run uses."""
    from connect_labs.labs.analysis.backends.sql.backend import SQLBackend
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager

    backend = SQLBackend()
    for o in OPPS:
        n = RawVisitCache.objects.filter(opportunity_id=o.id).count()
        backend._process_entity_level(children, o.id, n, SQLCacheManager(o.id, children, pipeline_id=CHILDREN))
        backend._process_visit_level(weights, o.id, n, SQLCacheManager(o.id, weights, pipeline_id=WEIGHTS))


def _selection(children_schema=CASE_PROPERTIES_SCHEMA, weights_schema=WEIGHT_SERIES_SCHEMA):
    from connect_labs.labs.analysis.utils import get_config_hash

    children, weights = _config(children_schema, CHILDREN), _config(weights_schema, WEIGHTS)
    props, inds = load_registry("kmc")
    sem = semantic_relations.SemanticRelations(
        registry={"source": "disk", "name": "kmc"},
        props_doc=props,
        indicators_doc=inds,
        llo_map={o.id: o.llo for o in OPPS},
        settings=load_deployment_facts("kmc")["settings"],
        pipeline_config=children,
        extra_fields={"weight_g": weights},
        entity="sem_baby",
        entity_label="baby",
        row_id="baby_id",
        built_from=[{"alias": "children", "pipeline_id": CHILDREN, "name": "Children"}],
    )
    relations = [
        PipelineRelation(
            name=f"p_{alias}",
            alias=alias,
            pipeline_id=pid,
            pipeline_name=alias.title(),
            stage=stage,
            config_hash=get_config_hash(config),
            field_names=tuple(f.name for f in config.fields),
            home=("program_id", 5),
        )
        for alias, pid, stage, config in (
            ("children", CHILDREN, "entity", children),
            ("visits", WEIGHTS, "visit_level", weights),
        )
    ]
    selection = SimpleNamespace(opportunities=OPPS, relations=relations, semantic=sem, workflow=None)
    return selection, children, weights


@pytest.fixture
def selection(db):
    for i, o in enumerate(OPPS):
        RawVisitCache.objects.bulk_create(_visits(o.id, seed=i))
    chosen, children, weights = _selection()
    _run_pipelines(children, weights)
    return chosen


def _rows(selection, sql, stored=None, as_of=None):
    result = engine.run_query(
        OPPS,
        sql,
        max_rows=5000,
        relations=selection.relations,
        semantic=selection.semantic,
        stored=stored,
        as_of=as_of,
    )
    return [dict(zip(result.columns, r)) for r in result.rows]


def _same(selection, sql):
    decision = stored_indicators.decide(selection, sql)
    assert decision.plan is not None, (sql, decision.reason, decision.missing)
    live, stored = _rows(selection, sql), _rows(selection, sql, stored=decision.plan)
    assert live and stored == live, sql
    return live


def test_every_covered_indicator_is_the_visits_number(selection):
    """At every grain, value, numerator, denominator and suppression alike."""
    report = stored_indicators.run_check(selection)
    assert report["kept"] and "unmatched" not in report, report
    overview = stored_indicators.overview(selection)
    assert overview["state"] == "ready"
    covered = set(overview["stored"])
    titles = {m["id"]: m["indicator"] for m in selection.semantic.catalog()}
    # What a program asks for most, by measure: these must come from the stored rows.
    for measure in ("started_cases", "lost_by_day_28", "mortality", "danger_sign_incidence", "mean_kmc_hours"):
        assert titles[measure] in covered, (measure, report)
    # The weight series too, from the visit-level pipeline.
    assert titles["pct_impossible_weight_changes"] in covered and titles["pct_thin"] in covered
    checked = 0
    for indicator in sorted(covered):
        checked += len(
            _same(selection, f"SELECT * FROM sem_indicators WHERE indicator = '{indicator}' ORDER BY 1,2,3,4,5")
        )
    assert checked > len(covered) * 5
    listed = ", ".join(f"'{i}'" for i in sorted(covered))
    _same(selection, f"SELECT * FROM sem_indicators WHERE indicator IN ({listed}) ORDER BY 1,2,3,4,5,7")
    assert len(covered) + len(overview["live"]) == len(selection.semantic.catalog())


def test_the_entity_rows_are_the_same(selection):
    stored_indicators.run_check(selection)
    _same(
        selection,
        "SELECT baby_id, opportunity_id, username, llo, died, started, birth_weight_g FROM sem_baby ORDER BY 1",
    )
    _same(
        selection,
        "SELECT b.llo, COUNT(*) AS n, COUNT(v.visit_id) AS visits FROM sem_baby b "
        "JOIN p_visits v ON b.baby_id = v.opportunity_id || '|' || v.baby_case_id "
        "WHERE b.eligible_28d GROUP BY 1 ORDER BY 1",
    )


def test_the_suggested_fields_do_what_they_promise(selection):
    """Copying the named fields across makes exactly the named indicators read stored rows, with
    the same numbers. A suggestion that did not would cost its pipeline's owner for nothing."""
    stored_indicators.run_check(selection)
    before = stored_indicators.overview(selection)
    more = before["suggestion"]
    assert more["pipeline"]["id"] == WEIGHTS and more["add_fields"] and more["indicators"]
    copied = [f for f in CASE_PROPERTIES_SCHEMA["fields"] if f["name"] in more["add_fields"]]
    fuller = {**WEIGHT_SERIES_SCHEMA, "fields": WEIGHT_SERIES_SCHEMA["fields"] + copied}
    changed, children, weights = _selection(weights_schema=fuller)
    _run_pipelines(children, weights)
    stored_indicators.run_check(changed)
    after = stored_indicators.overview(changed)
    assert set(after["stored"]) == set(before["stored"]) | set(more["indicators"])
    for indicator in more["indicators"]:
        _same(changed, f"SELECT * FROM sem_indicators WHERE indicator = '{indicator}' ORDER BY 1,2,3,4,5")


def test_a_stored_value_that_differs_is_never_used(selection):
    """One baby's stored hours changed: that indicator goes back to the visits, the rest stay."""
    row = ComputedEntityCache.objects.filter(pipeline_id=CHILDREN).first()
    row.aggregated_fields = {**row.aggregated_fields, "kmc_hours_mean": 99}
    row.save()
    report = stored_indicators.run_check(selection)
    assert "kmc_hours_mean" in report["differs"]
    by_measure = {m["id"]: m["indicator"] for m in selection.semantic.catalog()}
    hours = f"SELECT value FROM sem_indicators WHERE indicator = '{by_measure['mean_kmc_hours']}'"
    decision = stored_indicators.decide(selection, hours)
    assert decision.reason == "differs" and decision.apart[0]["name"] == "kmc_hours_mean"
    assert decision.apart[0]["entities"] == 1
    why = origin.of(selection, {"sem_indicators"}, [], decision)["indicators"]["why"]
    assert f"kmc_hours_mean for 1 of {report['entities']}" in why
    assert "kmc_hours_mean" in [d["name"] for d in stored_indicators.overview(selection)["differs"]]
    assert stored_indicators.decide(selection, "SELECT started FROM sem_baby").plan is not None


def test_a_baby_missing_from_the_stored_rows_stops_all_of_them(selection):
    ComputedEntityCache.objects.filter(pipeline_id=CHILDREN).first().delete()
    assert stored_indicators.run_check(selection)["unmatched"] == 1
    assert stored_indicators.decide(selection, "SELECT started FROM sem_baby").reason == "not_stored"


SQL = "SELECT started FROM sem_baby"


def test_unchecked_data_reads_the_visits_and_asks_for_the_check(selection):
    asked = []
    decision = stored_indicators.decide(selection, SQL, on_unchecked=lambda src, st: asked.append(st.key))
    assert decision.reason == "checking" and len(asked) == 1


def test_a_check_counts_only_for_the_copy_it_compared(selection):
    stored_indicators.run_check(selection)
    assert stored_indicators.decide(selection, SQL).plan is not None
    # The visits were read from Connect again: same count, a newer copy.
    RawVisitCache.objects.filter(opportunity_id=OPPS[0].id).update(created_at=timezone.now() + dt.timedelta(minutes=1))
    assert stored_indicators.decide(selection, SQL).reason == "checking"


def _edited(what: str, sem):
    """``sem`` before and after one edit to a definition it reads."""

    def field(**change):
        config = sem.pipeline_config
        fields = [replace(f, **change) if f.name == "birth_weight_g" else f for f in config.fields]
        return replace(sem, pipeline_config=replace(config, fields=fields))

    if what == "transform":  # one shape, so one bytecode
        return field(transform=lambda x: int(float(x)) if x else None), field(
            transform=lambda x: round(float(x)) if x else None
        )
    if what == "a field's own condition":
        return sem, field(filter_path="form.x", filter_value="yes")
    if what == "registry":
        aggregates = [*sem.props_doc["aggregates"], {"name": "any_visit", "sql": "COUNT(*)"}]
        return sem, replace(sem, props_doc={**sem.props_doc, "aggregates": aggregates})
    if what == "another pipeline's filter":
        weights = replace(sem.extra_fields["weight_g"], filters={"status": ["approved"]})
        return sem, replace(sem, extra_fields={"weight_g": weights})
    return sem, replace(sem, extra_fields={**sem.extra_fields, "@lookups": {"homes": sem.pipeline_config}})


@pytest.mark.parametrize(
    "what", ["transform", "a field's own condition", "registry", "another pipeline's filter", "lookup"]
)
def test_a_check_does_not_count_once_a_definition_is_edited(selection, what):
    """The pipelines' rows are untouched, so only the definition can say the comparison is old."""
    selection.semantic, edited = _edited(what, selection.semantic)
    stored_indicators.run_check(selection)
    assert stored_indicators.decide(selection, SQL).plan is not None
    selection.semantic = edited
    assert stored_indicators.decide(selection, SQL).reason == "checking"


def _visit_quality(selection, filters):
    """A registry whose entity pipeline stores one row per visit."""
    from connect_labs.semantic.model import resolve_model

    props, inds = load_registry("visit_quality")
    model = resolve_model(props, inds)
    weights = replace(selection.semantic.extra_fields["weight_g"], filters=filters)
    sem = replace(
        selection.semantic,
        props_doc=props,
        indicators_doc=inds,
        llo_map={},
        settings={},
        pipeline_config=weights,
        extra_fields={},
        entity=f"sem_{model.entity_name}",
        entity_label=model.entity_name,
        row_id=model.row_id,
        _catalog=None,
    )
    relations = [r for r in selection.relations if r.stage == "visit_level"]
    return SimpleNamespace(**{**vars(selection), "semantic": sem, "relations": relations}), model


def test_a_filter_added_after_the_check_is_never_missed(selection):
    """Rows stored per visit are kept unfiltered, and the pipeline's filter applied when they are
    read: a check made before the filter must not vouch for them after it."""
    chosen, model = _visit_quality(selection, {})
    RawVisitCache.objects.filter(username="ravi").update(status="rejected")
    stored_indicators.run_check(chosen)
    sql = f"SELECT COUNT(*) AS n FROM {chosen.semantic.entity}"
    assert stored_indicators.decide(chosen, sql).plan is not None
    filtered, _ = _visit_quality(selection, {"status": ["approved"]})
    assert stored_indicators.decide(filtered, sql).reason == "unavailable"

    def key(c):
        return stored_indicators.state(
            stored_indicators.Sources(c.semantic, model, None, c.relations[0]), c.opportunities
        ).key

    assert key(filtered) != key(chosen)


def test_rows_replaced_while_it_runs_are_not_recorded(selection):
    real = stored_indicators.check

    def moved(src, opps):
        out = real(src, opps)
        ComputedVisitCache.objects.update(created_at=timezone.now() + dt.timedelta(minutes=1))
        return out

    with mock.patch.object(stored_indicators, "check", side_effect=moved):
        stored_indicators.run_check(selection)
    assert stored_indicators.decide(selection, SQL).reason == "checking"


def test_expired_rows_and_earlier_dates_read_the_visits(selection):
    stored_indicators.run_check(selection)
    assert stored_indicators.decide(selection, SQL, as_of="2020-01-01").reason == "as_of"
    ComputedEntityCache.objects.filter(opportunity_id=OPPS[1].id).update(expires_at=timezone.now())
    assert stored_indicators.decide(selection, SQL).reason == "not_built"


def test_a_check_that_fails_leaves_the_visits_answering(selection):
    with mock.patch.object(stored_indicators, "check", side_effect=engine.QueryError("timeout", "slow")):
        assert stored_indicators.run_check(selection)["failed"] == "QueryError"
    assert stored_indicators.decide(selection, SQL).reason == "failed"


def test_a_statement_that_does_not_run_over_stored_rows_runs_over_the_visits(selection):
    stored_indicators.run_check(selection)
    decision = stored_indicators.decide(selection, SQL)

    def run(**kw):
        raise engine.QueryError("invalid_sql", "column does not exist")

    result, after = service._from_stored_rows(run, decision)
    assert result is None and after.plan is None and after.reason == "did_not_run"
    assert "went wrong" in origin.of(selection, {"sem_baby"}, [], after)["indicators"]["why"]

    for code in ("timeout", "busy"):  # the visits would take longer still, or find no connection either
        tried = mock.Mock(side_effect=engine.QueryError(code, "not now"))
        with pytest.raises(engine.QueryError, match="not now"):
            service._run_indicators(tried, decision, selection.semantic, SQL)
        assert tried.call_count == 1


def test_rows_just_built_are_never_joined_row_by_row(selection):
    """Postgres has no statistics for rows built a moment ago and expects one of each. Over 60,000
    visits its row-by-row plan ran past three minutes; hashed, the same check takes seconds."""
    asked = []
    real = engine.plan_for_fresh_rows
    with mock.patch.object(engine, "plan_for_fresh_rows", side_effect=lambda c: (asked.append(1), real(c))):
        stored_indicators.run_check(selection)
        assert len(asked) == 1
        _rows(selection, SQL)
        assert len(asked) == 1
        plan = stored_indicators.decide(selection, SQL).plan
        _rows(selection, SQL, stored=plan)
        assert len(asked) == 2
        explained = engine.explain_query(
            OPPS,
            "SELECT * FROM sem_indicators WHERE measure = 'pct_thin'",
            relations=selection.relations,
            semantic=selection.semantic,
            stored=stored_indicators.decide(selection, "SELECT * FROM sem_indicators WHERE measure = 'pct_thin'").plan,
        )
    text = str(explained)
    assert "Hash Cond" in text and "entity_id" in text.split("Hash Cond", 1)[1]


def test_the_visits_answer_the_same_from_only_the_fields_a_query_needs(selection):
    """Every indicator, at every grain, and every entity column: leaving out the fields a query does
    not read changes no value. Nothing checks these at run time, so this does."""
    everything = len(selection.semantic.pipeline_config.fields)
    asked = [
        f"SELECT * FROM sem_indicators WHERE measure = '{m['id']}' ORDER BY 1,2,3,4,5"
        for m in selection.semantic.catalog()
    ]
    asked += [
        f"SELECT baby_id, {p['name']} FROM sem_baby ORDER BY 1" for p in selection.semantic.props_doc["properties"]
    ]
    asked += ["SELECT COUNT(*) AS n FROM sem_baby"]
    smallest = everything
    for sql in asked:
        only = stored_indicators.from_visits(selection.semantic, sql)
        assert only is not None, sql
        assert _rows(selection, sql, stored=only) == _rows(selection, sql), sql
        smallest = min(smallest, len(only.sem.pipeline_config.fields))
    assert smallest <= 2 < everything / 10


def test_a_registry_over_connects_own_columns_answers_the_same_too(selection):
    """Another programme's registry: no pipeline fields, no series, its own visit columns."""
    from connect_labs.semantic.model import resolve_model

    props, inds = load_registry("visit_quality")
    model = resolve_model(props, inds)
    sem = replace(
        selection.semantic,
        props_doc=props,
        indicators_doc=inds,
        llo_map={},
        settings={},
        pipeline_config=_config({**CASE_PROPERTIES_SCHEMA, "fields": []}, CHILDREN),
        extra_fields={},
        entity=f"sem_{model.entity_name}",
        entity_label=model.entity_name,
        row_id=model.row_id,
        _catalog=None,
    )
    chosen = SimpleNamespace(**{**vars(selection), "semantic": sem, "relations": []})
    asked = [f"SELECT * FROM sem_indicators WHERE measure = '{m['id']}' ORDER BY 1,2,3,4,5" for m in sem.catalog()]
    asked += [f"SELECT {model.row_id}, {p['name']} FROM {sem.entity} ORDER BY 1" for p in props["properties"]]
    cut = 0
    for sql in asked:
        only = stored_indicators.from_visits(sem, sql)
        assert only is None or _rows(chosen, sql, stored=only) == _rows(chosen, sql), sql
        cut += only is not None
    assert cut


def test_a_query_is_answered_the_quickest_way_that_works(selection):
    stored_indicators.run_check(selection)
    tried = []

    def run(stored=None):
        tried.append(type(stored).__name__)
        if len(tried) < fails_until:
            raise engine.QueryError("invalid_sql", "no")
        return "rows"

    for fails_until, ways in ((1, ["Plan"]), (2, ["Plan", "FromVisits"]), (3, ["Plan", "FromVisits", "NoneType"])):
        tried.clear()
        result, _ = service._run_indicators(run, stored_indicators.decide(selection, SQL), selection.semantic, SQL)
        assert result == "rows" and tried == ways


def test_stored_rows_that_fail_where_the_visits_answer_are_labs_fault_and_logged_so(selection, caplog):
    stored_indicators.run_check(selection)

    def run(stored=None):
        if isinstance(stored, stored_indicators.Plan) or wrong_sql:
            raise engine.QueryError("invalid_sql", "no")
        return "rows"

    def warned():
        caplog.clear()
        return service._run_indicators(run, stored_indicators.decide(selection, SQL), selection.semantic, SQL)

    wrong_sql = False
    assert warned()[1].reason == "did_not_run"
    assert [r.name for r in caplog.records if r.levelname == "WARNING"] == [service.__name__]
    wrong_sql = True  # the person's own mistake: their error, and nothing for labs to fix
    with pytest.raises(engine.QueryError):
        warned()
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_two_visits_on_one_day_are_put_in_visit_id_order(selection):
    """The latest visit's answer, when the latest day has several: the highest visit id's, as a
    pipeline's ``last`` is, whatever else the query reads."""
    RawVisitCache.objects.update(visit_date=timezone.now().date())
    latest: dict = {}
    for v in RawVisitCache.objects.order_by("visit_id"):
        hours = v.form_json["form"]["kmc_24-hour_recall"]
        latest[f"{v.opportunity_id}|{v.entity_id}"] = float(hours["total_kmc_hours"])
    sql = "SELECT baby_id, s2s_last_h FROM sem_baby"
    only = stored_indicators.from_visits(selection.semantic, sql)
    for stored in (only, None):
        assert {r["baby_id"]: float(r["s2s_last_h"]) for r in _rows(selection, sql, stored=stored)} == latest


def test_a_pipelines_own_row_filter_is_kept(selection):
    """The extraction ignores a filter on a field it lacks, so a filtered field is never cut."""
    config = selection.semantic.pipeline_config
    everyone = _rows(selection, SQL + " ORDER BY 1")
    field = "gestational_age_wks"
    filters = {field: [str(n) for n in range(26, 34)]}
    narrowed = replace(selection.semantic, pipeline_config=replace(config, filters=filters))
    chosen = SimpleNamespace(**{**vars(selection), "semantic": narrowed})
    only = stored_indicators.from_visits(narrowed, SQL)
    assert field in [f.name for f in only.sem.pipeline_config.fields]
    kept = _rows(chosen, SQL + " ORDER BY 1", stored=only)
    assert kept == _rows(chosen, SQL + " ORDER BY 1") and 0 < len(kept) < len(everyone)


def test_a_visit_column_named_as_the_field_it_hides_keeps_the_field(selection):
    """A registry's visit column reads the pipeline's fields, never its other visit columns. Cut, an
    optional one read NULL for a field that was there under another column's name."""
    props = selection.semantic.props_doc
    columns = [
        {"name": "kmc_hours_total", "sql": "kmc_hours_mean"},
        {"name": "hours2", "optional": True, "sql": "kmc_hours_total * 2"},
    ]
    props = {
        **props,
        "visit_columns": [*(props.get("visit_columns") or []), *columns],
        "aggregates": [*props["aggregates"], {"name": "h2", "sql": "MAX(hours2)"}],
    }
    sem = replace(selection.semantic, props_doc=props)
    chosen = SimpleNamespace(**{**vars(selection), "semantic": sem})
    sql = "SELECT COUNT(h2) AS n, SUM(h2) AS h FROM sem_baby"
    whole = _rows(chosen, sql)
    assert whole[0]["n"] and _rows(chosen, sql, stored=stored_indicators.from_visits(sem, sql)) == whole


def test_nothing_drawn_from_a_lookup_is_taken_from_stored_rows(selection):
    """Its rows are another source's, and which copy of them was compared is not in the record."""
    sem = selection.semantic
    lookup = {
        "pipeline": "children",
        "on": "baby_case_id",
        "key": "baby_case_id",
        "fields": {"home_visits": "home_visits"},
    }
    props = {**sem.props_doc, "pipelines": {**sem.props_doc["pipelines"], "lookups": {"homes": lookup}}}
    props["aggregates"] = [*props["aggregates"], {"name": "homes", "sql": "MAX(home_visits)"}]
    relations = [replace(r, field_names=(*r.field_names, "home_visits")) for r in selection.relations]
    src = stored_indicators.sources(replace(sem, props_doc=props), relations)
    assert "home_visits" in {n for lk in src.model.lookups for n in lk.fields}
    assert src.fields_of({"home_visits"}) is None
    assert "homes" not in stored_indicators.candidates(src, {"home_visits": "numeric"}, {"homes": "numeric"})


def test_a_query_that_needs_everything_leaves_nothing_out(selection):
    sql = "SELECT * FROM sem_indicators i JOIN sem_baby b ON TRUE"
    assert stored_indicators.from_visits(selection.semantic, sql) is None


def test_a_result_says_where_it_came_from(selection):
    stored_indicators.run_check(selection)
    reads = [
        {"opportunity_id": o.id, "read_at": f"2026-01-0{i + 1}T00:00:00", "state": "loaded"}
        for i, o in enumerate(OPPS)
    ]
    decision = stored_indicators.decide(selection, SQL)
    told = origin.of(selection, ["sem_baby"], reads, decision)
    assert told["indicators"]["from"] == "pipelines"
    assert "visits" not in {r["kind"] for r in told["read"]}
    assert [r["name"] for r in told["read"]] and all(r["as_of"] for r in told["read"])

    decision = stored_indicators.decide(selection, "SELECT * FROM sem_indicators")
    told = origin.of(selection, ["sem_indicators", "p_visits"], reads, decision)
    assert told["indicators"]["from"] == "visits" and told["indicators"]["reason"] == "differs"
    assert told["read"][0] == {
        "kind": "visits",
        "name": "Connect visits",
        "for": ["sem_indicators"],
        "as_of": "2026-01-01T00:00:00",
    }
    assert told["read"][1]["name"] == "Visits" and told["read"][1]["for"] == ["p_visits"]


def test_a_pipeline_somebody_else_shares_is_not_suggested(selection):
    stored_indicators.run_check(selection)
    selection.relations = [replace(r, home=None) for r in selection.relations]
    assert stored_indicators.overview(selection)["suggestion"] is None


class _Pipelines:
    """The workflow's two pipeline records, as Connect serves them in their own program."""

    refuse = False

    def __init__(self, **scope):
        assert scope.pop("access_token") == "token" and scope.pop("user") is not None
        assert scope == {"program_id": 5}

    def get_definition(self, pipeline_id):
        schema = {CHILDREN: CASE_PROPERTIES_SCHEMA, WEIGHTS: WEIGHT_SERIES_SCHEMA}[pipeline_id]
        return SimpleNamespace(id=pipeline_id, name=str(pipeline_id), schema=schema)

    def update_definition(self, pipeline_id, schema):
        if self.refuse:
            raise LabsAPIError("no", status_code=403)
        self.saved.append((pipeline_id, schema))

    def close(self):
        pass


@pytest.fixture
def pipelines(monkeypatch):
    fake = type("Fake", (_Pipelines,), {"saved": [], "refuse": False})
    monkeypatch.setattr("connect_labs.workflow.data_access.PipelineDataAccess", fake)
    return fake


def _add(selection, user, names, pipeline_id=WEIGHTS):
    return pipeline_fields.add(
        SimpleNamespace(user=user), SimpleNamespace(selection=selection), "token", pipeline_id, names
    )


def test_the_person_adds_the_suggested_field_word_for_word(selection, pipelines, django_user_model):
    user = django_user_model.objects.create(username="owner")
    stored_indicators.run_check(selection)
    names = stored_indicators.overview(selection)["suggestion"]["add_fields"]
    before = [f["name"] for f in WEIGHT_SERIES_SCHEMA["fields"]]
    assert _add(selection, user, names)["added"] == names
    [(pipeline_id, schema)] = pipelines.saved
    assert pipeline_id == WEIGHTS and [f["name"] for f in schema["fields"]] == before + names
    assert schema["fields"][-1] == next(f for f in CASE_PROPERTIES_SCHEMA["fields"] if f["name"] == names[-1])
    assert [f["name"] for f in WEIGHT_SERIES_SCHEMA["fields"]] == before


def test_adding_a_field_that_is_already_there_writes_and_records_nothing(
    selection, pipelines, django_user_model, monkeypatch
):
    user = django_user_model.objects.create(username="twice")
    fuller = {**WEIGHT_SERIES_SCHEMA, "fields": [*WEIGHT_SERIES_SCHEMA["fields"], {"name": "death_visits"}]}
    monkeypatch.setattr(
        pipelines,
        "get_definition",
        lambda self, pid: SimpleNamespace(
            id=pid, name=str(pid), schema=fuller if pid == WEIGHTS else CASE_PROPERTIES_SCHEMA
        ),
    )
    with mock.patch.object(pipeline_fields, "record") as recorded:
        assert _add(selection, user, ["death_visits"])["added"] == []
    assert not pipelines.saved and not recorded.called


def test_nothing_else_can_be_added_and_connect_decides_who_may(selection, pipelines, django_user_model):
    user = django_user_model.objects.create(username="reader")
    # In the other pipeline, but no indicator would gain by it, so nothing suggests it.
    src = stored_indicators.sources(selection.semantic, selection.relations)
    unasked = sorted(stored_indicators.addable(src) - stored_indicators.suggestible(src))[0]
    for names, pid in (
        (["made_up"], WEIGHTS),
        ([], WEIGHTS),
        (["death_visits"], CHILDREN),
        (["death_visits", unasked], WEIGHTS),
    ):
        with pytest.raises(engine.QueryError) as refused:
            _add(selection, user, names, pid)
        assert refused.value.code == "not_offered"
    pipelines.refuse = True
    with pytest.raises(engine.QueryError) as refused:
        _add(selection, user, ["death_visits"])
    assert refused.value.code == "not_editable"
    assert not pipelines.saved


# --- what a query needs, read from its SQL ---------------------------------------------------


@pytest.fixture(scope="module")
def sem():
    props, inds = load_registry("kmc")
    return semantic_relations.SemanticRelations(
        {}, props, inds, {}, {}, None, None, entity="sem_baby", entity_label="baby", row_id="baby_id"
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM sem_indicators",
        "SELECT value FROM sem_indicators WHERE grain = 'llo'",
        "SELECT value FROM sem_indicators WHERE indicator = 'X' OR grain = 'llo'",
        "SELECT value FROM sem_indicators WHERE NOT indicator = 'X'",
        "SELECT value FROM sem_indicators WHERE indicator <> 'X'",
        "SELECT value FROM sem_indicators i LEFT JOIN visits v ON i.indicator = 'X'",
        "SELECT i.value FROM sem_indicators i JOIN sem_indicators j ON TRUE WHERE i.measure = 'mortality'",
        "SELECT value FROM sem_indicators WHERE indicator IN (SELECT indicator FROM sem_indicators)",
        "WITH sem_indicators AS (SELECT 1 AS value) SELECT value FROM sem_indicators WHERE indicator = 'X'",
    ],
)
def test_a_query_that_does_not_name_its_indicators_needs_them_all(sql, sem):
    assert stored_indicators.needs(sql, sem).measures is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT value FROM sem_indicators WHERE measure = 'mortality' AND grain = 'llo'",
        "SELECT i.value FROM visits v, sem_indicators i WHERE (i.measure IN ('mortality'))",
        "WITH x AS (SELECT * FROM sem_indicators WHERE measure LIKE 'mortal%') SELECT * FROM x",
    ],
)
def test_a_query_that_names_its_indicators_needs_those(sql, sem):
    assert stored_indicators.needs(sql, sem).measures == {"mortality"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM sem_baby",
        "SELECT b.* FROM sem_baby b JOIN visits v ON TRUE",
        "SELECT to_jsonb(b) FROM sem_baby b",
        "SELECT sem_baby FROM sem_baby",
        "SELECT died FROM sem_baby NATURAL JOIN visits",
        "SELECT (SELECT b.*) FROM sem_baby b",
    ],
)
def test_a_query_that_may_read_a_whole_row_needs_every_column(sql, sem):
    assert stored_indicators.needs(sql, sem).columns is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT y, COUNT(*) AS n FROM sem_baby AS b(id, x, y) GROUP BY 1",
        "SELECT x.* FROM (sem_baby b CROSS JOIN (SELECT 1 AS one) o) x",
        "SELECT x.n FROM ((SELECT 1 AS n) p JOIN sem_baby b ON TRUE) x",
        'SELECT "B".* FROM sem_baby "B"',
        "SELECT b.to_jsonb FROM sem_baby b",
        "SELECT x FROM (TABLE sem_baby) x",
        "TABLE sem_baby",
        "SELECT COUNT(*) FROM sem_indicators \"I\" CROSS JOIN sem_indicators i WHERE i.indicator = 'X'",
        "SELECT v FROM sem_indicators AS i(indicator, v) WHERE indicator = 'X'",
    ],
)
def test_a_query_that_cannot_be_followed_needs_everything(sql, sem):
    """Each ran over a cut relation without an error, and gave another answer."""
    assert stored_indicators.needs(sql, sem) == stored_indicators.Needs(None, None)


def test_a_query_that_names_its_columns_needs_those(sem):
    need = stored_indicators.needs("WITH b AS (SELECT died, llo FROM sem_baby) SELECT *, COUNT(*) OVER () FROM b", sem)
    assert "died" in need.columns and "started" not in need.columns and need.measures == frozenset()


# ---- what a query over the indicators is estimated to take (``service.explain``) ------------------

VISITS_IN_SCOPE = 60_000


def _estimate(selection, sql, decision=None):
    """``service.explain``'s estimate over ``VISITS_IN_SCOPE`` visits, read as ``decision`` says."""
    from connect_labs.labs.access import scopes
    from connect_labs.labsdata import spaces

    space = mock.Mock(spec=spaces.OpenSpace, selection=selection, saved=False, statement_timeout_ms=20_000)
    with (
        mock.patch.object(service, "_held", return_value=space),
        mock.patch.object(service, "_kept", return_value=()),
        mock.patch.object(service, "_visits_in_scope", return_value=VISITS_IN_SCOPE),
        mock.patch.object(
            service, "_indicators_from", return_value=decision or stored_indicators.Decision(None, "checking")
        ),
    ):
        return service.explain(scopes.Caller(access_token="t"), space, sql)["estimate"]


def test_an_indicator_over_the_visits_is_not_estimated_as_a_bare_count(selection):
    count = _estimate(selection, "SELECT COUNT(*) FROM visits")
    one = _estimate(selection, "SELECT value FROM sem_indicators WHERE indicator = 'mortality'")
    every = _estimate(selection, "SELECT indicator, value FROM sem_indicators")
    assert count["seconds"] < 0.2 and count["form_fields_read_by_labs"] == 0
    assert one["seconds"] > 1, "labs opens every form to work an indicator out, whatever the SQL names"
    assert every["seconds"] > 2 * one["seconds"], "and reads more of each form for more indicators"
    assert every["form_fields_read_by_labs"] > one["form_fields_read_by_labs"] > 0


def test_the_estimate_is_close_to_what_was_measured(selection):
    """Seconds measured on labs over 60,622 visits, 2027-01-01. Its program's pipeline reads about half
    the fields this registry's does, so the estimate here sits above them."""
    measured = {
        "SELECT value FROM sem_indicators WHERE indicator = 'birth_copy_rate'": 1.6,
        "SELECT COUNT(*) FROM sem_baby": 1.3,
        "SELECT indicator, value FROM sem_indicators": 4.7,
        "SELECT * FROM sem_baby LIMIT 5": 4.6,
    }
    for sql, seconds in measured.items():
        assert seconds / 2 <= _estimate(selection, sql)["seconds"] <= seconds * 2, sql


def test_the_estimate_of_a_query_over_stored_rows_reads_no_form(selection):
    sql = "SELECT value FROM sem_indicators WHERE indicator = 'mortality'"
    stored_indicators.run_check(selection)
    decision = stored_indicators.decide(selection, sql)
    assert decision.plan is not None
    stored = _estimate(selection, sql, decision)
    assert stored["form_fields_read_by_labs"] == 0
    assert stored["seconds"] < _estimate(selection, sql)["seconds"]
