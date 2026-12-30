"""The offer of a workflow that brings a selection's programme indicators: it finds the
programme's own report, and offers only what would work for this person."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.cache import cache

from connect_labs.labs.access.scopes import Caller
from connect_labs.labsdata import indicator_offer, scope, service, spaces
from connect_labs.mcp.tools import labsdata as tool

A, B, C = (scope.Opportunity(id=i, name=f"Opp {i}", llo="", program_id=40) for i in (1, 2, 3))
SEMANTIC = SimpleNamespace(
    catalog=lambda: [
        {"id": "c01", "indicator": "C01", "title": "Registered"},
        {"id": "c02", "indicator": "C02", "title": "Lost by day 28"},
    ],
    registry={"registry_id": 55},
    built_from=[{"alias": "visits"}],
)


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def workflow(wid, opps, *, graded=True, name=None, registry=None):
    inputs = {"builder": "semantic_snapshot"} if graded else {"builder": "other"}
    return SimpleNamespace(
        id=wid,
        name=name or f"Report {wid}",
        opportunity_ids=opps,
        pipeline_sources=[{"alias": "visits", "pipeline_id": 70}],
        registry_source={"registry_id": registry or wid},
        template_type="",
        data={"snapshot_inputs": inputs, "config": {}},
    )


@contextmanager
def connect(by_scope, *, semantic=SEMANTIC, not_held=(), broken=()):
    """Connect holding ``by_scope``'s workflows: ``{("program_id", 40): [workflow, ...]}``."""
    records = {r.id: r for rs in by_scope.values() for r in rs}
    built = [SimpleNamespace(pipeline_id=70, name="p_visits", pipeline_name="Weights")]
    listed, resolved = [], []

    def access(access_token=None, **owner):
        key = next(iter(owner.items()))
        listed.append(key)
        client = mock.MagicMock()
        if key in broken:
            client.list_definitions.side_effect = RuntimeError("403")
        else:
            client.list_definitions.return_value = by_scope.get(key, [])
        return client

    def resolve(caller, wid, **owner):
        resolved.append(wid)
        if wid in not_held:
            raise scope.ScopeError("not_held", "no")
        opps = [scope.Opportunity(id=i, name="", llo="") for i in records[wid].opportunity_ids]
        served = semantic.get(wid) if isinstance(semantic, dict) else semantic
        return SimpleNamespace(opportunities=opps, semantic=served, relations=built)

    with (
        mock.patch("connect_labs.workflow.data_access.WorkflowDataAccess", side_effect=access),
        mock.patch("connect_labs.workflow.page_mode.is_page", return_value=False),
        mock.patch("connect_labs.labsdata.pipelines.workflow_selection", side_effect=resolve),
    ):
        yield SimpleNamespace(listed=listed, resolved=resolved)


def chosen(*opps, workflow=None, programs=()):
    return spaces.Selection(opportunities=list(opps), workflow=workflow, programs=list(programs))


CALLER = Caller(user=SimpleNamespace(pk=5), access_token="t")


def ids(offers):
    return [o["id"] for o in offers]


def test_choosing_opportunities_finds_the_report_their_programme_owns():
    with connect({("program_id", 40): [workflow(9, [1, 2, 3])], ("opportunity_id", 1): [workflow(8, [1])]}):
        offers = indicator_offer.find(CALLER, chosen(A, B))
    # The opportunity's own report covers one of the two, so only the programme's is offered.
    assert offers == [
        {
            "id": 9,
            "name": "Report 9",
            "scope": {"program_id": 40},
            "covers": [1, 2],
            "chosen": 2,
            "also_reads": 1,
            "indicators": 2,
            "definitions": {
                "name": "Report 9",
                "workflow": {"id": 9, "program_id": 40},
                "registry_id": 55,
                "indicators": [
                    {"indicator": "C01", "title": "Registered"},
                    {"indicator": "C02", "title": "Lost by day 28"},
                ],
                "pipelines": [
                    {
                        "alias": "visits",
                        "pipeline_id": 70,
                        "name": "Weights",
                        "relation": "p_visits",
                        "indicators": True,
                    }
                ],
            },
        }
    ]


def test_the_closest_fit_comes_first_and_at_most_three_are_offered():
    reports = [workflow(9, [1, 2, 3]), workflow(8, [1]), workflow(7, [1, 2]), workflow(6, [1])]
    with connect({("program_id", 40): reports}):
        assert ids(indicator_offer.find(CALLER, chosen(A))) == [6, 8, 7]


def test_reports_that_answer_alike_are_offered_once_as_the_longest_standing():
    copies = [workflow(i, [1, 2], registry=5) for i in (30, 12, 21)]
    with connect({("program_id", 40): [*copies, workflow(40, [1, 2], registry=6)]}) as seen:
        assert ids(indicator_offer.find(CALLER, chosen(A, B))) == [12, 40]
    assert seen.resolved == [12, 40]


def test_a_copy_is_offered_when_the_original_would_not_work():
    copies = [workflow(12, [1], registry=5), workflow(21, [1], registry=5)]
    with connect({("program_id", 40): copies}, not_held={12}):
        assert ids(indicator_offer.find(CALLER, chosen(A))) == [21]


def test_a_report_with_another_pipeline_is_its_own_offer():
    other = workflow(21, [1], registry=5)
    other.pipeline_sources = [{"alias": "visits", "pipeline_id": 71}]
    with connect({("program_id", 40): [workflow(12, [1], registry=5), other]}):
        assert ids(indicator_offer.find(CALLER, chosen(A))) == [12, 21]


def test_a_report_that_would_not_work_for_this_person_is_not_offered():
    reports = [workflow(9, [1]), workflow(8, [1]), workflow(7, [1], graded=False), workflow(6, [3])]
    # 9 reads something they do not hold, 8's indicators cannot be served, 7 is not graded, 6 reads other data.
    with connect({("program_id", 40): reports}, not_held={9}, semantic={}) as seen:
        assert indicator_offer.find(CALLER, chosen(A)) == []
    assert sorted(seen.resolved) == [8, 9]


def test_nothing_is_looked_up_once_a_workflow_is_chosen():
    with connect({("program_id", 40): [workflow(9, [1])]}) as seen:
        assert indicator_offer.find(CALLER, chosen(A, workflow={"id": 3})) == []
    assert seen.listed == []


def test_an_offer_is_reused_for_the_same_person_and_selection_only():
    held = {("program_id", 40): [workflow(9, [1, 2])]}
    other = Caller(user=SimpleNamespace(pk=6), access_token="u")
    with connect(held) as seen:
        first = indicator_offer.find(CALLER, chosen(A))
        calls = len(seen.listed)
        assert indicator_offer.find(CALLER, chosen(A)) == first
        assert len(seen.listed) == calls
        indicator_offer.find(other, chosen(A))
        assert len(seen.listed) == 2 * calls
        indicator_offer.find(CALLER, chosen(A, B))
        assert len(seen.listed) > 2 * calls


def test_a_scope_connect_would_not_list_costs_nothing_and_is_asked_again():
    held = {("program_id", 40): [workflow(9, [1])]}
    with connect(held, broken={("program_id", 40)}):
        assert indicator_offer.find(CALLER, chosen(A)) == []
    with connect(held):
        assert ids(indicator_offer.find(CALLER, chosen(A))) == [9]


def test_a_failure_never_reaches_the_person():
    with mock.patch.object(service, "list_workflows", side_effect=RuntimeError("down")):
        assert indicator_offer.find(CALLER, chosen(A)) == []


def test_describe_gives_an_agent_the_argument_to_pass():
    with connect({("program_id", 40): [workflow(9, [1, 2, 3])]}):
        offers = indicator_offer.find(CALLER, chosen(A, B))
    entry = service._semantic_entry(chosen(A, B), [], offers)["semantic"]
    assert entry["relations"] == {}
    assert entry["indicator_workflows"] == [
        {
            "name": "Report 9",
            "workflow": {"id": 9, "program_id": 40},
            "indicators": 2,
            "in_access": False,
            "covers": "2 of the 2 opportunities chosen",
            "also_reads": "1 opportunities not chosen",
        }
    ]
    assert service._semantic_entry(chosen(A, B), [], []) == {}


def _query(selection, offers=()):
    space = SimpleNamespace(saved=False, selection=selection)
    answer = {"columns": ["n"], "rows": [[1]], "notes": ["read me"]}
    with (
        mock.patch.object(tool, "_caller", return_value=CALLER),
        mock.patch.object(tool, "_from_canopy", return_value=False),
        mock.patch.object(tool, "_space", return_value=space),
        mock.patch.object(service, "query", return_value=dict(answer)),
        connect({("program_id", 40): list(offers)}),
    ):
        return tool.query(None, opportunity_ids=[1], sql="SELECT 1")


def test_a_query_that_skipped_describe_is_told_too():
    out = _query(chosen(A), [workflow(9, [1])])
    assert out["rows"] == [[1]]
    assert out["indicator_workflows"][0]["workflow"] == {"id": 9, "program_id": 40}
    assert out["notes"] == ["read me", indicator_offer.AGENT_NOTE]


@pytest.mark.parametrize("workflow_chosen, reports", [({"id": 9}, [workflow(9, [1])]), (None, [])])
def test_a_query_with_nothing_to_offer_is_unchanged(workflow_chosen, reports):
    out = _query(chosen(A, workflow=workflow_chosen), reports)
    assert out == {"columns": ["n"], "rows": [[1]], "notes": ["read me"]}


@pytest.mark.django_db
def test_the_page_is_refused_an_opportunity_the_person_does_not_hold(client, django_user_model):
    client.force_login(django_user_model.objects.create_user(username="offer", password="x"))
    refused = scope.ScopeError("not_held", "you do not have access to opportunity 1")
    with mock.patch.object(spaces, "generate", side_effect=refused), connect({}) as seen:
        r = client.post(
            "/labs/data/api/indicator-workflows/", {"opportunity_ids": [1]}, content_type="application/json"
        )
    assert (r.status_code, r.json()["error"]) == (403, "not_held")
    assert seen.listed == []
