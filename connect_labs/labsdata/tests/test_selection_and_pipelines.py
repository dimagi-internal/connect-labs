"""Choosing what a query reads: programs, opportunities, a workflow and its pipelines.

What these pin is the containment: a program is only the opportunities of it the
person holds; a workflow is refused whole if it spans one they do not; its pipeline
relations hold only that pipeline's current rows for those opportunities -- and the
database grants nothing else, even to SQL that names the cache directly.

Fixture data is invented (no real visits, no names): this repo is public.
"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.labs.access import scopes
from connect_labs.labs.analysis.backends.sql.models import ComputedFLWCache, ComputedVisitCache
from connect_labs.labsdata import engine, pipelines, scope, spaces
from connect_labs.labsdata.engine import QueryError, run_query
from connect_labs.labsdata.pipelines import PipelineRelation
from connect_labs.labsdata.scope import Opportunity, ScopeError

pytestmark = pytest.mark.django_db

HELD = Opportunity(id=901, name="Opp A", llo="LLO One", program_id=40)
ALSO_HELD = Opportunity(id=902, name="Opp B", llo="LLO Two", program_id=40)
OTHER_PROGRAM = Opportunity(id=904, name="Opp D", llo="LLO One", program_id=41)
NOT_HELD = 903

FLW = PipelineRelation(
    name="p_flw_summary",
    alias="flw_summary",
    pipeline_id=77,
    pipeline_name="FLW summary",
    stage="aggregated",
    config_hash="current",
    field_names=("score", "met_target", "district"),
)
PER_VISIT = PipelineRelation(
    name="p_visits",
    alias="visits",
    pipeline_id=78,
    pipeline_name="Per visit",
    stage="visit_level",
    config_hash="current",
    field_names=("muac",),
)


def _flw(opp, username, score, *, config_hash="current", pipeline_id=77, expired=False, visit_count=10):
    return ComputedFLWCache(
        opportunity_id=opp,
        pipeline_id=pipeline_id,
        config_hash=config_hash,
        visit_count=visit_count,
        expires_at=timezone.now() + timedelta(hours=-1 if expired else 1),
        username=username,
        aggregated_fields={"score": score, "met_target": score >= 3, "district": f"d{score % 2}"},
        total_visits=score * 2,
    )


@built_once
def stored():
    ComputedFLWCache.objects.bulk_create(
        [_flw(901, f"w{i}", i) for i in range(1, 5)]
        + [_flw(902, f"w{i}", i + 10) for i in range(1, 3)]
        # Another opportunity's rows, an old configuration, expired rows, another pipeline,
        # and an older generation: none of them may be served.
        + [_flw(NOT_HELD, f"w{i}", 99) for i in range(1, 6)]
        + [_flw(901, f"old{i}", 50, config_hash="before-edit") for i in range(3)]
        + [_flw(901, f"gone{i}", 60, expired=True) for i in range(3)]
        + [_flw(901, f"other{i}", 70, pipeline_id=4242) for i in range(3)]
        + [_flw(901, f"stale{i}", 80, visit_count=5) for i in range(3)]
    )
    ComputedVisitCache.objects.bulk_create(
        [
            ComputedVisitCache(
                opportunity_id=901,
                pipeline_id=78,
                config_hash="current",
                visit_count=10,
                expires_at=timezone.now() + timedelta(hours=1),
                visit_id=f"v{i}",
                username="w1",
                visit_date=date(2026, 9, 1) + timedelta(days=i),
                computed_fields={"muac": 11.5 + i},
            )
            for i in range(3)
        ]
    )


def test_a_pipeline_relation_is_its_current_rows_for_the_chosen_opportunities(stored):
    result = run_query(
        [HELD, ALSO_HELD], "SELECT opportunity_id, username, score FROM p_flw_summary ORDER BY 1, 2", relations=[FLW]
    )
    assert result.rows == [
        [901, "w1", 1],
        [901, "w2", 2],
        [901, "w3", 3],
        [901, "w4", 4],
        [902, "w1", 11],
        [902, "w2", 12],
    ]


def test_pipeline_fields_become_typed_columns(stored):
    # Numbers compare as numbers and booleans filter as booleans, with no casts.
    sql = "SELECT COUNT(*), SUM(score) FROM p_flw_summary WHERE score > 2 AND met_target AND district = 'd1'"
    assert run_query([HELD], sql, relations=[FLW]).rows == [[1, 3]]


def test_a_pipeline_joins_visits_and_other_pipelines(stored):
    sql = (
        "SELECT f.username, COUNT(v.visit_id) FROM p_flw_summary f "
        "JOIN p_visits v USING (opportunity_id, username) GROUP BY 1"
    )
    assert run_query([HELD], sql, relations=[FLW, PER_VISIT]).rows == [["w1", 3]]


def test_a_pipeline_name_the_selection_does_not_carry_is_refused(stored):
    with pytest.raises(QueryError) as e:
        run_query([HELD], "SELECT * FROM p_flw_summary")
    assert e.value.code == "table_not_allowed"


def test_past_the_validator_the_database_grants_only_the_selected_pipeline_rows(stored, monkeypatch):
    from connect_labs.labsdata.validator import ExplorerValidator

    monkeypatch.setattr(ExplorerValidator, "_validate_table_access", lambda self, statement, sql: None)
    sql = "SELECT opportunity_id, pipeline_id, COUNT(*) FROM public.labs_computed_flw_cache GROUP BY 1, 2"
    # Every stored row of pipeline 77 on 901 (4 current, and old, expired and superseded
    # ones the relation itself never serves) -- but not 903's,
    # and not pipeline 4242's: the grant is (opportunity, pipeline), nothing wider.
    assert run_query([HELD], sql, relations=[FLW]).rows == [[901, 77, 13]]
    # Without the workflow chosen, no pipeline rows at all.
    assert run_query([HELD], sql).rows == []


def test_status_says_which_opportunities_have_no_current_results(stored):
    assert engine.pipeline_status([HELD, ALSO_HELD], [FLW, PER_VISIT]) == {
        "p_flw_summary": {901: 4, 902: 2},
        "p_visits": {901: 3, 902: 0},
    }


def test_validation_sees_the_real_columns_but_no_rows(stored):
    out = engine.validate_query("SELECT username, score FROM p_flw_summary", relations=[FLW], field_opps=[HELD])
    assert out["columns"] == ["username", "score"]


def test_relation_names_are_plain_identifiers():
    assert pipelines.relation_name("FLW Summary (v2)", 5) == "p_flw_summary_v2"
    assert pipelines.relation_name(None, 5) == "p_5"


# --- programs ---------------------------------------------------------------


def _directory():
    return {o.id: o for o in (HELD, ALSO_HELD, OTHER_PROGRAM)}


def _holding(opps, programs):
    return (
        mock.patch.object(scopes, "opportunity_ids", return_value=set(opps)),
        mock.patch.object(scopes, "program_ids", return_value=set(programs)),
        mock.patch.object(scope, "directory", return_value=_directory()),
    )


def test_a_program_is_the_opportunities_of_it_the_person_holds():
    a, b, c = _holding({901, 904}, {40, 41})
    with a, b, c:
        opps, programs = scope.expand(scopes.Caller(access_token="t"), [904], [40])
    # 902 is in program 40 but not held: it is not read, and not refused either.
    assert [o.id for o in opps] == [901, 904]
    assert programs == [{"id": 40, "name": "Program 40", "opportunity_ids": [901]}]


def test_a_program_goes_by_its_own_name():
    seen = [
        scope.Opportunity(id=901, name="One", llo="", program_id=40, program_name=""),
        scope.Opportunity(id=903, name="Three", llo="", program_id=41, program_name="Another"),
        scope.Opportunity(id=904, name="Four", llo="", program_id=40, program_name="Its own"),
    ]
    a, b, _ = _holding({901, 903, 904}, {40, 41})
    with a, b, mock.patch.object(scope, "directory", return_value={o.id: o for o in seen}):
        _, programs = scope.expand(scopes.Caller(access_token="t"), [], [40])
    assert [p["name"] for p in programs] == ["Its own"]


def test_a_program_the_person_does_not_hold_is_refused():
    a, b, c = _holding({901}, {40})
    with a, b, c, pytest.raises(ScopeError) as e:
        scope.expand(scopes.Caller(access_token="t"), [], [41])
    assert e.value.code == "not_held" and "41" in e.value.message


# --- workflows --------------------------------------------------------------


def _workflow(opportunity_ids, sources):
    return SimpleNamespace(id=12, name="Weekly review", pipeline_sources=sources, opportunity_ids=opportunity_ids)


def _read_pipeline(source, token, owner):
    pid = source["pipeline_id"]
    entry = {"alias": source["alias"], "pipeline_id": pid, "name": f"Pipeline {pid}"}
    if pid == 3:
        return {**entry, "error": "pipeline not readable by this person"}, None
    config = SimpleNamespace(
        terminal_stage=SimpleNamespace(value="aggregated"),
        fields=[SimpleNamespace(name="score")],
        histograms=[],
    )
    return {**entry, "visits_source": pid != 2}, config


def _choose(opportunity_ids, held, added=None):
    sources = [
        {"pipeline_id": 1, "alias": "flw summary"},
        {"pipeline_id": 2, "alias": "cases"},
        {"pipeline_id": 3, "alias": "hidden"},
    ]
    owner = {"opportunity_id": 901}
    with (
        mock.patch.object(
            pipelines, "read_workflow", return_value=(_workflow(opportunity_ids, sources), "t", owner, opportunity_ids)
        ),
        mock.patch.object(pipelines, "read_pipeline", side_effect=_read_pipeline),
        mock.patch.object(scopes, "opportunity_ids", return_value=held),
        mock.patch.object(scope, "directory", return_value=_directory()),
        mock.patch("connect_labs.labs.analysis.utils.get_config_hash", return_value="h"),
    ):
        return pipelines.workflow_selection(scopes.Caller(access_token="t"), 12, opportunity_id=901, pipelines=added)


def test_a_workflow_brings_its_opportunities_and_its_visit_pipelines():
    chosen = _choose([901, 902], {901, 902})
    assert [o.id for o in chosen.opportunities] == [901, 902]
    assert [(r.name, r.pipeline_id, r.stage) for r in chosen.relations] == [("p_flw_summary", 1, "aggregated")]
    # Another source's pipeline is listed, not offered; one the person cannot read neither.
    assert {n["pipeline_id"]: n["reason"][:20] for n in chosen.not_offered} == {
        2: "computed from anothe",
        3: "pipeline not readabl",
    }


def test_a_workflow_spanning_an_opportunity_the_person_does_not_hold_is_refused_whole():
    with pytest.raises(ScopeError) as e:
        _choose([901, NOT_HELD], {901})
    assert e.value.code == "not_held"


def test_a_workflow_source_carries_the_registry_the_space_chose():
    sem = object()
    chosen = pipelines.WorkflowSelection(
        workflow={"id": 12, "name": "KC Pulse", "scope": {"opportunity_id": 901}},
        opportunities=[],
        relations=[],
        not_offered=[],
        semantic=sem,
    )
    workflow = {"id": 12, "opportunity_id": 901, "registry": {"registry_id": "28030", "public": True, "name": "KMC"}}
    with mock.patch.object(pipelines, "workflow_selection", return_value=chosen) as pick:
        made = spaces.generate(scopes.Caller(access_token="t"), workflow=workflow)
    assert pick.call_args.kwargs["registry"] == {"registry_id": 28030, "public": True, "name": "KMC"}
    # Saved with the space, so every open binds the same registry.
    assert made.space.workflow == {
        "id": 12,
        "opportunity_id": 901,
        "registry": {"registry_id": 28030, "public": True, "name": "KMC"},
    }


def test_a_registry_that_will_not_bind_is_refused_with_why():
    chosen = pipelines.WorkflowSelection(
        workflow={"id": 12, "name": "", "scope": {}},
        opportunities=[],
        relations=[],
        not_offered=[{"semantic_registry": True, "reason": "semantic relations not offered: no entity pipeline"}],
        semantic=None,
    )
    workflow = {"id": 12, "opportunity_id": 901, "registry": {"registry_id": 28030}}
    with mock.patch.object(pipelines, "workflow_selection", return_value=chosen), pytest.raises(ScopeError) as e:
        spaces.generate(scopes.Caller(access_token="t"), workflow=workflow)
    assert e.value.code == "bad_scope"
    assert "28030" in e.value.message and "no entity pipeline" in e.value.message


def test_a_registry_ref_is_normalised_and_bad_ones_refused():
    assert spaces._registry_ref(None) is None
    assert spaces._registry_ref({}) is None
    assert spaces._registry_ref({"registry_id": 5, "program_id": "7"}) == {"registry_id": 5, "program_id": 7}
    for bad in (
        {"registry_id": "x"},
        {"public": True},
        "28030",
        {"registry_id": 5, "program_id": 1, "opportunity_id": 2},
    ):
        with pytest.raises(ScopeError):
            spaces._registry_ref(bad)


def test_a_space_adds_a_pipeline_beside_the_workflows_own_under_its_alias():
    """A registry reads its pipelines by alias; a space may add the one its workflow lacks.
    It is read and offered exactly as the workflow's own, and reaches the registry binding."""
    added = [{"pipeline_id": 19776, "alias": "children", "home_scope": {"public": True}}]
    with mock.patch.object(pipelines.semantic_relations, "bind", return_value=None) as bind:
        chosen = _choose([901], {901}, added=added)
    assert [(r.name, r.pipeline_id) for r in chosen.relations] == [("p_flw_summary", 1), ("p_children", 19776)]
    assert "children" in bind.call_args.args[3]
    # Carried on the selection, so a refill runs it where it lives with the workflow's own.
    assert chosen.workflow["added_pipelines"] == added


def test_an_added_pipeline_may_not_take_an_alias_the_workflow_uses():
    with pytest.raises(ScopeError) as e:
        _choose([901], {901}, added=[{"pipeline_id": 50, "alias": "cases"}])
    assert "already has a pipeline with the alias 'cases'" in e.value.message


def test_a_space_saves_its_added_pipelines_and_refuses_one_that_gives_nothing():
    def selection(not_offered):
        return pipelines.WorkflowSelection(
            workflow={"id": 12, "name": "", "scope": {}},
            opportunities=[],
            relations=[],
            not_offered=not_offered,
            semantic=None,
        )

    workflow = {
        "id": 12,
        "opportunity_id": 901,
        "pipelines": [{"pipeline_id": "19776", "alias": "Children", "home_scope": {"public": True}, "name": "KMC"}],
    }
    with mock.patch.object(pipelines, "workflow_selection", return_value=selection([])) as pick:
        made = spaces.generate(scopes.Caller(access_token="t"), workflow=workflow)
    ref = [{"pipeline_id": 19776, "alias": "children", "home_scope": {"public": True}, "name": "KMC"}]
    assert pick.call_args.kwargs["pipelines"] == ref
    assert made.space.workflow == {"id": 12, "opportunity_id": 901, "pipelines": ref}
    unreadable = [{"alias": "children", "pipeline_id": 19776, "reason": "pipeline not readable by this person"}]
    with (
        mock.patch.object(pipelines, "workflow_selection", return_value=selection(unreadable)),
        pytest.raises(ScopeError) as e,
    ):
        spaces.generate(scopes.Caller(access_token="t"), workflow=workflow)
    assert e.value.message == ("Pipeline #19776 cannot be added as 'children': pipeline not readable by this person")


def test_an_added_pipeline_ref_is_normalised_and_bad_ones_refused():
    assert spaces._pipeline_refs(None) == []
    assert spaces._pipeline_refs([{"pipeline_id": "7", "alias": " Kids ", "home_scope": {"program_id": "3"}}]) == [
        {"pipeline_id": 7, "alias": "kids", "home_scope": {"program_id": 3}}
    ]
    for bad in (
        {"pipeline_id": 7, "alias": "kids"},
        [{"alias": "kids"}],
        [{"pipeline_id": 7, "alias": "1kids"}],
        [{"pipeline_id": 7, "alias": "my kids"}],
        [{"pipeline_id": 7, "alias": "a"}, {"pipeline_id": 8, "alias": "a"}],
        [{"pipeline_id": 7, "alias": "a", "home_scope": {"program_id": 1, "opportunity_id": 2}}],
        [{"pipeline_id": i, "alias": f"a{i}"} for i in range(spaces.MAX_ADDED_PIPELINES + 1)],
    ):
        with pytest.raises(ScopeError):
            spaces._pipeline_refs(bad)


def test_a_workflow_is_chosen_instead_of_opportunities_not_beside_them():
    with pytest.raises(ScopeError) as e:
        spaces.generate(scopes.Caller(access_token="t"), [901], workflow={"id": 12, "opportunity_id": 901})
    assert e.value.code == "bad_scope"


# --- the "no user visit data" gate reads the whole selection ----------------


def test_the_restricted_gate_resolves_programs_and_workflows_not_only_opportunity_ids():
    from connect_labs.mcp import visit_access

    resolve = visit_access.RESOLVERS["data_query"]
    with (
        mock.patch.object(
            visit_access, "_program_opportunity_ids", side_effect=lambda p: [10501, 10502] if p == 10500 else None
        ),
        mock.patch.object(
            visit_access, "_workflow", return_value=lambda user, args: [10601] if args.get("id") == 6 else None
        ),
    ):
        assert resolve(None, {"opportunity_ids": [10001]}) == [10001]
        assert resolve(None, {"opportunity_ids": [10001], "program_ids": [10500]}) == [10001, 10501, 10502]
        assert resolve(None, {"workflow": {"id": 6, "opportunity_id": 10601}}) == [10601]
        # A synthetic opportunity beside a production program, or a workflow the gate
        # cannot resolve, refuses the whole call -- it would otherwise read production data.
        assert resolve(None, {"opportunity_ids": [10001], "program_ids": [40]}) is None
        assert resolve(None, {"opportunity_ids": [10001], "workflow": {"id": 7, "opportunity_id": 2166}}) is None
        assert resolve(None, {"opportunity_ids": [10001], "workflow": "6"}) is None
    for name in ("data_describe", "explorer_describe", "explorer_query"):
        assert visit_access.RESOLVERS[name] is resolve


def test_the_pipelines_to_add_are_shared_ones_then_the_workflows_opportunities_own():
    from connect_labs.labsdata import service

    def record(i, name):
        return SimpleNamespace(id=i, name=name, description="")

    access = mock.MagicMock()
    access.list_shared_pipelines.return_value = [record(19776, "KMC children")]
    access.list_definitions.return_value = [record(19776, "KMC children"), record(11, "kmc base")]
    definition = SimpleNamespace(pipeline_sources=[{"pipeline_id": 11, "alias": "kmc_base"}])
    held = [SimpleNamespace(id=901, name="Opp 901")]
    with (
        mock.patch.object(
            spaces, "workflow_held", return_value=(definition, "t", {"opportunity_id": 901}, [901], held)
        ),
        mock.patch("connect_labs.workflow.data_access.PipelineDataAccess", return_value=access),
    ):
        listed = service.addable_pipelines(scopes.Caller(access_token="t"), {"id": 12, "opportunity_id": 901})
    by_id = {p["id"]: p for p in listed["pipelines"]}
    # A shared one is read where anyone signed in can; one of an opportunity, in that opportunity.
    assert by_id[19776]["pipeline"] == {"pipeline_id": 19776, "name": "KMC children", "home_scope": {"public": True}}
    assert by_id[11]["pipeline"]["home_scope"] == {"opportunity_id": 901}
    assert by_id[11]["in_workflow"] and not by_id[19776]["in_workflow"]
    access.list_definitions.assert_called_once_with(opportunity_id=901)
    access.close.assert_called_once()
