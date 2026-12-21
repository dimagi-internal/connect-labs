# connect_labs/audit/tests/test_run_audit_creation_duplicate_detection.py
"""Wiring test: run_audit_creation invokes run_duplicate_detection with the
right per-session targets when enable_duplicate_detection is set and visit
clusters exist. Mirrors the mocking style of
test_run_audit_creation_visit_clustering.py."""

from unittest.mock import MagicMock

from connect_labs.audit import tasks
from connect_labs.audit.models import AuditSessionRecord


def _fake_data_access(visit_ids, all_visit_images, meta_visits, created_sessions):
    da = MagicMock()
    da.get_visit_ids_for_audit.return_value = visit_ids
    da.extract_images_for_visits.return_value = all_visit_images
    da.get_flw_names.return_value = {}
    da.pipeline.fetch_raw_visits.return_value = meta_visits
    da.get_attachment_signed_url.side_effect = lambda blob_id, opp_id: f"https://signed.example/{blob_id}"

    def fake_create_audit_session(**kwargs):
        created_sessions.append(kwargs)
        return AuditSessionRecord(
            {
                "id": len(created_sessions),
                "experiment": "audit",
                "type": "AuditSession",
                "data": {"title": kwargs["title"], "tag": kwargs["tag"]},
                "opportunity_id": kwargs.get("opportunity_id"),
            }
        )

    da.create_audit_session.side_effect = fake_create_audit_session
    return da


def _criteria(**overrides):
    base = {
        "audit_type": "date_range",
        "start_date": "2026-06-22",
        "end_date": "2026-06-28",
        "sample_percentage": 100,
        "granularity": "per_flw",
        "tag": "muac",
        "enable_time_gap": True,
        "time_gap_minutes": 10,
    }
    base.update(overrides)
    return base


def _run(criteria, fake_da, monkeypatch):
    monkeypatch.setattr(tasks, "AuditDataAccess", MagicMock(return_value=fake_da))
    return tasks.run_audit_creation.apply(
        kwargs={
            "access_token": "tok",
            "username": "nm1",
            "opportunities": [{"id": 1973, "name": "ISODAF"}],
            "criteria": criteria,
        }
    ).result


def test_run_duplicate_detection_called_with_session_targets_when_enabled(monkeypatch):
    created_sessions = []
    fake_da = _fake_data_access(
        visit_ids=[111, 112],
        all_visit_images={
            "111": [{"blob_id": "a", "name": "a.jpg", "question_id": "form/muac", "username": "flw1"}],
            "112": [{"blob_id": "b", "name": "b.jpg", "question_id": "form/muac", "username": "flw1"}],
        },
        meta_visits=[
            {"id": "111", "visit_date": "2026-06-22T10:00:00Z", "location": None},
            {"id": "112", "visit_date": "2026-06-22T10:05:00Z", "location": None},
        ],
        created_sessions=created_sessions,
    )

    fake_run_dd = MagicMock(
        return_value={
            "groupings_checked": 1,
            "groupings_skipped": 0,
            "images_flagged": 0,
            "errors": 0,
            "cancelled": False,
        }
    )
    monkeypatch.setattr(tasks, "run_grouping_duplicate_detection", fake_run_dd)

    result = _run(_criteria(enable_duplicate_detection=True), fake_da, monkeypatch)

    assert result["success"] is True
    fake_run_dd.assert_called_once()
    targets = fake_run_dd.call_args.args[0]
    assert len(targets) == 1
    target = targets[0]
    assert target["opp_id"] == 1973
    assert target["clusters"] == [
        {"group_id": "g1", "visit_ids": [111, 112], "image_count": 2, "image_ids": ["a", "b"]}
    ]
    assert target["blob_meta_by_id"] == {
        "a": {"visit_id": 111, "question_id": "form/muac"},
        "b": {"visit_id": 112, "question_id": "form/muac"},
    }
    assert result["visit_cluster_duplicate_detection"]["groupings_checked"] == 1


def test_get_signed_url_passed_to_run_duplicate_detection_resolves_via_data_access(monkeypatch):
    created_sessions = []
    fake_da = _fake_data_access(
        visit_ids=[111, 112],
        all_visit_images={
            "111": [{"blob_id": "a", "name": "a.jpg", "question_id": "form/muac", "username": "flw1"}],
            "112": [{"blob_id": "b", "name": "b.jpg", "question_id": "form/muac", "username": "flw1"}],
        },
        meta_visits=[
            {"id": "111", "visit_date": "2026-06-22T10:00:00Z", "location": None},
            {"id": "112", "visit_date": "2026-06-22T10:05:00Z", "location": None},
        ],
        created_sessions=created_sessions,
    )

    captured = {}

    def fake_run_dd(targets, *, get_signed_url, **kwargs):
        captured["url"] = get_signed_url("a", 1973)
        return {"groupings_checked": 0, "groupings_skipped": 0, "images_flagged": 0, "errors": 0, "cancelled": False}

    monkeypatch.setattr(tasks, "run_grouping_duplicate_detection", fake_run_dd)

    _run(_criteria(enable_duplicate_detection=True), fake_da, monkeypatch)

    assert captured["url"] == "https://signed.example/a"


def test_run_duplicate_detection_not_called_when_flag_is_false(monkeypatch):
    created_sessions = []
    fake_da = _fake_data_access(
        visit_ids=[111],
        all_visit_images={"111": [{"blob_id": "a", "name": "a.jpg", "question_id": "form/muac", "username": "flw1"}]},
        meta_visits=[],
        created_sessions=created_sessions,
    )
    fake_run_dd = MagicMock()
    monkeypatch.setattr(tasks, "run_grouping_duplicate_detection", fake_run_dd)

    result = _run(_criteria(enable_duplicate_detection=False), fake_da, monkeypatch)

    fake_run_dd.assert_not_called()
    assert "visit_cluster_duplicate_detection" not in result


def test_run_duplicate_detection_not_called_when_no_clusters_computed(monkeypatch):
    """enable_duplicate_detection=True but clustering itself is off (no
    enable_time_gap/enable_distance) -- clusters are empty, so there's
    nothing to send and run_duplicate_detection should never be invoked."""
    created_sessions = []
    fake_da = _fake_data_access(
        visit_ids=[111],
        all_visit_images={"111": [{"blob_id": "a", "name": "a.jpg", "question_id": "form/muac", "username": "flw1"}]},
        meta_visits=[],
        created_sessions=created_sessions,
    )
    fake_run_dd = MagicMock()
    monkeypatch.setattr(tasks, "run_grouping_duplicate_detection", fake_run_dd)

    result = _run(
        {
            "audit_type": "date_range",
            "start_date": "2026-06-22",
            "end_date": "2026-06-28",
            "sample_percentage": 100,
            "granularity": "per_flw",
            "tag": "muac",
            "enable_duplicate_detection": True,
            # no enable_time_gap / enable_distance -- clustering_enabled is False
        },
        fake_da,
        monkeypatch,
    )

    fake_run_dd.assert_not_called()
    assert "visit_cluster_duplicate_detection" not in result


def test_cancelled_visit_cluster_duplicate_detection_surfaces_in_completion_message(monkeypatch):
    """A user cancelling mid-stage must be visible in the run's completion
    message, not just in result[...] -- otherwise a partial check looks
    identical to a normal completed run. Mirrors the sibling AI-review
    stage's own cancellation note."""
    created_sessions = []
    fake_da = _fake_data_access(
        visit_ids=[111, 112],
        all_visit_images={
            "111": [{"blob_id": "a", "name": "a.jpg", "question_id": "form/muac", "username": "flw1"}],
            "112": [{"blob_id": "b", "name": "b.jpg", "question_id": "form/muac", "username": "flw1"}],
        },
        meta_visits=[
            {"id": "111", "visit_date": "2026-06-22T10:00:00Z", "location": None},
            {"id": "112", "visit_date": "2026-06-22T10:05:00Z", "location": None},
        ],
        created_sessions=created_sessions,
    )

    fake_run_dd = MagicMock(
        return_value={
            "groupings_checked": 0,
            "groupings_skipped": 0,
            "skipped_over_limit": 0,
            "images_flagged": 0,
            "errors": 0,
            "cancelled": True,
        }
    )
    monkeypatch.setattr(tasks, "run_grouping_duplicate_detection", fake_run_dd)

    result = _run(_criteria(enable_duplicate_detection=True), fake_da, monkeypatch)

    note = result["visit_cluster_duplicate_detection_note"]
    assert "stopped by user before all groupings were checked" in note


def test_all_skipped_ai_review_surfaces_in_completion_message(monkeypatch):
    """A run whose AI review skipped every image used to finish as a plain
    "Audit creation complete" with an audit holding no AI verdicts. The person
    who ran it has to be told which reviewer field matched nothing."""
    created_sessions = []
    fake_da = _fake_data_access(
        visit_ids=[111],
        all_visit_images={
            "111": [{"blob_id": "a", "name": "a.jpg", "question_id": "form/muac", "username": "flw1"}],
        },
        meta_visits=[{"id": "111", "visit_date": "2026-06-22T10:00:00Z", "location": None}],
        created_sessions=created_sessions,
    )
    monkeypatch.setattr(
        tasks,
        "_run_ai_review_on_sessions",
        MagicMock(
            return_value={
                "total_reviewed": 0,
                "total_skipped": 1,
                "cancelled": False,
                "skip_reasons": {tasks.SKIP_NO_REVIEWER_READING: 1},
                "missing_reading_fields": [
                    {"image": "form/muac", "field": "weight_visit", "images": 1, "present": []},
                ],
            }
        ),
    )
    monkeypatch.setattr(tasks, "AuditDataAccess", MagicMock(return_value=fake_da))

    result = tasks.run_audit_creation.apply(
        kwargs={
            "access_token": "tok",
            "username": "nm1",
            "opportunities": [{"id": 1973, "name": "ISODAF"}],
            "criteria": _criteria(),
            "ai_agent_id": "scale_validation",
        }
    ).result

    assert result["success"] is True
    note = result["ai_review_note"]
    assert note.startswith("AI review checked no images: all 1 were skipped")
    assert "weight_visit" in note
    # The job record's progress message is what the person polling the run reads.
    completed = [
        c.kwargs for c in fake_da.update_audit_creation_job.call_args_list if c.kwargs.get("status") == "completed"
    ]
    assert len(completed) == 1, completed
    assert completed[0]["progress"]["message"] == f"Audit creation complete · {note}"
    assert completed[0]["result"]["ai_review"]["missing_reading_fields"][0]["field"] == "weight_visit"
