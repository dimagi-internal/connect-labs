"""Reading one round (one Connect opportunity) for the CHC RoofTop WA Picker, as the person asking.

Two reads per opportunity, both through ``AnalysisPipeline`` and its cache:

- **work areas**, Connect's own ``work_areas`` export: slug, ward, LGA, state, group, Connect status,
  centre, boundary and building count. A work area uploaded but never assigned has no case id; it is
  still a square in that round (it just cannot have visits). The raw rows share WA Revisit's
  work-area cache slot (``pipeline_id`` 12971: one opportunity's export is the same rows whoever
  reads it); the computed rows are keyed by this config's own fields, so nothing collides. Always
  re-read, as WA Revisit's geometry read is: a headless read cannot tell a stale cache from a fresh one.
- **visits**, WA Revisit's own visit read (``mopup.core.visits.list_visits``), so the two tools share
  one cached copy; ``refresh`` re-reads it.
"""

from __future__ import annotations

import json


def _parse_json(raw):
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _int(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _work_area_config():
    from connect_labs.labs.analysis.config import (
        AnalysisPipelineConfig,
        CacheStage,
        DataSourceConfig,
        FieldComputation,
    )

    fields = {
        "case_id": "work_area.case_id",
        "slug": "work_area.slug",
        "ward": "work_area.ward",
        "lga": "work_area.case_properties.lga",
        "state": "work_area.case_properties.state",
        "grp": "work_area.work_area_group_name",
        "status": "work_area.status",
        "centroid": "work_area.centroid",
        "boundary": "work_area.boundary",
        "buildings": "work_area.building_count",
    }
    return AnalysisPipelineConfig(
        data_source=DataSourceConfig(type="connect_export", endpoint="work_areas"),
        grouping_key="entity_id",
        # The enum, not the string: see mopup/core/geometry.py for why a bare string returns no rows.
        terminal_stage=CacheStage.VISIT_LEVEL,
        fields=[FieldComputation(name=name, path=path, aggregation="first") for name, path in fields.items()],
        pipeline_id=12971,
    )


def work_area_from_export(c: dict) -> dict:
    """One work area from the export's computed fields, in ``select.build_squares``' shape."""
    centroid = _parse_json(c.get("centroid"))
    lon = lat = None
    try:
        lon, lat = (float(v) for v in centroid["coordinates"][:2])
    except (TypeError, KeyError, ValueError):
        pass
    return {
        "case_id": c.get("case_id") or "",
        "slug": c.get("slug") or "",
        "ward": c.get("ward") or "",
        "lga": c.get("lga") or "",
        "state": c.get("state") or "",
        "group": c.get("grp") or "",
        "status": str(c.get("status") or "").upper(),
        "lon": lon,
        "lat": lat,
        "boundary": _parse_json(c.get("boundary")),
        "buildings": _int(c.get("buildings")),
    }


def fetch_work_areas(opportunity_id: int, *, pipeline) -> list[dict]:
    result = pipeline.stream_analysis_ignore_events(_work_area_config(), opportunity_id, force_refresh=True)
    return [work_area_from_export(row.computed or {}) for row in result.rows]


def fetch_visits(opportunity_id: int, *, pipeline, refresh: bool = False) -> list[dict]:
    from connect_labs.mopup.core.visits import list_visits

    return [
        {"wa_case_id": v["wa_case_id"], "form_name": v["form_name"], "status": v["status"]}
        for v in list_visits(opportunity_id, pipeline=pipeline, force_refresh=refresh)
    ]
