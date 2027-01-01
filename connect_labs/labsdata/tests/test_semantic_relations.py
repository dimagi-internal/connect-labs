"""The semantic layer as relations a Data query reads -- and the one governed number.

``sem_indicators`` and ``sem_<entity>`` are CTEs of the Data statement, built from the
runtime's own chain (Layer 1 ``build_visit_sql``, Layer 2 ``compile_props_sql``, Layer 3
``_rollup_select``). These tests run the KMC registry over real raw-cache rows BOTH ways --
``runtime.evaluate`` (what a saved run grades) and ``engine.run_query`` as the reader role,
under the same row-level grants as ``visits`` -- and require the same numbers.
"""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace
from unittest import mock

import pytest
from django.utils import timezone

from connect_labs.labsdata import engine, semantic_relations
from connect_labs.labsdata.scope import Opportunity
from connect_labs.semantic.runtime import evaluate, evaluate_with_cases, load_deployment_facts, load_registry
from connect_labs.semantic.tests.test_end_to_end import visit_cache  # noqa: F401 -- real raw-cache rows
from connect_labs.semantic.tests.test_end_to_end import (
    ENTITY_PIPELINE,
    ENTITY_SCHEMA,
    OPP,
    VISIT_PIPELINE,
    VISIT_SCHEMA,
    _config,
)

pytestmark = pytest.mark.django_db

AS_OF = "2026-04-01"
LLO = "Test LLO"
OPPS = [Opportunity(id=OPP, name="KMC test", llo=LLO)]


def _sem() -> semantic_relations.SemanticRelations:
    props, inds = load_registry("kmc")
    facts = load_deployment_facts("kmc")
    return semantic_relations.SemanticRelations(
        registry={"source": "disk", "name": "kmc"},
        props_doc=props,
        indicators_doc=inds,
        llo_map={OPP: LLO},
        settings=facts["settings"],
        pipeline_config=_config(ENTITY_SCHEMA, ENTITY_PIPELINE),
        extra_fields={"weight_g": _config(VISIT_SCHEMA, VISIT_PIPELINE)},
        entity="sem_baby",
        entity_label="baby",
        row_id="baby_id",
    )


def _as_a_run():
    """The registry a run grades from: the documents as they are, not as ``_sem`` settles them.
    No baby here has two visits on its first or latest day, where the two may rightly differ."""
    return load_registry("kmc")


def _query(sql: str, **kw):
    result = engine.run_query(OPPS, sql, max_rows=5000, semantic=_sem(), as_of=AS_OF, **kw)
    return [dict(zip(result.columns, row)) for row in result.rows]


def _close(a, b):
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) < 1e-9


def test_one_governed_number_both_ways(visit_cache):  # noqa: F811
    """Every indicator, at programme, opportunity and flw grain: sem_indicators (the Data
    query, as the reader role) equals the runtime's evaluation the run grades from, value
    reported as workflow_run_indicators reports a cell (a % as a fraction)."""
    sem = _sem()
    rows = evaluate(
        sem.pipeline_config,
        [OPP],
        extra_fields=sem.extra_fields,
        registry_documents=_as_a_run(),
        scopes=["programme", "opportunity", "flw"],
        as_of=f"DATE '{AS_OF}'",
        llo_map=sem.llo_map,
        settings=sem.settings,
    )
    by_grain = {(r["scope"], r.get("username")): r for r in rows}
    got = _query("SELECT * FROM sem_indicators WHERE grain IN ('programme', 'opportunity', 'flw')")
    assert got, "sem_indicators returned nothing"

    checked = 0
    for g in got:
        expected = by_grain[(g["grain"], g["username"] if g["grain"] == "flw" else None)]
        measure = g["measure"]
        raw = expected[measure]
        want = None if raw is None else float(raw) / (100 if g["unit"] == "%" else 1)
        assert _close(g["value"], want), (g["grain"], g["indicator"], g["value"], want)
        if f"{measure}_denominator" in expected:
            assert _close(g["denominator"], expected[f"{measure}_denominator"]), (g["indicator"], "denominator")
        assert g["n_cases"] == expected["n_cases"]
        checked += 1
    # Every indicator of the registry, at each grain row.
    assert checked == len(sem.catalog()) * len(by_grain)

    # The pin: one named indicator read the way a person asks for it.
    started = [g for g in got if g["measure"] == "started_cases" and g["grain"] == "programme"]
    assert len(started) == 1
    assert _close(started[0]["denominator"], by_grain[("programme", None)]["started_cases_denominator"])


@pytest.mark.parametrize("nulls", ["", " NULLS LAST", " nulls first"])
@pytest.mark.parametrize("way", ["", " ASC", " DESC"])
def test_a_tie_is_settled_however_the_order_is_written(way, nulls):
    settled = semantic_relations._settle_ties(f"(ARRAY_AGG(h ORDER BY visit_date{way}{nulls}))[1]")
    assert settled == f"(ARRAY_AGG(h ORDER BY visit_date{way}{nulls}, visit_id{way}))[1]"
    assert semantic_relations._settle_ties(settled) == settled


def test_the_entity_relation_is_the_runs_case_list(visit_cache):  # noqa: F811
    """sem_baby holds exactly the cases evaluate_with_cases lists, property for property."""
    sem = _sem()
    _rows, cases, _dropped = evaluate_with_cases(
        sem.pipeline_config,
        [OPP],
        scopes=["programme"],
        case_fields={"reg_date": "reg_date", "first_visit": "first_visit"},
        extra_fields=sem.extra_fields,
        registry_documents=_as_a_run(),
        as_of=f"DATE '{AS_OF}'",
        llo_map=sem.llo_map,
    )
    got = _query("SELECT baby_id, opportunity_id, username, llo, first_visit FROM sem_baby ORDER BY baby_id")
    assert [g["baby_id"] for g in got] == sorted(f"{c['opportunity_id']}|{c['entity_id']}" for c in cases)
    assert {g["llo"] for g in got} == {LLO}
    by_id = {f"{c['opportunity_id']}|{c['entity_id']}": c for c in cases}
    for g in got:
        assert str(g["first_visit"])[:10] == str(by_id[g["baby_id"]]["first_visit"])[:10]


def test_a_query_joins_the_entity_to_visits(visit_cache):  # noqa: F811
    """The point of it: properties by name beside the raw visits, in one statement."""
    got = _query(
        "SELECT b.baby_id, COUNT(*) AS visits FROM sem_baby b "
        "JOIN visits v ON v.opportunity_id = b.opportunity_id AND b.baby_id = v.opportunity_id || '|' || v.entity_id "
        "GROUP BY 1 ORDER BY 1"
    )
    assert [(g["baby_id"], g["visits"]) for g in got] == [(f"{OPP}|b1", 3), (f"{OPP}|b2", 2)]


def test_as_of_cuts_the_visits(visit_cache):  # noqa: F811
    """Graded as of a date, nothing after it exists -- as for a saved run."""
    sem = _sem()
    early = engine.run_query(
        OPPS, "SELECT n_cases FROM sem_indicators WHERE grain = 'programme' LIMIT 1", semantic=sem, as_of="2026-01-01"
    )
    late = engine.run_query(
        OPPS, "SELECT n_cases FROM sem_indicators WHERE grain = 'programme' LIMIT 1", semantic=sem, as_of=AS_OF
    )
    assert early.rows[0][0] == 1 and late.rows[0][0] == 2


def test_explain_hands_sql_that_runs_as_is(visit_cache):  # noqa: F811
    """semantic_registry_explain's `in_data_query` runs unchanged in a Data query (no Layer 1
    placeholder), and returns the indicator asked for, by id or by measure name."""
    from connect_labs.mcp.tools.semantic import in_data_query

    sem = _sem()
    record = SimpleNamespace(properties_doc=sem.props_doc, indicators_doc=sem.indicators_doc)
    target = sem.catalog()[0]
    for asked in (target["indicator"], target["id"]):
        pointer = in_data_query(record, [asked], "opportunity")
        assert pointer["relation"] == "sem_indicators" and pointer["properties_relation"] == "sem_baby"
        got = _query(pointer["sql"])
        assert [(g["indicator"], g["grain"], g["opportunity_id"]) for g in got] == [
            (target["indicator"], "opportunity", OPP)
        ]


def test_data_explain_plans_the_semantic_relations(visit_cache):  # noqa: F811
    """data_explain plans the statement data_query runs, sem_* CTEs and all."""
    plan = engine.explain_query(OPPS, "SELECT * FROM sem_indicators", semantic=_sem(), as_of=AS_OF)
    assert plan and plan[0].get("Plan")


def test_a_bad_as_of_is_refused_as_sql():
    with pytest.raises(engine.QueryError) as e:
        engine.compose_query(OPPS, "SELECT 1", semantic=_sem(), as_of="2026-13-40'; DROP TABLE x;--")
    assert e.value.code == "invalid_sql"


def test_relations_are_written_only_when_named():
    sem = _sem()
    plain = engine.compose_query(OPPS, "SELECT COUNT(*) FROM visits", semantic=sem)
    assert "semantic_props" not in plain.final_sql
    named = engine.compose_query(OPPS, "SELECT COUNT(*) FROM sem_baby", semantic=sem)
    assert "semantic_props" in named.final_sql
    # Layer 1 reads the raw cache through a CTE over the qualified table (the search_path is
    # empty), and the only grants are the visits slot `visits` already holds.
    assert "labs_raw_visit_cache AS NOT MATERIALIZED (SELECT * FROM public.labs_raw_visit_cache)" in named.final_sql
    assert named.grants == engine.visit_grants(OPPS)


def test_without_a_registry_the_names_are_unknown_tables():
    with pytest.raises(engine.QueryError) as e:
        engine.compose_query(OPPS, "SELECT * FROM sem_indicators")
    assert e.value.code == "table_not_allowed"


def test_validation_over_no_data_compiles_the_whole_chain(visit_cache):  # noqa: F811
    out = engine.validate_query("SELECT indicator, value FROM sem_indicators", semantic=_sem())
    assert out["columns"] == ["indicator", "value"]


def test_haversine_is_qualified():
    text = "SELECT haversine_meters(1, 2, 3, 4), x.haversine_meters(1)"
    assert semantic_relations._HAVERSINE.sub("public.haversine_meters(", text) == (
        "SELECT public.haversine_meters(1, 2, 3, 4), x.haversine_meters(1)"
    )


def test_describe_lists_relations_and_definitions():
    out = semantic_relations.describe(_sem())
    assert set(out["relations"]) == {"sem_baby", "sem_indicators"}
    columns = {c["name"] for c in out["relations"]["sem_baby"]["columns"]}
    assert {"baby_id", "llo", "first_visit"} <= columns
    assert out["indicators"] and all(i["indicator"] and i["measure"] for i in out["indicators"])
    assert any(i.get("definition") for i in out["indicators"])


# --- bind: which workflows get relations, and never more reach than visits -----------------


def _definition(**data):
    return SimpleNamespace(id=7, name="wf", registry_source={}, pipeline_sources=[], data=data, template_type=None)


def _bind(configs, semantic_report=True):
    with mock.patch("connect_labs.workflow.run_grading.is_semantic_report", return_value=semantic_report):
        return semantic_relations.bind(_definition(), "token", {"opportunity_id": OPP}, configs)


def test_a_workflow_not_graded_by_a_registry_gets_none():
    assert _bind({}, semantic_report=False) is None


def test_a_workflow_that_names_a_registry_but_is_no_indicator_report_says_why():
    """It looks wired up to whoever built it, so its missing indicators need a reason."""
    definition = SimpleNamespace(**{**vars(_definition()), "registry_source": {"registry_id": 5}})
    with (
        mock.patch("connect_labs.workflow.run_grading.is_semantic_report", return_value=False),
        pytest.raises(semantic_relations.NotOffered, match="semantic_snapshot"),
    ):
        semantic_relations.bind(definition, "token", {"opportunity_id": OPP}, {})


def test_bind_uses_the_pipelines_already_read():
    configs = {
        "children": ({"visits_source": True, "pipeline_id": 1}, _config(ENTITY_SCHEMA, ENTITY_PIPELINE)),
        "weights": ({"visits_source": True, "pipeline_id": 2}, _config(VISIT_SCHEMA, VISIT_PIPELINE)),
        "unused": ({"visits_source": True, "pipeline_id": 3}, _config(VISIT_SCHEMA, VISIT_PIPELINE)),
    }
    sem = _bind(configs)
    assert sem.names == ("sem_baby", "sem_indicators")
    assert sem.pipeline_config is configs["children"][1]
    # It says which of the workflow's pipelines the figures come from, and only those.
    told = semantic_relations.describe(sem)["built_from"]["pipelines"]
    assert told[0]["alias"] == "children" and "every visit" in told[0]["gives"]
    assert {p["alias"] for p in told} == {"children", *(a for a in ("weights",) if sem.extra_fields)}
    assert all(p["pipeline_id"] == configs[p["alias"]][0]["pipeline_id"] for p in told)


def test_a_registry_the_space_chose_binds_to_the_workflows_pipelines():
    """A space may name a registry its workflow is not graded by (a working copy): it is
    resolved in place of the workflow's, over the same pipelines, under the same checks."""
    from connect_labs.semantic import workflow_binding

    real = workflow_binding.resolve_registry_for
    asked = []

    def resolve(definition, **kwargs):
        asked.append(dict(definition.registry_source))
        return real(SimpleNamespace(registry_source={}), **kwargs)  # the on-disk docs stand in

    configs = {"children": ({"visits_source": True}, _config(ENTITY_SCHEMA, ENTITY_PIPELINE))}
    registry = {"registry_id": 28030, "public": True}
    with (
        mock.patch("connect_labs.workflow.run_grading.is_semantic_report", return_value=False),
        mock.patch.object(workflow_binding, "resolve_registry_for", side_effect=resolve),
    ):
        sem = semantic_relations.bind(_definition(), "token", {"opportunity_id": OPP}, configs, registry=registry)
    assert asked == [registry]
    assert sem.names == ("sem_baby", "sem_indicators")
    assert sem.registry["registry_id"] == 28030
    # The pipeline checks still hold for a chosen registry.
    hq = _config({**ENTITY_SCHEMA, "data_source": {"type": "cchq_forms"}}, ENTITY_PIPELINE)
    with (
        mock.patch.object(workflow_binding, "resolve_registry_for", side_effect=resolve),
        pytest.raises(semantic_relations.NotOffered, match="another source"),
    ):
        semantic_relations.bind(
            _definition(),
            "token",
            {"opportunity_id": OPP},
            {"children": ({"visits_source": True}, hq)},
            registry=registry,
        )


def test_a_missing_entity_pipeline_says_whether_it_is_absent_or_unreadable():
    """Absent and unreadable need different fixes, so the refusal names which, with the aliases
    the workflow does have."""
    with pytest.raises(semantic_relations.NotOffered, match=r"alias 'children'.*aliases: none"):
        _bind({})
    visits = _config(VISIT_SCHEMA, VISIT_PIPELINE)
    with pytest.raises(semantic_relations.NotOffered, match=r"no pipeline with the alias 'children'.*'visits'"):
        _bind({"visits": ({"visits_source": True}, visits)})
    unreadable = {"error": "pipeline not readable by this person where it lives (its home_scope)"}
    with pytest.raises(semantic_relations.NotOffered, match=r"'children' cannot be read: pipeline not readable"):
        _bind({"children": (unreadable, None)})


def test_a_pipeline_over_another_source_is_not_offered():
    hq = _config({**ENTITY_SCHEMA, "data_source": {"type": "cchq_forms"}}, ENTITY_PIPELINE)
    with pytest.raises(semantic_relations.NotOffered, match="another source"):
        _bind({"children": ({"visits_source": False}, hq)})
    # Even when the entry claims visits, the slot decides: only the visits slot is granted.
    with pytest.raises(semantic_relations.NotOffered, match="another source"):
        _bind({"children": ({"visits_source": True}, hq)})


def test_the_entity_relation_name_never_shadows_the_indicators():
    assert semantic_relations.relation_name("Baby") == "sem_baby"
    assert semantic_relations.relation_name("indicators") == "sem_indicators_cases"


def test_as_of_sql():
    assert semantic_relations.as_of_sql(None) == f"DATE '{timezone.now().date().isoformat()}'"
    assert semantic_relations.as_of_sql("2026-04-01") == "DATE '2026-04-01'"
    assert semantic_relations.as_of_sql(dt.date(2026, 4, 1)) == "DATE '2026-04-01'"
