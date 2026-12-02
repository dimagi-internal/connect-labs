"""A followed report that lives in another scope (KC Pulse moved to program 46) is read there."""

from types import SimpleNamespace

import pytest

from connect_labs.audit_reviews import service
from connect_labs.audit_reviews.tests.test_service import CASES, FakeDao, kc_state, source_for

CASE = CASES["go_live_first_run"]


def _dao(**scope):
    return SimpleNamespace(opportunity_id=scope.get("opportunity_id"), program_id=scope.get("program_id"))


def test_no_source_scope_reads_with_the_audit_workflows_own_access():
    assert service.source_scope({}, _dao(opportunity_id=1487)) is None
    # Naming its own opportunity (as 30017 always has) changes nothing.
    assert service.source_scope({"audit_source_opportunity_id": 1487}, _dao(opportunity_id=1487)) is None


def test_a_program_owned_report_is_read_in_its_program():
    cfg = {"audit_source_program_id": 46, "audit_source_opportunity_id": 1487}
    assert service.source_scope(cfg, _dao(opportunity_id=1487)) == {"program_id": 46}
    assert service.source_scope(cfg, _dao(program_id=46)) is None


def test_a_report_in_another_opportunity_is_read_there():
    assert service.source_scope({"audit_source_opportunity_id": 7}, _dao(opportunity_id=1487)) == {"opportunity_id": 7}


@pytest.mark.django_db
def test_sync_lists_the_report_runs_in_its_own_scope_as_the_same_person(monkeypatch):
    monkeypatch.setattr(service, "read_run_state", lambda run: kc_state(run.kc, CASE["D"]["metrics"]))
    made = []

    class ProgramDao(FakeDao):
        def __init__(self, **kwargs):
            super().__init__(CASE)
            made.append(kwargs)
            self.closed = False

        def close(self):
            self.closed = True
            made.append("closed")

    monkeypatch.setattr("connect_labs.workflow.data_access.WorkflowDataAccess", ProgramDao)
    last = CASE["D"]["runs"][-1]["run_id"]
    source, d = source_for({**CASE, "opts": {"goLiveRunId": last}}, audit_source_program_id=46)

    class PortalDao(FakeDao):
        access_token = "token-of-the-viewer"
        opportunity_id = 10301
        program_id = None

        def list_runs(self, definition_id):
            raise AssertionError("the report's runs are not in the audit workflow's opportunity")

    assert service.sync(source, PortalDao(CASE), d) is True
    assert made == [{"access_token": "token-of-the-viewer", "program_id": 46}, "closed"]
    assert source.source_runs.count() == len(CASE["D"]["runs"])


def test_without_a_sign_in_the_report_cannot_be_read_elsewhere():
    with pytest.raises(service.Refused, match="no sign-in"):
        service._source_dao(SimpleNamespace(), {"program_id": 46})


# ---------------------------------------------------------------------------
# Moving the portal: a copy in another scope takes over the original's reviews
# ---------------------------------------------------------------------------


def _definition(wf_id, **cfg):
    return SimpleNamespace(id=wf_id, data={"config": {"audit_source_workflow_id": 500, **cfg}})


@pytest.mark.django_db
def test_a_copy_in_the_program_takes_over_the_originals_reviews_once():
    from connect_labs.audit_reviews.models import AuditSource

    old = AuditSource.objects.create(workflow_id=100, source_workflow_id=500, opportunity_id=1487)
    asked = []
    moved = service.open_source(
        _definition(200, audit_moved_from_workflow_id=100),
        program_id=46,
        may_read_workflow=lambda wf, sc: asked.append((wf, sc)) or True,
    )
    assert asked == [(100, {"opportunity_id": 1487})]  # checked in the original's own scope
    assert moved.pk == old.pk  # the same reviews, decisions, call notes and settings
    assert (moved.workflow_id, moved.opportunity_id, moved.program_id) == (200, None, 46)
    # The original no longer has them: opening it starts afresh.
    assert service.open_source(_definition(100), opportunity_id=1487).pk != old.pk
    # And opening the copy again takes nothing more.
    again = service.open_source(
        _definition(200, audit_moved_from_workflow_id=100), program_id=46, may_read_workflow=_yes
    )
    assert again.pk == old.pk


def _yes(wf, sc):
    return True


@pytest.mark.django_db
def test_nothing_moves_for_someone_who_cannot_read_the_original():
    from connect_labs.audit_reviews.models import AuditSource

    AuditSource.objects.create(workflow_id=100, source_workflow_id=500, opportunity_id=1487)
    with pytest.raises(service.Refused, match="cannot read workflow 100"):
        service.open_source(
            _definition(200, audit_moved_from_workflow_id=100), program_id=46, may_read_workflow=lambda wf, sc: False
        )
    assert AuditSource.objects.get(workflow_id=100).opportunity_id == 1487
    assert not AuditSource.objects.filter(workflow_id=200).exists()


@pytest.mark.django_db
def test_a_background_sync_never_moves_reviews():
    from connect_labs.audit_reviews.models import AuditSource

    old = AuditSource.objects.create(workflow_id=100, source_workflow_id=500, opportunity_id=1487)
    got = service.open_source(_definition(200, audit_moved_from_workflow_id=100), program_id=46)
    assert got.pk != old.pk  # no one vouched for the reads, so the copy starts on its own
    old.refresh_from_db()
    assert old.workflow_id == 100


@pytest.mark.django_db
def test_a_copy_that_already_has_reviews_takes_nothing():
    from connect_labs.audit_reviews.models import AuditSource

    old = AuditSource.objects.create(workflow_id=100, source_workflow_id=500, opportunity_id=1487)
    own = AuditSource.objects.create(workflow_id=200, source_workflow_id=500, program_id=46)
    got = service.open_source(
        _definition(200, audit_moved_from_workflow_id=100), program_id=46, may_read_workflow=_yes
    )
    assert got.pk == own.pk
    old.refresh_from_db()
    assert old.workflow_id == 100


@pytest.mark.django_db
def test_reviews_of_another_report_cannot_be_taken_over():
    from connect_labs.audit_reviews.models import AuditSource

    AuditSource.objects.create(workflow_id=100, source_workflow_id=999, opportunity_id=1487)
    with pytest.raises(service.Refused, match="follows report 999"):
        service.open_source(_definition(200, audit_moved_from_workflow_id=100), program_id=46, may_read_workflow=_yes)
    assert AuditSource.objects.get(workflow_id=100).source_workflow_id == 999
