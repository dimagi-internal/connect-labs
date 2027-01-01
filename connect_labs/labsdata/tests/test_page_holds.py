"""Holding a page's agent to the page: the rules, page by page (``labsdata/page_holds.py``).

The end-to-end path (page -> mint -> /o/token/ -> MCP) is ``mcp/tests/test_page_holds_end_to_end.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from connect_labs.labsdata import access, page_holds, workflow_context
from connect_labs.labsdata.models import PageHold

RUN_PAGE = "labs:workflow:run:data"


def _opened(ids, *, space_id=None, workflow=None):
    """The space a data call resolved (``spaces.from_request``), as far as the hold reads it."""
    return SimpleNamespace(
        saved=space_id is not None,
        id=space_id,
        space=SimpleNamespace(workflow=workflow or {}),
        selection=SimpleNamespace(ids=list(ids), workflow={"id": workflow["id"]} if workflow else None),
    )


def _held(**hold):
    return mock.patch.object(page_holds, "current", return_value=PageHold(page_key=RUN_PAGE, **hold))


def test_a_persons_own_mcp_use_is_not_held():
    # No delegated token: no page, so nothing to hold to -- whatever is read.
    with mock.patch.object(page_holds, "current", return_value=None):
        page_holds.hold_to_page(_opened([1, 2, 3]))
        page_holds.hold_workflow(99)


def test_a_delegated_call_with_no_recorded_page_is_refused():
    with mock.patch.object(page_holds, "current", return_value=page_holds._NO_HOLD):
        with pytest.raises(page_holds.OutsidePage) as e:
            page_holds.hold_to_page(_opened([1]))
    assert e.value.code == "outside_page" and "did not record" in e.value.message


def test_a_run_page_reads_its_workflows_opportunities_and_pipelines():
    wf = {"id": 9027, "program_id": 10121}
    with _held(workflow=wf, opportunity_ids=[10122, 10123]):
        page_holds.hold_to_page(_opened([10122, 10123], workflow=wf))
        page_holds.hold_to_page(_opened([10123]))
        page_holds.hold_workflow(9027)


def test_a_run_page_refuses_another_programme_the_visitor_holds():
    with _held(workflow={"id": 9027, "program_id": 10121}, opportunity_ids=[10122, 10123]):
        with pytest.raises(page_holds.OutsidePage) as e:
            page_holds.hold_to_page(_opened([10122, 10061]))
    assert e.value.outside == [10061]
    assert e.value.as_dict()["reason"] == "outside_page"
    assert "10061" in e.value.message and "/labs/data/" in e.value.message
    assert e.value.page["workflow"]["id"] == 9027


def test_a_run_page_refuses_another_workflows_pipelines_and_definition():
    other = {"id": 9029, "program_id": 10121}
    with _held(workflow={"id": 9027, "program_id": 10121}, opportunity_ids=[10122, 10123]):
        # The same opportunities, through another workflow's pipelines: not this page's.
        with pytest.raises(page_holds.OutsidePage, match="9029"):
            page_holds.hold_to_page(_opened([10122, 10123], workflow=other))
        with pytest.raises(page_holds.OutsidePage, match="9029"):
            page_holds.hold_workflow(9029)


def test_a_space_page_reads_that_space_only():
    with _held(space_id=7, opportunity_ids=[10132]):
        page_holds.hold_to_page(_opened([10132], space_id=7))
        with pytest.raises(page_holds.OutsidePage, match="space_id"):
            page_holds.hold_to_page(_opened([10132], space_id=8))
        with pytest.raises(page_holds.OutsidePage):
            page_holds.hold_to_page(_opened([10132]))
        # A space with no workflow has no workflow context to read.
        with pytest.raises(page_holds.OutsidePage, match="no workflow"):
            page_holds.hold_workflow(9027)


def test_the_data_page_says_to_widen_the_selection_on_the_page():
    hold = PageHold(page_key=page_holds.DATA_PAGE, opportunity_ids=[1])
    with mock.patch.object(page_holds, "current", return_value=hold):
        with pytest.raises(page_holds.OutsidePage) as e:
            page_holds.hold_to_page(_opened([1, 2]))
    assert "add it to the selection on the Data page" in e.value.message


def test_an_empty_data_page_reads_nothing():
    hold = PageHold(page_key=page_holds.DATA_PAGE, opportunity_ids=[])
    with mock.patch.object(page_holds, "current", return_value=hold):
        with pytest.raises(page_holds.OutsidePage):
            page_holds.hold_to_page(_opened([1]))


def test_for_selection_holds_the_programs_opportunities_the_person_holds():
    held = {
        1: SimpleNamespace(id=1, program_id=10),
        2: SimpleNamespace(id=2, program_id=10),
        3: SimpleNamespace(id=3, program_id=11),
    }
    holds = page_holds.for_selection({"workflow": None, "opportunity_ids": [3, 99], "program_ids": [10]}, held)
    assert holds.opportunity_ids == (1, 2, 3)  # 99 is not held: not on the page
    wf = page_holds.for_selection(
        {"workflow": {"id": 5, "program_id": 10}, "opportunity_ids": [], "program_ids": []}, held
    )
    assert wf.workflow == {"id": 5, "program_id": 10} and wf.opportunity_ids is None


def test_the_signed_selection_is_bound_to_its_page_token_and_person():
    holds = page_holds.Holds(workflow={"id": 9027, "program_id": 10121}, opportunity_ids=(10122,))
    signed = page_holds.sign(holds, "page-token-a", 5)
    assert page_holds._unsign(signed, "page-token-a", 5) == holds
    assert page_holds._unsign(signed, "page-token-b", 5) is None
    assert page_holds._unsign(signed, "page-token-a", 6) is None
    assert page_holds._unsign(signed[:-2] + "xx", "page-token-a", 5) is None


def _run_hold(**workflow):
    return PageHold(page_key=RUN_PAGE, workflow={"id": 9027, "program_id": 10121, "run_id": 10021, **workflow})


def test_run_tools_off_a_page_are_not_held():
    with mock.patch.object(page_holds, "current", return_value=None):
        assert page_holds.run_denial("workflow_run_context", {"run_id": 1}) is None


def test_run_tools_with_no_recorded_page_are_refused():
    with mock.patch.object(page_holds, "current", return_value=page_holds._NO_HOLD):
        assert page_holds.run_denial("workflow_run_indicators", {"run_id": 10021}).code == "outside_page"


def test_run_tools_reach_the_pages_run_only():
    with mock.patch.object(page_holds, "current", return_value=_run_hold()):
        assert page_holds.run_denial("workflow_run_context", {"run_id": 10021, "program_id": 10121}) is None
        assert page_holds.run_denial("workflow_run_context", {"run_id": "10021"}) is None
        other = page_holds.run_denial("workflow_run_action", {"run_id": 10022, "action": "a", "arguments": {}})
        assert other is not None and "10022" in other.message and "/labs/data/" in other.message
        assert page_holds.run_denial("workflow_run_cases", {"run_id": 10021, "opportunity_id": 5}) is not None
        # Tools that take no run are not this check's.
        assert page_holds.run_denial("data_query", {"opportunity_ids": [1]}) is None


def test_a_drill_down_inside_the_run_is_not_a_second_scope():
    """`workflow_run_cases`'s `opportunity_ids` narrows the page's own run; the tool
    itself refuses an id outside the run (mcp/tests/test_workflow_run_cases_tool.py)."""
    with mock.patch.object(page_holds, "current", return_value=_run_hold()):
        drilled = {"run_id": 10021, "program_id": 10121, "opportunity_ids": [10131]}
        assert page_holds.run_denial("workflow_run_cases", drilled) is None
        assert page_holds.run_denial("workflow_run_cases", {**drilled, "program_id": 999}) is not None


def test_a_page_without_a_run_reaches_no_run():
    # A Data page or space hold (its grant has no run scopes anyway): fail closed.
    hold = PageHold(page_key=page_holds.DATA_PAGE, opportunity_ids=[1])
    with mock.patch.object(page_holds, "current", return_value=hold):
        assert page_holds.run_denial("workflow_run_context", {"run_id": 10021}) is not None


def test_proposed_edits_change_only_the_pages_workflow_and_its_pipelines():
    with mock.patch.object(page_holds, "current", return_value=_run_hold(pipeline_ids=[19776, 19777])):

        def propose(tool, **arguments):
            return page_holds.run_denial("workflow_edit_propose", {"tool": tool, "arguments": arguments})

        assert propose("workflow_update_definition", workflow_id=9027, definition={}) is None
        assert propose("workflow_update_definition", workflow_id=9029, definition={}) is not None
        assert propose("workflow_patch_render_code", workflow_id=9029) is not None
        assert propose("pipeline_update_schema", pipeline_id=19776, schema={}) is None
        assert propose("pipeline_update_schema", pipeline_id=555, schema={}) is not None


def test_for_workflow_records_the_run_and_its_pipelines():
    holds = page_holds.for_workflow(9027, {"program_id": 10121}, [10122], run_id=10021, pipeline_ids=[19777, 19776])
    assert holds.workflow == {"id": 9027, "program_id": 10121, "run_id": 10021, "pipeline_ids": [19776, 19777]}
    signed = page_holds.sign(holds, "tok", 1)
    assert page_holds._unsign(signed, "tok", 1).workflow["run_id"] == 10021


# ---- definitions: a page's agent reads and edits only the page's own ----------------------


def _definitions(**kw):
    """What the page's workflow reads, as ``page_definitions`` would find it, read as the person."""
    defaults = dict(
        workflow_id=9027,
        workflow_scope=(("program_id", 10121),),
        pipeline_ids=frozenset({19776, 19777}),
        registry_ids=frozenset({25526}),
        scopes=frozenset({("program_id", 10121), ("opportunity_id", 10122)}),
    )
    return mock.patch.object(
        page_holds, "page_definitions", return_value=page_holds.PageDefinitions(**{**defaults, **kw})
    )


def test_definition_reads_off_a_page_are_not_held():
    with mock.patch.object(page_holds, "current", return_value=None):
        assert page_holds.run_denial("workflow_get", {"workflow_id": 1, "program_id": 2}) is None
        assert page_holds.run_denial("semantic_registry_get", {"registry_id": 1}) is None
        assert page_holds.allowed_registry_ids(user=None) is None


def test_definition_reads_with_no_recorded_page_are_refused():
    with mock.patch.object(page_holds, "current", return_value=page_holds._NO_HOLD):
        assert page_holds.run_denial("pipeline_get", {"pipeline_id": 1, "program_id": 2}).code == "outside_page"
        assert page_holds.allowed_registry_ids(user=None) == frozenset()


def test_definition_reads_reach_only_the_pages_workflow_pipelines_and_registry():
    with mock.patch.object(page_holds, "current", return_value=_run_hold()), _definitions():

        def denied(tool, **arguments):
            return page_holds.run_denial(tool, arguments, user=object())

        assert denied("workflow_get", workflow_id=9027, program_id=10121) is None
        assert denied("workflow_get", workflow_id=9029, program_id=10121) is not None
        # Its own workflow, read in another scope, is outside too.
        assert denied("workflow_get", workflow_id=9027, program_id=10061) is not None
        assert denied("pipeline_get", pipeline_id=19776, program_id=10121) is None
        assert denied("pipeline_sql", pipeline_id=19777, opportunity_id=10122) is None
        assert denied("pipeline_sql", pipeline_id=555, program_id=10121) is not None
        assert denied("semantic_registry_get", registry_id=25526) is None
        assert denied("semantic_registry_explain", registry_id=25526, program_id=10121) is None
        refused = denied("semantic_registry_get", registry_id=1)
        assert refused is not None and "Data page" in refused.message
        assert denied("semantic_registry_list", organization_id=7) is not None
        assert denied("semantic_registry_list", program_id=10121) is None


def test_the_registry_list_under_a_page_is_the_pages_registries():
    with mock.patch.object(page_holds, "current", return_value=_run_hold()), _definitions():
        assert page_holds.allowed_registry_ids(user=object()) == frozenset({25526})


def test_proposed_definition_edits_stay_with_the_pages_workflow():
    with mock.patch.object(page_holds, "current", return_value=_run_hold(pipeline_ids=[19776])), _definitions():

        def propose(tool, **arguments):
            return page_holds.run_denial(
                "workflow_edit_propose", {"tool": tool, "arguments": arguments}, user=object()
            )

        # New pipelines and registries: only where the page's workflow lives, never shared.
        assert propose("pipeline_create", name="n", schema={}, program_id=10121) is None
        assert propose("pipeline_create", name="n", schema={}, program_id=10061) is not None
        assert propose("pipeline_create", name="n", schema={}, opportunity_id=10122) is not None
        assert propose("semantic_registry_create", seed_from="kmc", program_id=10121) is None
        assert propose("semantic_registry_create", seed_from="kmc", organization_id=3) is not None
        assert propose("semantic_registry_create", seed_from="kmc", program_id=10121, is_shared=True) is not None
        # A registry edit: only the registry the page's workflow computes from.
        assert propose("semantic_registry_update", registry_id=25526, program_id=10121) is None
        assert propose("semantic_registry_update", registry_id=1, program_id=10121) is not None
        assert propose("semantic_registry_set_indicator_meta", registry_id=25526, patches={}) is None
        assert propose("semantic_registry_set_indicator_meta", registry_id=99, patches={}) is not None
        assert propose("semantic_registry_set_indicator_meta", registry_id=25526, patches={}, organization_id=3)


def test_a_page_with_no_workflow_proposes_no_definition_edit():
    hold = PageHold(page_key=page_holds.DATA_PAGE, opportunity_ids=[1])
    with mock.patch.object(page_holds, "current", return_value=hold):
        refused = page_holds.run_denial(
            "workflow_edit_propose", {"tool": "semantic_registry_create", "arguments": {"program_id": 1}}
        )
        assert refused is not None and "shows no workflow" in refused.message


def test_page_definitions_reads_the_workflow_as_the_person():
    definition = SimpleNamespace(
        data={
            "pipeline_sources": [
                {"pipeline_id": 19776},
                {"pipeline_id": 30001, "home_scope": {"opportunity_id": 962}},
            ],
            "registry_source": {"registry_id": 25526, "organization_id": 4},
        }
    )
    hold = _run_hold()
    with (
        mock.patch.object(page_holds, "_read_definition", return_value=definition) as read,
        mock.patch.object(page_holds, "_covering_registries", return_value={777}),
    ):
        defs = page_holds.page_definitions(hold, user="person", registries=True)
    read.assert_called_once_with("person", 9027, {"program_id": 10121})
    assert defs.workflow_id == 9027 and defs.pipeline_ids == {19776, 30001}
    assert defs.registry_ids == {25526, 777}
    assert {("program_id", 10121), ("opportunity_id", 962), ("organization_id", 4)} <= defs.scopes


# --- a page that is a data space: held to the space's access, chosen workflow or not ----------

WF = {"id": 9, "program_id": 40}
SPACE_PAGES = [{"page_key": page_holds.DATA_PAGE}, {"page_key": "labsdata:space", "space_id": 7}]


def _space_page(**page):
    hold = PageHold(**{"opportunity_ids": [1, 2], **page})
    return mock.patch.object(page_holds, "current", return_value=hold)


@pytest.mark.parametrize("page", SPACE_PAGES)
def test_a_workflow_not_chosen_is_read_when_it_reads_only_the_pages_opportunities(page):
    sid = page.get("space_id")
    with _space_page(**page):
        page_holds.hold_to_page(_opened([1, 2], space_id=sid, workflow=WF))
        page_holds.hold_to_page(_opened([2], space_id=sid, workflow=WF))
        with pytest.raises(page_holds.OutsidePage, match="Workflow 9 also reads opportunity 3") as e:
            page_holds.hold_to_page(_opened([1, 2, 3], space_id=sid, workflow=WF))
    assert e.value.outside == [3]


def test_another_workflow_on_a_page_that_chose_one_is_judged_by_what_it_reads():
    chosen = {"id": 5, "program_id": 40}
    with (
        _space_page(page_key=page_holds.DATA_PAGE, workflow=chosen, opportunity_ids=None),
        mock.patch.object(page_holds, "_workflow_opportunities", return_value=[1, 2]),
    ):
        page_holds.hold_to_page(_opened([1, 2, 3], workflow=chosen))  # its own: whatever it reads now
        page_holds.hold_to_page(_opened([1], workflow=WF))
        with pytest.raises(page_holds.OutsidePage):
            page_holds.hold_to_page(_opened([1, 3], workflow=WF))


def test_a_page_showing_nothing_gives_no_workflow_either():
    with _space_page(page_key=page_holds.DATA_PAGE, opportunity_ids=[]):
        with pytest.raises(page_holds.OutsidePage):
            page_holds.hold_to_page(_opened([1], workflow=WF))


def test_a_workflows_recipe_is_held_by_what_the_workflow_reads():
    reads = {9: [1, 2], 10: [1, 3], 11: []}

    def read(caller, wid, *, opportunity_id, program_id):
        if wid not in reads:
            raise workflow_context.WorkflowNotFound("no")
        return None, "t", {"program_id": program_id}, reads[wid]

    ask = {"caller": "person", "program_id": 40}
    with mock.patch.object(workflow_context, "read_workflow", side_effect=read):
        with _space_page(page_key=page_holds.DATA_PAGE):
            page_holds.hold_workflow(9, **ask)
            for wid in (10, 11, 12):  # reads more; reads nothing; cannot be read
                with pytest.raises(page_holds.OutsidePage):
                    page_holds.hold_workflow(wid, **ask)
        # A run page is its workflow's alone, however alike another one is.
        with _held(workflow={"id": 5, "program_id": 40}, opportunity_ids=[1, 2]):
            with pytest.raises(page_holds.OutsidePage, match="not this page's"):
                page_holds.hold_workflow(9, **ask)


INSIDE = access.Access(
    opportunity_ids=(1, 2),
    workflows=(
        {
            "workflow": WF,
            "registry_id": 55,
            "indicators": [],
            "pipelines": [{"alias": "visits", "pipeline_id": 70, "home_scope": {"opportunity_id": 962}}],
        },
    ),
)


def test_a_data_page_reads_the_definitions_of_the_workflows_its_space_gives():
    def denied(tool, **arguments):
        return page_holds.run_denial(tool, arguments, user="person")

    with (
        _space_page(page_key=page_holds.DATA_PAGE),
        mock.patch.object(page_holds, "space_access", return_value=INSIDE),
        mock.patch.object(page_holds, "_covering_registries", return_value=set()),
    ):
        assert denied("semantic_registry_explain", registry_id=55, program_id=40) is None
        assert denied("semantic_registry_list", program_id=40) is None
        assert denied("pipeline_sql", pipeline_id=70, opportunity_id=962) is None
        assert page_holds.allowed_registry_ids("person") == {55}
        assert denied("semantic_registry_get", registry_id=56) is not None
        assert denied("semantic_registry_get", registry_id=55, program_id=41) is not None
        assert denied("pipeline_get", pipeline_id=71, program_id=40) is not None
        # Reading is all it gives: no edit reaches a workflow the person has not opened.
        edit = {"tool": "semantic_registry_update", "arguments": {"registry_id": 55, "program_id": 40}}
        assert page_holds.run_denial("workflow_edit_propose", edit, user="person") is not None


def test_a_space_whose_access_cannot_be_read_gives_nothing_more():
    from connect_labs.labsdata import spaces

    with (
        _space_page(page_key=page_holds.DATA_PAGE),
        mock.patch.object(page_holds, "_caller_for", return_value="caller"),
        mock.patch.object(page_holds, "_covering_registries", return_value=set()),
        mock.patch.object(spaces, "generate", side_effect=RuntimeError("down")),
    ):
        assert page_holds.run_denial("semantic_registry_get", {"registry_id": 55}, user="person") is not None
        assert page_holds.allowed_registry_ids("person") == frozenset()


# --- the person's own change to the plain Data page's selection -------------------------


@pytest.fixture
def data_page(db, django_user_model):
    """``tell(ids, seq)``: this person's Data page reports a selection; ``held()``: what is held."""
    user = django_user_model.objects.create(username="page-person", email="p@example.invalid")
    signed = page_holds.sign(page_holds.Holds(opportunity_ids=(1,)), "token", user.pk)
    tokens = SimpleNamespace(read=lambda token, pk: SimpleNamespace(key=page_holds.DATA_PAGE))

    def tell(ids, **seq):
        with mock.patch("canopy_sdk.django.conf.page_tokens", return_value=tokens):
            return page_holds.update_from_page(user, "token", signed, ids, **seq)

    return SimpleNamespace(tell=tell, held=lambda: PageHold.objects.get(user=user).opportunity_ids)


def test_an_older_selection_never_replaces_a_newer_one(data_page):
    data_page.tell([1, 2], seq=5)
    data_page.tell([1], seq=7)
    for late in (6, 7):
        with pytest.raises(page_holds.OlderSelection):
            data_page.tell([1, 2], seq=late)
    assert data_page.held() == [1]
    data_page.tell([], seq=8)
    assert data_page.held() == []


def test_a_page_that_sends_no_number_still_changes_its_selection_but_not_a_numbered_one(data_page):
    data_page.tell([1, 2])
    data_page.tell([1])
    assert data_page.held() == [1]
    data_page.tell([2], seq=3)
    with pytest.raises(page_holds.OlderSelection):
        data_page.tell([1, 2])
    assert data_page.held() == [2]
