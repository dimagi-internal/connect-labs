"""KMC Worker Review: the programme drill's second workflow.

The programme page must stop at the worker or become the everything-page; this
is where a worker row opens. These pin its registration, its settings and how the
two are linked; what the page draws and fetches is tested by mounting it
(templates/__tests__/kmc_worker_review.test.js).
"""

from pathlib import Path

from connect_labs.workflow.templates import TEMPLATES
from connect_labs.workflow.templates.kmc_flw_review import DEFINITION, TEMPLATE
from connect_labs.workflow.templates.kmc_programme_metrics import DEFINITION as METRICS_DEFINITION

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"
RENDER = TEMPLATES_DIR / "kmc_flw_review_render.js"


def test_the_template_is_registered_as_a_multi_opp_drill_view():
    assert TEMPLATES["kmc_flw_review"] is TEMPLATE
    assert DEFINITION["config"]["renderWhileLoading"] is True, "the page must not sit behind the pipeline stream"
    assert DEFINITION["config"]["noPipelineStream"] is True, "it fetches one worker's rows, not the whole cohort's"
    assert TEMPLATE["multi_opp"] is True
    assert TEMPLATE["supports_saved_runs"] is False, "a drill view has no moment of completion"
    assert [p["alias"] for p in TEMPLATE["pipeline_schemas"]] == ["children", "visits"]


def test_the_audit_routing_is_the_programme_pages_routing():
    """Two workflows, one hardware map: the review's scale-reader routing is
    derived from the same source as the programme page's."""
    for key in ("scale_agent_by_llo", "scale_unverified_llos", "weight_image_path", "weight_value_path"):
        assert DEFINITION["config"][key] == METRICS_DEFINITION["config"][key], key


def test_the_programme_report_creates_this_workflow_as_its_companion():
    """One "Create" gives the whole drill. The programme template declares this
    one as a companion sharing its two pipelines, with its run minted and both
    sides of the link written — so a report created BY HAND on a real programme
    links from its first render, and the four-call runbook is gone."""
    from connect_labs.workflow.templates.kmc_programme_metrics import TEMPLATE as METRICS_TEMPLATE

    assert METRICS_TEMPLATE["companions"] == [
        {
            "template_key": "kmc_flw_review",
            "config_key": "flw_review",
            "share_pipelines": True,
            "mint_run": True,
            "back_reference": "source_workflow_id",
        }
    ]
    # Written at create time, never a real id in the template: an id here would
    # point every new report at one review workflow in one scope.
    assert METRICS_DEFINITION["config"]["flw_review"] is None
    assert DEFINITION["config"]["source_workflow_id"] is None


def test_the_runner_honours_the_opt_out():
    from pathlib import Path

    runner = (Path(__file__).resolve().parents[2] / "static" / "js" / "workflow-runner.tsx").read_text()
    assert "noPipelineStream" in runner


def _legacy_block(path):
    src = path.read_text()
    start = src.index("  var LEGACY_ID = {")
    end = src.index("  function fromLegacyIds(p) {")
    body_end = src.index("\n  }\n", src.index("    return Object.assign({}, p, {", end)) + 4
    return src[start:end] + src[end:body_end]


def test_it_reads_a_pre_2004_run_through_the_programme_reports_own_translation():
    """This page reads the programme report's SAVED runs, and a run saved before
    the indicator set was unified carries C/N codes. Renders cannot import one
    another, so the translation is a copy -- and two copies that drift would show
    one run's figures under different names on the two pages."""
    programme = RENDER.parent / "kmc_programme_metrics_render.js"
    assert "fromLegacyIds(report.payload" in RENDER.read_text()
    assert _legacy_block(RENDER) == _legacy_block(programme)
