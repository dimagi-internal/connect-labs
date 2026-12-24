"""One opportunity's own report: how it is registered, graded and laid out.

What the page draws and fetches, its anonymous peers included, is tested by
mounting it (templates/__tests__/kmc_opp_report.test.js).
"""

import re
from pathlib import Path

import pytest

from connect_labs.workflow.templates import TEMPLATE_GROUP_OF, TEMPLATES
from connect_labs.workflow.templates.kmc_opp_report import DEFINITION, TEMPLATE
from connect_labs.workflow.templates.kmc_programme_metrics import SCORECARD_COLUMNS, SCORECARD_GROUPS
from connect_labs.workflow.templates.kmc_programme_metrics import SNAPSHOT_INPUTS as PROGRAMME_SNAPSHOT_INPUTS
from connect_labs.workflow.templates.kmc_programme_metrics import TEMPLATE as PROGRAMME

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"


def test_the_template_is_registered_as_a_saved_runs_report():
    assert TEMPLATES["kmc_opp_report"] is TEMPLATE
    assert TEMPLATE["supports_saved_runs"] is True
    assert TEMPLATE["receives_hand_down"] is True, "the programme report's weeks could not reach it"
    assert DEFINITION["config"]["templateType"] == "kmc_opp_report"


def test_a_saved_run_is_graded_exactly_like_the_programme_reports():
    """A handed-down slice and a run saved here must be the same shape, or the
    page reads the two differently. Same builder, same spec -- a copy, so an
    edit to one is a deliberate edit to both -- with ONE difference: where the case
    list is stored. The programme grades every case and stores none; the
    opportunity report stores its own."""
    import copy

    expected = copy.deepcopy(PROGRAMME_SNAPSHOT_INPUTS)
    assert expected["case_index"]["embed"] is False
    expected["case_index"]["embed"] = True
    assert TEMPLATE["snapshot_inputs"] == expected
    assert TEMPLATE["snapshot_inputs"] is not PROGRAMME_SNAPSHOT_INPUTS
    assert DEFINITION["snapshot_inputs"] is TEMPLATE["snapshot_inputs"]
    assert PROGRAMME["hands_down_to_opportunity_reports"] is True


def test_its_worker_table_uses_the_programmes_scorecard_columns():
    assert DEFINITION["config"]["scorecard_columns"] is SCORECARD_COLUMNS
    assert DEFINITION["config"]["scorecard_groups"] is SCORECARD_GROUPS
    assert sum(g["span"] for g in SCORECARD_GROUPS) == len(SCORECARD_COLUMNS)


@pytest.mark.parametrize("render", ["kmc_programme_metrics_render.js", "kmc_flw_review_render.js"])
def test_the_other_renders_scorecards_are_the_same_column_list(render):
    """The programme report and the worker review still hold their own copies of
    the columns in JS. Until they read them from config too, this keeps the three
    from drifting: same ids, same labels, same order."""
    js = (TEMPLATES_DIR / render).read_text()
    block = js[js.index("var SCORECARD = [") : js.index("];", js.index("var SCORECARD = ["))]
    labels = [
        re.sub(r"\\u([0-9a-f]{4})", lambda m: chr(int(m[1], 16)), label)
        for label in re.findall(r"\blabel: '([^']+)'", block)
    ]
    assert re.findall(r"\bid: '([a-z0-9_]+)'", block) == [c["id"] for c in SCORECARD_COLUMNS]
    assert labels == [c["label"] for c in SCORECARD_COLUMNS]


def test_it_is_a_single_opportunity_page_that_fetches_its_own_data():
    """`multi_opp` is the difference between this and the programme report, and
    the two render flags are what let the page paint before any pipeline stream."""
    assert TEMPLATE["multi_opp"] is False
    assert DEFINITION["config"]["multi_opp"] is False
    assert DEFINITION["config"]["renderWhileLoading"] is True
    assert DEFINITION["config"]["noPipelineStream"] is True


def test_it_shares_the_programme_reports_pipeline_aliases():
    """An instance can be pointed at the programme report's own pipeline records
    (`home_scope`), which only works while both name the same two aliases."""
    assert [s["alias"] for s in TEMPLATE["pipeline_schemas"]] == [s["alias"] for s in PROGRAMME["pipeline_schemas"]]
    for mine, theirs in zip(TEMPLATE["pipeline_schemas"], PROGRAMME["pipeline_schemas"]):
        assert mine["schema"] is theirs["schema"], "the schema must be the programme report's, not a copy"


def test_it_is_placed_in_the_picker():
    assert TEMPLATE_GROUP_OF["kmc_opp_report"] == "reports"
