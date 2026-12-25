"""A microplans program can be labs-only (synthetic): its plans live in the labs
DB, not production Connect.

A labs-only program is a synthetic opportunity surfaced in ``user_programs`` by
``labs.context._merge_labs_only_opps`` as a program id in the reserved range
(``>= LABS_ONLY_OPP_ID_FLOOR`` / 10_000; = the backing opp's id, or a shared
``SyntheticOpportunity.program_id``). ``ProgramPlanDataAccess`` recognises it via
``is_labs_only_opportunity_id`` and carries the backing synthetic opp, so the
LabsRecord API client short-circuits to the local backend — no prod round-trip, no
membership check. Real programs (PKs below the floor) are untouched.
"""

from __future__ import annotations

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.labs.synthetic.models import LabsLocalRecord, SyntheticOpportunity
from connect_labs.microplans.core.data_access import TYPE_PLAN, ProgramPlanDataAccess

_HULLS = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[8.0, 9.0], [8.1, 9.0], [8.1, 9.1], [8.0, 9.1], [8.0, 9.0]]],
            },
            "properties": {
                "cluster": "C0",
                "building_count": 10,
                "expected_visit_count": 10,
            },
        }
    ],
}
_EMPTY = {"type": "FeatureCollection", "features": []}


@built_once
def synthetic_program(db):
    opp = SyntheticOpportunity.objects.create(
        opportunity_id=10_007,
        label="Study Design",
        program_name="Study Design Synthetic",
        gdrive_folder_id="f",
        labs_only=True,
    )
    return opp


@pytest.mark.django_db
def test_labs_only_program_id_carries_backing_synthetic_opp(synthetic_program):
    da = ProgramPlanDataAccess(10_007, access_token="labs-local")
    # The DA auto-resolved the backing synthetic opp so the client short-circuits local.
    assert da.opportunity_id == 10_007
    assert da.program_id == 10_007


def test_labs_only_program_id_is_url_routable():
    """A labs-only program id (reserved >= 10_000 range, positive) must route and
    reverse so its workspace/group pages are reachable in the UI."""
    from django.urls import resolve, reverse

    m = resolve("/microplans/program/10007/")
    assert m.view_name == "microplans:program_workspace"
    assert m.kwargs["program_id"] == 10_007
    # Nested (program + group) and reverse (the {% url %} path templates use).
    assert resolve("/microplans/program/10007/group/55/manage/").kwargs == {"program_id": 10_007, "group_id": 55}
    assert reverse("microplans:program_workspace", args=[10_007]) == "/microplans/program/10007/"


@pytest.mark.django_db
def test_plan_round_trips_through_the_labs_db_not_production(synthetic_program):
    da = ProgramPlanDataAccess(10_007, access_token="labs-local")
    plan = da.create_plan(region="Attakar", name="Attakar", mode="coverage", pins=_EMPTY, hulls=_HULLS)

    # Stored as a local record scoped to the labs-only program id + backing opp...
    row = LabsLocalRecord.objects.get(id=plan.id)
    assert row.type == TYPE_PLAN
    assert row.opportunity_id == 10_007
    assert row.program_id == 10_007
    assert row.experiment == "10007"
    # ...and it reads back through the same labs-local path (no prod call).
    assert [p.id for p in da.list_plans()] == [plan.id]
    assert da.get_plan(plan.id).data["region"] == "Attakar"


@pytest.mark.django_db
def test_unregistered_reserved_id_does_not_short_circuit():
    # A reserved-range id with no registered labs-only synthetic opp behind it must
    # NOT be treated as labs-local (no opportunity carried → normal production path).
    da = ProgramPlanDataAccess(99_999, access_token="labs-local")
    assert da.opportunity_id is None


@pytest.mark.django_db
def test_real_program_id_below_floor_is_untouched(synthetic_program):
    da = ProgramPlanDataAccess(133, access_token="labs-local")
    assert da.opportunity_id is None  # real program (< 10_000) → production path, no opp carried
