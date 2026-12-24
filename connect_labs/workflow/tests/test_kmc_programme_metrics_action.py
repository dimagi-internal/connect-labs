"""KMC programme-metrics dashboard: the drill has to END somewhere.

The dashboard already drilled programme -> LLO -> opportunity -> FLW -> case. What
it could not do was ACT on what the drill found: a worker reading red had to be
carried by hand into a separate workflow. These pin the settings behind that
action; the action itself, and the rest of the page, is tested by mounting it
(templates/__tests__/kmc_programme_report.test.js).
"""

import re
from pathlib import Path

from connect_labs.workflow.templates.kmc_image_audit import AGENT_FOR_SCALE, OPP_META
from connect_labs.workflow.templates.kmc_programme_metrics import (
    DEFINITION,
    SCALE_AGENT_BY_LLO,
    SNAPSHOT_INPUTS,
    UNVERIFIED_SCALE_LLOS,
)

RENDER = Path(__file__).resolve().parents[1] / "templates" / "kmc_programme_metrics_render.js"


def test_config_carries_the_routing_the_render_needs():
    cfg = DEFINITION["config"]
    assert cfg["audit_enabled"] is True
    assert cfg["weight_image_path"] == "anthropometric/upload_weight_image"
    assert cfg["scale_agent_by_llo"], "the render cannot route a reviewer without this"


# ── the hardware map has ONE home ────────────────────────────────────────────


def test_scale_routing_is_derived_from_opp_meta_not_restated():
    """kmc_image_audit's OPP_META is the hardware map. This dashboard runs on the
    SYNTHETIC clones, whose ids are not the source ids OPP_META is keyed by, so the
    routing is collapsed onto LLO here - derived, so a corrected scale type or a new
    opportunity follows automatically instead of drifting."""
    expected = {}
    for meta in OPP_META.values():
        llo, agent = meta.get("llo"), AGENT_FOR_SCALE.get(meta.get("scale"))
        if llo and agent:
            expected.setdefault(llo, agent)
    assert SCALE_AGENT_BY_LLO == expected


def test_pipn_reads_digital_and_the_dial_llos_read_dial():
    """The deciding constraint of the whole audit design: PIPN uses digital scales
    and EHA/BERI/NAMA use analog dials, and both appear inside one programme."""
    assert SCALE_AGENT_BY_LLO["PIPN"] == "scale_validation"
    for llo in ("NAMA", "EHA", "BERI"):
        assert SCALE_AGENT_BY_LLO[llo] == "scale_dial_read", llo


def test_unconfirmed_hardware_is_surfaced_rather_than_read_as_settled():
    """OPP_META flags GHI-KE and Kikapu as UNCONFIRMED, provisionally digital. That
    has to reach the UI, or a green verdict on their photos reads as settled."""
    assert {"GHI", "Kikapu"} <= UNVERIFIED_SCALE_LLOS
    assert "scale_unverified_llos" in DEFINITION["config"]


def test_an_llo_running_both_hardware_types_is_marked_unverified():
    """Routing by LLO is only sound while an LLO's hardware is consistent. If one
    ever runs both, picking either reader silently mis-reads half its photos - so
    the collapse records the conflict instead of resolving it."""
    from connect_labs.workflow.templates.kmc_programme_metrics import _scale_agent_by_llo

    real_by_llo, real_conflicts = _scale_agent_by_llo()
    assert isinstance(real_conflicts, set)
    # No conflict today; the guard is that one would be caught, not silently lost.
    assert real_conflicts <= UNVERIFIED_SCALE_LLOS


# ── runs saved before the indicator set was unified (#2004) ─────────────────


def test_a_pre_2004_run_keeps_only_the_indicators_whose_definition_did_not_change():
    """A completed run is write-protected, so an old run is translated on read.
    Carrying a code across is a claim that the number means the same thing under
    its new name -- true for every scorecard (N) id and for the four workbook ids
    that were the scorecard's rule under another name, false for the rest (a
    one-visit "started", a flat growth band). Mapping one of those would chart a
    retired definition on today's axis without a word."""
    src = RENDER.read_text()
    block = src[src.index("  var LEGACY_ID = {") : src.index("  var LEGACY_CODE")]
    mapped = dict(re.findall(r"([CN]\d\d): '([a-z0-9_]+)'", block))
    assert {k for k in mapped if k.startswith("N")} == {f"N{i:02d}" for i in range(1, 16)}
    assert {k for k in mapped if k.startswith("C")} == {"C01", "C05", "C28", "C31"}


def test_an_enrolment_target_is_never_a_template_default():
    """A number here would show one programme's commitment on every KMC report."""
    assert "enrollment_targets" not in DEFINITION["config"]


def test_the_snapshot_carries_registrations_by_day():
    """What the "this month, day by day" chart is drawn from."""
    assert SNAPSHOT_INPUTS["daily"] == {"flag": "registered"}
    assert SNAPSHOT_INPUTS["case_index"]["fields"]["registered"] == "registered"
