"""`workflow_run_reviews`: an audit-review workflow's reviews, for the agent on its run page."""

from unittest.mock import MagicMock

import pytest
from canopy_sdk.testing.built_once import built_once

import connect_labs.mcp.tools.workflow_run as wa
from connect_labs.audit_reviews import service as audit_service
from connect_labs.audit_reviews.models import AuditSource
from connect_labs.labs.canopy import PAGE_SCOPES, SCOPE_TOOLS
from connect_labs.labsdata import page_holds
from connect_labs.mcp import token_scopes
from connect_labs.mcp.tests.test_workflow_run_tools import _call, user  # noqa: F401
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.visit_access import DELEGATED_READS, RESOLVERS
from connect_labs.workflow import case_briefing
from connect_labs.workflow.agent_sharing import split_worker_key
from connect_labs.workflow.data_access import WorkflowDefinitionRecord, WorkflowRunRecord

pytestmark = pytest.mark.django_db

AUDIT_WF, PULSE_WF, RUN = 30017, 27270, 30019
T0 = 1_764_000_000_000  # epoch ms


def _world():
    """What service.world answers: two opportunities (1487 in the run, 999 not)."""
    return {
        "source": {"program_name": "KC"},
        "preview": False,
        "D": {
            "source": {"opportunities": [{"id": 1487, "llo": "Org A"}, {"id": 999, "llo": "Org B"}]},
            "metrics": {"wt": {"title": "Weighed"}},
        },
        "runs": [{"run_id": 501, "period_end": "2026-11-20"}, {"run_id": 502, "period_end": "2026-11-27"}],
        "entityInfo": {
            "flw:amina": {"type": "flw", "name": "Amina", "username": "amina", "llo": "Org A", "opps": ["1487"]},
            "opp:999": {"type": "opportunity", "name": "Opportunity 999", "llo": "Org B"},
        },
        "history": {
            "flw:amina": {
                "wt": [
                    {"ri": 0, "band": "red", "value": 40, "n": 20, "change": "new_red"},
                    {"ri": 1, "band": "yellow", "value": 70, "n": 22, "change": "improved_to_yellow"},
                ]
            }
        },
        "reviews": [
            {
                "id": 1007,
                "ent": "flw:amina",
                "type": "flw",
                "name": "Amina",
                "llo": "Org A",
                "status": "open",
                "openedRi": 0,
                "openedRunId": 501,
                "openedAt": T0,
                "openedBy": "Staff One",
                "closedAt": None,
                "metrics": ["wt"],
                "events": [
                    {
                        "t": T0,
                        "type": "opened",
                        "payload": {"metrics": [{"m": "wt", "change": "new_red", "state": "red"}]},
                    },
                    {
                        "id": "c1",
                        "t": T0 + 1000,
                        "type": "comment",
                        "actor": "Staff One",
                        "team": True,
                        "payload": {"text": "Called her."},
                    },
                    {
                        "id": "a1",
                        "t": T0 + 2000,
                        "type": "action",
                        "actor": "Staff Two",
                        "team": True,
                        "payload": {"action": "investigate", "note": "Checking scales."},
                    },
                    {"id": "p1", "t": T0 + 3000, "type": "pin", "team": True, "payload": {"target": "c1"}},
                ],
            },
            {
                "id": 1008,
                "ent": "opp:999",
                "type": "opportunity",
                "name": "Opportunity 999",
                "llo": "Org B",
                "status": "closed_other",
                "openedRunId": 501,
                "openedAt": T0,
                "closedAt": T0 + 5000,
                "metrics": [],
                "events": [],
            },
        ],
    }


@built_once
def staff(user):  # noqa: F811
    user.email = "someone@dimagi.com"
    user.save()
    return user


@pytest.fixture
def audit(monkeypatch):
    """The audit workflow's run, its source row, and the world; the visitor may access 1487."""
    definition = WorkflowDefinitionRecord(
        {
            "id": AUDIT_WF,
            "experiment": "workflows",
            "type": "WorkflowDefinition",
            "opportunity_id": 1487,
            "data": {
                "name": "KC Audit reviews",
                "config": {
                    "audit_source_workflow_id": PULSE_WF,
                    "read_workflows": [PULSE_WF],
                    "agent": {"share": True},
                },
            },
        }
    )
    run = WorkflowRunRecord(
        {
            "id": RUN,
            "experiment": "workflow_runs",
            "type": "WorkflowRun",
            "opportunity_id": 1487,
            "data": {"definition_id": AUDIT_WF, "status": "in_progress", "state": {}},
        }
    )
    fake = MagicMock()
    fake.get_run.return_value = run
    fake.get_definition.return_value = definition
    fake.access_token = "tok"
    monkeypatch.setattr(wa, "_wda_for_user", lambda u, opportunity_id=None, program_id=None: fake)
    monkeypatch.setattr(wa, "_delegated_token", lambda: None)
    monkeypatch.setattr("connect_labs.workflow.visit_cache.workflow_opportunity_ids", lambda d, owner: [1487])
    monkeypatch.setattr("connect_labs.workflow.declared_reads.readable_definition_ids", lambda d: {AUDIT_WF, PULSE_WF})
    AuditSource.objects.create(workflow_id=AUDIT_WF, opportunity_id=1487, source_workflow_id=PULSE_WF)
    seen = {}

    def world(source, *, auto_apply=True):
        seen["auto_apply"] = auto_apply
        return _world()

    monkeypatch.setattr(audit_service, "world", world)
    access = {"allowed": {1487}, "known": True}
    monkeypatch.setattr(
        "connect_labs.workers.access.accessible_opportunity_ids",
        lambda u, ids, **kw: ({int(i) for i in ids} & access["allowed"], access["known"]),
    )
    records = []
    monkeypatch.setattr("connect_labs.audit_trail.service.record", lambda *a, **k: records.append((a, k)))
    return {"seen": seen, "access": access, "records": records, "wda": fake}


def _reviews(user, **kw):  # noqa: F811
    return _call("workflow_run_reviews", user, run_id=RUN, opportunity_id=1487, **kw)


def test_it_names_the_subject_of_the_open_review(staff, audit):
    out = _reviews(staff, review_ids=[1007])
    (rv,) = out["reviews"]
    assert rv["id"] == 1007 and rv["status"] == "open"
    assert rv["subject"]["level"] == "flw"
    assert rv["subject"]["key"] == "1487::amina"
    assert rv["subject"]["username"] == "amina" and rv["subject"]["opportunity_ids"] == [1487]
    assert rv["opened_at"].startswith("2025-11-24") and rv["closed_at"] is None
    (m,) = rv["metrics"]
    assert (m["indicator"], m["band"], m["change"], m["source_run_id"]) == ("wt", "red", "new_red", 501)
    assert m["latest"] == {"band": "yellow", "value": 70, "n": 22, "run_id": 502}
    assert [(e["type"], e["author"], e["text"]) for e in rv["record"]] == [
        ("comment", "Staff One", "Called her."),
        ("action", "Staff Two", "Checking scales."),
    ]
    assert rv["record"][1]["action"] == "investigate"
    assert audit["seen"]["auto_apply"] is False  # reading never records a decision


def test_without_review_ids_it_lists_only_the_runs_reviews(staff, audit):
    out = _reviews(staff)
    assert [rv["id"] for rv in out["reviews"]] == [1007]  # 1008 is about opportunity 999, outside the run
    assert out["page_scope"]["opportunity_ids"] == [1487]


def test_the_status_filter(staff, audit):
    assert [rv["id"] for rv in _reviews(staff, status="open")["reviews"]] == [1007]
    assert _reviews(staff, status="closed")["reviews"] == []


def test_a_review_outside_the_run_is_refused(staff, audit):
    with pytest.raises(MCPToolError) as e:
        _reviews(staff, review_ids=[1007, 1008])
    assert e.value.code == "PERMISSION_DENIED" and "1008" in str(e.value)


def test_a_visitor_without_access_to_the_reviews_opportunity_is_refused_not_given_nothing(staff, audit):
    audit["access"]["allowed"] = set()
    with pytest.raises(MCPToolError) as e:
        _reviews(staff, review_ids=[1007])
    assert e.value.code == "PERMISSION_DENIED" and "1487" in str(e.value)
    with pytest.raises(MCPToolError):
        _reviews(staff)  # nor a quietly empty list
    assert audit["records"] == []


def test_an_unanswered_access_check_is_not_a_grant(staff, audit):
    audit["access"]["known"] = False
    audit["access"]["allowed"] = set()
    with pytest.raises(MCPToolError) as e:
        _reviews(staff, review_ids=[1007])
    assert e.value.code == "UPSTREAM_ERROR"


def test_only_dimagi_staff(user, audit):  # noqa: F811
    user.email = "partner@example.org"
    user.save()
    with pytest.raises(MCPToolError, match="Dimagi staff"):
        _reviews(user)


def test_a_workflow_without_audit_reviews_says_so(staff, audit):
    audit["wda"].get_definition.return_value.data["config"].pop("audit_source_workflow_id")
    with pytest.raises(MCPToolError, match="keeps no audit reviews"):
        _reviews(staff)


def test_a_workflow_never_opened_has_no_reviews_and_none_are_created(staff, audit):
    AuditSource.objects.all().delete()
    out = _reviews(staff)
    assert out["reviews"] == [] and not AuditSource.objects.exists()


def test_each_read_is_audit_logged_per_opportunity(staff, audit):
    _reviews(staff, review_ids=[1007])
    ((args, kw),) = audit["records"]
    assert args[0] == "list" and kw["resource_type"] == "audit_review" and kw["opportunity_id"] == 1487
    assert kw["metadata"]["review_ids"] == [1007] and kw["metadata"]["run_id"] == RUN


def test_the_flw_key_is_one_workflow_run_cases_accepts(staff, audit, monkeypatch):
    key = _reviews(staff, review_ids=[1007])["reviews"][0]["subject"]["key"]
    assert split_worker_key(key) == (1487, "amina")
    seen = {}
    monkeypatch.setattr(
        case_briefing,
        "run_cases",
        lambda *a, **kw: seen.update(kw) or {"source": "live", "workers": [], "detail": "cases"},
    )
    monkeypatch.setattr("connect_labs.workflow.opportunity_names.run_opportunities", lambda *a, **k: [])
    _call("workflow_run_cases", staff, run_id=RUN, opportunity_id=1487, worker_keys=[key])
    assert seen["worker_keys"] == [key]


def test_it_is_a_read_tool_on_the_run_page_and_nowhere_else():
    assert "workflow_run_reviews" in SCOPE_TOOLS["workflow:read"]
    assert "workflow_run_reviews" in page_holds.RUN_TOOLS
    assert "workflow_run_reviews" in RESOLVERS and "workflow_run_reviews" in DELEGATED_READS
    assert "workflow_run_reviews" in token_scopes.GENERATED_ONLY_TOOLS
    assert "workflow_run_reviews" in token_scopes.USERVISIT_DATA_TOOLS

    def tools(page):
        return set().union(*(SCOPE_TOOLS[s] for s in PAGE_SCOPES[page]))

    assert "workflow_run_reviews" in tools("labs:workflow:run")
    assert "workflow_run_reviews" in tools("labs:workflow:run:data")
    others = [p for p in PAGE_SCOPES if not p.startswith("labs:workflow:run")] + ["labs:workflow:run:page"]
    assert others and all("workflow_run_reviews" not in tools(p) for p in others)
