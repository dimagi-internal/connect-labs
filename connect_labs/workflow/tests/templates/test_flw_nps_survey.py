"""The FLW NPS survey report reads the survey bots' saved answers from OCS participant
data, on the bots' own team, with no key in its schema."""

import json

import pytest

from connect_labs.workflow.templates import TEMPLATE_GROUP_OF, get_template
from connect_labs.workflow.templates.flw_nps_survey import RENDER_CODE, RESPONSES_SCHEMA


def test_registered_as_a_report():
    template = get_template("flw_nps_survey")
    assert template is not None
    assert TEMPLATE_GROUP_OF["flw_nps_survey"] == "reports"


def test_the_schema_reads_participant_data_on_the_bots_team_without_a_key():
    source = RESPONSES_SCHEMA["data_source"]
    assert source["type"] == "ocs_sessions"
    assert source["session_detail"] is True
    assert source["ocs_team"]
    assert "api_key" not in source
    paths = {f["name"]: f["path"] for f in RESPONSES_SCHEMA["fields"]}
    for q in range(1, 9):
        assert paths[f"q{q}"] == f"session.participant_data.q{q}"
    assert paths["session_id"] == "session.id"  # the render dedupes sessions read once per opportunity


def test_the_schema_builds_a_pipeline_config():
    from connect_labs.labs.analysis.config import DataSourceConfig

    source = {k: v for k, v in RESPONSES_SCHEMA["data_source"].items()}
    source["experiment_id"] = "bot-1"
    DataSourceConfig(**source)


def test_no_breakdown_below_the_minimum_group():
    # The survey design: never break results into groups smaller than 10 workers.
    assert "minGroupSize" in RENDER_CODE
    assert "MIN_GROUP" in RENDER_CODE


def test_render_code_is_valid_jsx():
    """A syntax error here doesn't fail loudly — Babel transpiles the render
    in the browser, so the whole page just goes blank."""
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    import pytest

    if not shutil.which("npx"):
        pytest.skip("npx unavailable")

    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "render.jsx"
        src.write_text(RENDER_CODE)
        try:
            proc = subprocess.run(
                ["npx", "--yes", "esbuild@0.21.5", "--loader:.jsx=jsx", str(src)],
                capture_output=True,
                text=True,
                timeout=240,
            )
        except (subprocess.TimeoutExpired, OSError):
            pytest.skip("esbuild unavailable (offline)")
    assert proc.returncode == 0, proc.stderr


def test_the_export_schema_reads_a_drive_folder_of_participant_exports():
    """No key: OCS Participants exports in Drive. Their "data.q1" headers can't be
    read by a dotted path, so the schema takes the whole kept row and leaves the
    worker's name out of it."""
    from connect_labs.labs.analysis.config import DataSourceConfig, schema_gdrive_column_problems
    from connect_labs.workflow.templates.flw_nps_survey import EXPORT_SCHEMA

    source = dict(EXPORT_SCHEMA["data_source"], folder_id="folder-1")
    DataSourceConfig(**source)
    assert schema_gdrive_column_problems({**EXPORT_SCHEMA, "data_source": source}) == []
    assert "name" not in source["columns"]
    assert "data.q1" in source["columns"]
    paths = {f["name"]: f["path"] for f in EXPORT_SCHEMA["fields"]}
    assert paths["row"] == "row"
    assert paths["file_name"] == "file.name"


def test_the_render_reads_either_source():
    assert "fromExport" in RENDER_CODE
    assert "file_name" in RENDER_CODE


def test_internal_accounts_are_left_out_by_default():
    from connect_labs.workflow.templates.flw_nps_survey import DEFINITION

    assert DEFINITION["config"]["excludeDomains"] == ["dimagi.com"]
    assert "isInternal" in RENDER_CODE


def test_invited_is_counted_from_connect_by_the_survey_rule():
    """The survey design: invited = delivered on 3+ separate days across the
    program's opportunities, not suspended, with a phone number."""
    from connect_labs.labs.analysis.config import DataSourceConfig
    from connect_labs.workflow.templates.flw_nps_survey import DEFINITION, ELIGIBILITY_SCHEMA

    assert DEFINITION["config"]["minDeliveryDays"] == 3
    DataSourceConfig(**ELIGIBILITY_SCHEMA["data_source"])
    assert ELIGIBILITY_SCHEMA["terminal_stage"] == "aggregated"  # one row per worker per opportunity
    assert set(ELIGIBILITY_SCHEMA["filters"]["status"]) == {"approved", "rejected", "over_limit"}
    assert "connectInvited" in RENDER_CODE


def test_the_export_schema_also_reads_the_bots_chat_export():
    """The Chat export (one row per message, participant data as of that message)
    keeps each session's answers; the message text and the name are left out."""
    from connect_labs.workflow.templates.flw_nps_survey import CHAT_EXPORT_COLUMNS, EXPORT_SCHEMA

    columns = EXPORT_SCHEMA["data_source"]["columns"]
    for column in ("Session ID", "Participant Identifier", "Participant Data", "Message Date"):
        assert column in CHAT_EXPORT_COLUMNS and column in columns
    assert "Message Content" not in columns
    assert "Participant Name" not in columns
    assert "__chat" in RENDER_CODE  # collapsed to one row per session in the render


def test_upload_and_sync_buttons():
    from connect_labs.workflow.templates.flw_nps_survey import DEFINITION

    assert "uploadFolderUrl" in DEFINITION["config"]
    assert "Upload CSV" in RENDER_CODE
    assert "actions.reload" in RENDER_CODE  # Labs re-reads Drive when its files changed
    assert "botName" in DEFINITION["config"]
    assert "How to upload the survey answers" in RENDER_CODE  # the (i) button's steps


def test_review_rules_hold_in_the_render():
    """A failed read is shown, not zero; a mean needs minToReport answers to its own
    question; invited is per survey and leaves internal accounts out."""
    assert "sourceError" in RENDER_CODE and "per_opp" in RENDER_CODE
    assert "hasScore" in RENDER_CODE
    assert "s.eligibilityAlias" in RENDER_CODE and "isInternal(u)" in RENDER_CODE
    assert "rowsFor(s)" in RENDER_CODE  # the round's files are picked before sessions are collapsed


def test_a_live_open_chat_studio_source_needs_no_upload():
    """Rows from an ocs_participants pipeline are named by its fixed file name: the
    report then hides Upload CSV and says the answers are read live."""
    from connect_labs.labs.analysis.backends.sql import ocs_participants

    assert '"ocs-participants-live"' in RENDER_CODE
    assert "ocs-participants-live" in open(ocs_participants.__file__).read()
    assert "liveOnly" in RENDER_CODE and "Read live from Open Chat Studio" in RENDER_CODE
    assert "workers the bot has saved data for" in RENDER_CODE  # no sessions to count live


def test_a_text_start_time_is_read_as_a_date():
    """The bot sometimes writes interview_start_time as text; a round's window needs ISO."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    start = RENDER_CODE.index("  var MONTHS")
    end = RENDER_CODE.index("  // ---- parsing the bot", start)
    script = (
        "function text(v){return v==null?'':String(v).trim();}\n"
        + RENDER_CODE[start:end]
        + "\nconsole.log(JSON.stringify(["
        + "isoDate('2026-12-10T17:55:09Z'),"
        + "isoDate('Thursday, 10 December 2026 16:49:45 UTC'),"
        + "isoDate('December 10, 2026 4:05 PM'),"
        + "isoDate('not a date')]));"
    )
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [
        "2026-12-10T17:55:09Z",
        "2026-12-10T16:49:45Z",
        "2026-12-10T16:05:00Z",
        "not a date",
    ]
    assert "isoDate(out.interview_start_time)" in RENDER_CODE


def test_timeline_and_analysis_tables():
    """Responses by day, the full 0–10 spread, CSAT by NPS group, what moves with the
    score, a language split and blank rates, each held to the same group-size rules."""
    for title in (
        "When responses came in",
        "Full score distribution",
        "Mean CSAT by NPS group",
        "What moves with the NPS score",
        "By language",
        "Who leaves the open questions blank",
    ):
        assert title in RENDER_CODE
    assert "function Timeline(" in RENDER_CODE and "Show as table" in RENDER_CODE
    assert "function pearson(" in RENDER_CODE
    assert "g.n >= MIN_REPORT" in RENDER_CODE and "g.n < MIN_GROUP" in RENDER_CODE
