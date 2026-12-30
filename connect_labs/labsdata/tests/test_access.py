"""What a data space gives (``labsdata/access.py``): its opportunities, and the workflows that read
only those, chosen or not -- and reading a saved space through one of them (``spaces.read_through``)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from connect_labs.labsdata import access, engine, indicator_offer, kept, service, spaces
from connect_labs.labsdata.models import DataSpace
from connect_labs.labsdata.scope import Opportunity, ScopeError
from connect_labs.labsdata.workflow_context import WorkflowNotFound

A, B, C = (Opportunity(id=i, name=f"Opp {i}", llo="") for i in (1, 2, 3))
WF = {"id": 9, "program_id": 40}


def offer(wid, also_reads):
    definitions = {
        "name": f"Report {wid}",
        "workflow": {"id": wid, "program_id": 40},
        "registry_id": wid * 10,
        "indicators": [{"indicator": "C01", "title": "Registered"}],
        "pipelines": [{"alias": "visits", "pipeline_id": wid * 100, "home_scope": {"public": True}}],
    }
    return {
        "id": wid,
        "name": f"Report {wid}",
        "scope": {"program_id": 40},
        "covers": [1, 2],
        "chosen": 2,
        "also_reads": also_reads,
        "indicators": 1,
        "definitions": definitions,
    }


def opened(*opps, pk=None, selection=None, **kw):
    row = DataSpace(id=pk, name="", opportunity_ids=[o.id for o in opps], program_ids=[], workflow={})
    return spaces.OpenSpace(space=row, selection=selection or spaces.Selection(opportunities=list(opps)), **kw)


def through_selection(*opps):
    return spaces.Selection(
        opportunities=list(opps), workflow={"id": 9, "name": "Report 9", "scope": {"program_id": 40}}
    )


@pytest.mark.parametrize(
    "ids, inside", [([1], True), ([1, 2], True), (["2"], True), ([1, 2, 3], False), ([3], False), ([], False)]
)
def test_the_rule_is_the_opportunities(ids, inside):
    assert access.Access(opportunity_ids=(1, 2)).allows(ids) is inside


def test_a_workflow_is_given_only_when_it_reads_nothing_else():
    with mock.patch.object(indicator_offer, "find", return_value=[offer(9, 0), offer(8, 1)]):
        got = access.of("caller", opened(A, B))
    assert [(w["name"], w["chosen"]) for w in got.workflows] == [("Report 9", False)]
    # The other one is named, and none of its definitions are inside.
    assert got.registry_ids == {90} and got.pipeline_ids == {900}
    assert got.scopes == {("opportunity_id", 1), ("opportunity_id", 2), ("program_id", 40)}
    told = got.as_dict()
    assert told["opportunities"] == [1, 2]
    assert [(o["name"], o["in_access"]) for o in told["needs_choosing"]] == [("Report 8", False)]


def test_a_chosen_workflow_is_the_spaces_own():
    chosen = opened(A, B, selection=through_selection(A, B))
    got = access.of("caller", chosen)
    assert [(w["workflow"], w["chosen"]) for w in got.workflows] == [(WF, True)]


def read_through(space, selection=None, error=None):
    generated = SimpleNamespace(selection=selection, requested={"workflow": WF})
    with mock.patch.object(spaces, "generate", return_value=generated, side_effect=error):
        return spaces.read_through("caller", space, WF)


def test_a_saved_space_is_read_through_a_workflow_inside_it():
    space = opened(A, B, pk=7)
    got = read_through(space, through_selection(A))
    assert (got.id, got.selection.ids, got.through) == (7, [1], WF)
    assert space.through is None and space.selection.ids == [1, 2]
    assert [w["chosen"] for w in access.of("caller", got).workflows] == [False]
    assert access.of("caller", got).opportunity_ids == (1, 2)


def test_a_space_is_never_widened_by_a_workflow():
    space = opened(A, B, pk=7)
    with pytest.raises(spaces.OutsideSpace):
        read_through(space, through_selection(A, B, C))
    for unreadable in (WorkflowNotFound("no"), ScopeError("not_held", "no"), ScopeError("bad_scope", "no")):
        with pytest.raises(spaces.OutsideSpace):
            read_through(space, error=unreadable)
    # Not knowing what the person holds is not the same as the workflow being outside.
    with pytest.raises(ScopeError) as unknown:
        read_through(space, error=ScopeError("scopes_unavailable", "later"))
    assert unknown.value.code == "scopes_unavailable"


def test_the_spaces_tables_are_not_read_beside_a_workflow_it_does_not_name():
    # A kept table holds rows of every opportunity of the space; the call may be cleared for some only.
    space = opened(A, B, pk=7)
    with mock.patch.object(kept, "relations", return_value=["t_households"]):
        assert service._kept(space) == ["t_households"]
        assert service._kept(read_through(space, through_selection(A))) == []
    with pytest.raises(engine.QueryError, match="t_households") as refused:
        service.validate_selected("SELECT * FROM t_households", read_through(space, through_selection(A)))
    assert refused.value.code == "table_not_with_workflow"


def test_a_result_read_through_a_workflow_opens_on_that_workflow():
    space = opened(A, B, pk=7)
    assert "/labs/data/space/7/" in service.open_on_page_url(space, "SELECT 1")
    url = service.open_on_page_url(read_through(space, through_selection(A, B)), "SELECT 1")
    assert "/space/" not in url and "workflow=9%3Aprogram%3A40" in url
