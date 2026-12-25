"""LLO call notes: points taken from reviews, a call marked held, and points moved to another call."""

import json

import pytest
from canopy_sdk.testing.built_once import built_once
from django.test import RequestFactory

from connect_labs.audit_reviews import api_views, calls, service
from connect_labs.audit_reviews.models import CallNote, CallNoteItem, TeamEvent
from connect_labs.audit_reviews.tests.test_api import dao  # noqa: F401  (fixture)
from connect_labs.audit_reviews.tests.test_api import WORKFLOW, _user
from connect_labs.audit_reviews.tests.test_service import CASES, FakeDao, _pending, kc_state, source_for

pytestmark = pytest.mark.django_db

CASE = CASES["go_live_first_run"]


@pytest.fixture(autouse=True)
def _fake_snapshot_reads(monkeypatch):
    monkeypatch.setattr(service, "read_run_state", lambda run: kc_state(run.kc, CASE["D"]["metrics"]))


@built_once
def opened():
    """A source with every proposed review open."""
    last = CASE["D"]["runs"][-1]["run_id"]
    source, d = source_for({**CASE, "opts": {"goLiveRunId": last}})
    service.sync(source, FakeDao(CASE), d)
    ents = _pending(source, "open")
    service.record_decisions(source, [{"kind": "open", "entity": e} for e in ents], user=None, by="S")
    return source


def _world(source):
    return service.world(source)


def _review_under_an_llo(source):
    """An FLW's or opportunity's open review, and the LLO its points go to."""
    w = _world(source)
    for r in w["reviews"]:
        if r["status"] == "open" and r["type"] in ("flw", "opportunity"):
            return r, calls.llo_of(w, r)
    raise AssertionError("the case needs an open FLW or opportunity review")


def _another_llo(source, llo):
    return next(x["key"] for x in calls.llos(_world(source)) if x["key"] != llo)


def _call(source, llo, **extra):
    return calls.save_note(source, {"llo": llo, "call_date": "2026-12-03", **extra}, user=None, by="Staff One")


def _comment(source, review, event_id="c1", text="FLW has not visited 36% of her cases"):
    service.record_event(
        source,
        review_key=review["key"],
        event_id=event_id,
        type="comment",
        payload={"text": text},
        user=None,
        by="Staff One",
    )


def _add(source, note, **item):
    return calls.add_item(source, note.pk, {"item_id": item.pop("item_id", "i1"), **item}, user=None, by="Staff One")


# --- Calls --------------------------------------------------------------------------------------


def test_a_call_is_with_an_llo_the_report_knows(opened):
    with pytest.raises(service.Refused, match="Choose the LLO"):
        _call(opened, "llo:NOT AN LLO")
    llo = calls.llos(_world(opened))[0]["key"]
    first, second = _call(opened, llo), _call(opened, llo)
    # Any number of calls per LLO, numbered in turn.
    assert (first.number, second.number) == (1, 2)
    assert first.llo_name == llo.split(":", 1)[1]
    assert first.call_date.isoformat() == "2026-12-03"


def test_a_save_changes_only_what_it_names(opened):
    note = _call(opened, calls.llos(_world(opened))[0]["key"], notes="Agreed a follow-up", attendees="Grace")
    calls.save_note(opened, {"id": note.pk, "version": note.version, "title": "Weekly"}, user=None, by="A")
    note.refresh_from_db()
    assert (note.title, note.notes, note.attendees) == ("Weekly", "Agreed a follow-up", "Grace")
    assert note.call_date.isoformat() == "2026-12-03"


def test_a_stale_save_is_refused(opened):
    note = _call(opened, calls.llos(_world(opened))[0]["key"])
    calls.save_note(opened, {"id": note.pk, "version": note.version, "title": "Weekly"}, user=None, by="A")
    with pytest.raises(service.Refused, match="Someone else changed"):
        calls.save_note(opened, {"id": note.pk, "version": note.version, "title": "Mine"}, user=None, by="B")


# --- Points -------------------------------------------------------------------------------------


def test_a_comment_becomes_a_point_with_a_copy_of_its_text(opened):
    review, llo = _review_under_an_llo(opened)
    _comment(opened, review)
    note = _call(opened, llo)
    item = _add(opened, note, kind="event", review=review["id"], event_id="c1")
    again = _add(opened, note, kind="event", review=review["id"], event_id="c1")
    assert again.pk == item.pk  # a retried add is not doubled
    assert item.snapshot["text"] == "FLW has not visited 36% of her cases"
    assert item.entity == review["ent"]
    assert calls.note_info(CallNote.objects.get(pk=note.pk))["items"][0]["review"] == review["id"]


def test_only_this_reviews_comments_and_actions_can_be_added(opened):
    review, llo = _review_under_an_llo(opened)
    note = _call(opened, llo)
    with pytest.raises(service.Refused, match="not on this review"):
        _add(opened, note, kind="event", review=review["id"], event_id="nope")
    _comment(opened, review)
    service.record_event(
        opened, review_key=review["key"], event_id="p1", type="pin", payload={"target": "c1"}, user=None, by="S"
    )
    with pytest.raises(service.Refused, match="Only a comment or an action"):
        _add(opened, note, kind="event", review=review["id"], event_id="p1")


def test_a_metric_point_keeps_that_weeks_figures(opened):
    review, llo = _review_under_an_llo(opened)
    w = _world(opened)
    metric = next(iter(w["history"][review["ent"]]))
    note = _call(opened, llo)
    item = _add(opened, note, kind="metric", review=review["id"], metric=metric)
    latest = w["runs"][w["latestRi"]]
    assert item.metric == metric
    assert item.snapshot["week"] == latest["period_end"]
    assert item.snapshot["run_id"] == latest["run_id"]
    assert "band" in item.snapshot and "value" in item.snapshot
    with pytest.raises(service.Refused, match="no figures"):
        _add(opened, note, item_id="i2", kind="metric", review=review["id"], metric="not_a_metric")


def test_a_whole_review_is_one_point_with_every_metric_under_review(opened):
    review, llo = _review_under_an_llo(opened)
    _comment(opened, review)
    service.record_event(
        opened,
        review_key=review["key"],
        event_id="a1",
        type="action",
        payload={"action": "investigate", "note": "Looked at the visits"},
        user=None,
        by="Staff One",
    )
    note = _call(opened, llo)
    item = _add(opened, note, kind="review", review=review["id"], point="Go through everything on this FLW")
    s = item.snapshot
    mains = [r["metric"] for r in s["metrics"] if not r["detail"]]
    assert sorted(mains) == sorted(review["metrics"])
    assert all({"label", "value", "state", "runs"} <= set(r) for r in s["metrics"])
    w = _world(opened)
    assert s["week"] == w["runs"][w["latestRi"]]["period_end"]
    assert s["actions"] == 1 and s["last_action"]["action"] == "investigate"
    # Held: one Call with LLO action naming every metric under review.
    calls.update_item(opened, note.pk, {"id": item.pk, "status": "discussed", "outcome": "Agreed a refresher"}, by="S")
    note.refresh_from_db()
    calls.mark_held(opened, note.pk, {"version": note.version}, user=None, by="S")
    ev = TeamEvent.objects.get(source=opened, event_id=f"call{note.pk}-r{review['id']}")
    assert sorted(ev.payload["metrics"]) == sorted(review["metrics"])
    assert "Go through everything on this FLW: Agreed a refresher" in ev.payload["note"]


def test_a_reviews_points_go_to_its_own_llos_calls(opened):
    review, llo = _review_under_an_llo(opened)
    _comment(opened, review)
    other = _call(opened, _another_llo(opened, llo))
    with pytest.raises(service.Refused, match="go to calls with"):
        _add(opened, other, kind="event", review=review["id"], event_id="c1")


def test_a_typed_point_needs_words(opened):
    note = _call(opened, calls.llos(_world(opened))[0]["key"])
    with pytest.raises(service.Refused, match="Write the point"):
        _add(opened, note, kind="point")
    item = _add(opened, note, kind="point", point="Ask about the supervisor's visits")
    assert item.review_number is None


# --- Holding a call -----------------------------------------------------------------------------


def test_holding_a_call_records_call_with_llo_on_each_discussed_review(opened):
    review, llo = _review_under_an_llo(opened)
    _comment(opened, review)
    note = _call(opened, llo)
    discussed = _add(opened, note, kind="event", review=review["id"], event_id="c1")
    skipped = _add(opened, note, item_id="i2", kind="point", point="Supervisor visits")
    calls.update_item(
        opened, note.pk, {"id": discussed.pk, "status": "discussed", "outcome": "She was on leave"}, by="S"
    )
    calls.update_item(opened, note.pk, {"id": skipped.pk, "status": "not_covered"}, by="S")
    note.refresh_from_db()

    out = calls.mark_held(opened, note.pk, {"version": note.version}, user=None, by="Staff One")

    assert out["recorded"] == [review["id"]]
    ev = TeamEvent.objects.get(source=opened, event_id=f"call{note.pk}-r{review['id']}")
    assert ev.type == "action" and ev.review_number == review["id"]
    assert ev.payload["action"] == "share_feedback" and ev.payload["option"] == "call_llo"
    assert ev.payload["fields"] == {"call_done": True, "call_date": "2026-12-03"}
    assert ev.payload["call"]["id"] == note.pk
    assert "She was on leave" in ev.payload["note"]
    # It is on the review's timeline like any action.
    rv = next(r for r in _world(opened)["reviews"] if r["id"] == review["id"])
    assert any(e.get("id") == ev.event_id for e in rv["events"])
    note.refresh_from_db()
    assert note.status == CallNote.STATUS_HELD
    assert CallNoteItem.objects.get(pk=discussed.pk).recorded_event_id == ev.event_id
    assert CallNoteItem.objects.get(pk=skipped.pk).recorded_event_id == ""


def test_a_held_call_takes_no_more_points_and_cannot_be_held_twice(opened):
    note = _call(opened, calls.llos(_world(opened))[0]["key"])
    calls.mark_held(opened, note.pk, {}, user=None, by="S")
    with pytest.raises(service.Refused, match="marked held"):
        _add(opened, note, kind="point", point="Late")
    with pytest.raises(service.Refused, match="marked held"):
        calls.mark_held(opened, note.pk, {}, user=None, by="S")


def test_a_call_needs_a_date_to_be_held(opened):
    note = calls.save_note(opened, {"llo": calls.llos(_world(opened))[0]["key"]}, user=None, by="S")
    with pytest.raises(service.Refused, match="date the call took place"):
        calls.mark_held(opened, note.pk, {}, user=None, by="S")
    calls.mark_held(opened, note.pk, {"call_date": "2026-12-04"}, user=None, by="S")
    note.refresh_from_db()
    assert note.call_date.isoformat() == "2026-12-04"


# --- Moving points ------------------------------------------------------------------------------


def test_points_not_discussed_move_to_a_new_call_with_the_same_llo(opened):
    llo = calls.llos(_world(opened))[0]["key"]
    note = _call(opened, llo)
    moving = _add(opened, note, kind="point", point="Supervisor visits")
    done = _add(opened, note, item_id="i2", kind="point", point="Data entry")
    calls.update_item(opened, note.pk, {"id": done.pk, "status": "discussed"}, by="S")
    with pytest.raises(service.Refused, match="not discussed"):
        calls.carry_over(opened, note.pk, {"items": [done.pk]}, user=None, by="S")
    target = calls.carry_over(
        opened, note.pk, {"items": [moving.pk], "new_call_date": "2026-12-10"}, user=None, by="S"
    )
    assert target.pk != note.pk and target.llo == llo
    copied = target.items.get()
    assert copied.point == "Supervisor visits" and copied.carried_from_id == moving.pk
    assert note.items.count() == 2  # left where it was


def test_moving_a_point_again_does_not_count_it_twice(opened, monkeypatch):
    llo = calls.llos(_world(opened))[0]["key"]
    note = _call(opened, llo)
    a = _add(opened, note, kind="point", point="A")
    target = calls.carry_over(opened, note.pk, {"items": [a.pk]}, user=None, by="S")
    monkeypatch.setattr(calls, "MAX_ITEMS", 1)
    # The target is full, but A is already there: moving it again adds nothing, so it is allowed.
    again = calls.carry_over(opened, note.pk, {"items": [a.pk], "to": target.pk}, user=None, by="S")
    assert again.items.count() == 1


def test_points_only_move_between_calls_with_the_same_llo(opened):
    first, second = calls.llos(_world(opened))[:2]
    note = _call(opened, first["key"])
    item = _add(opened, note, kind="point", point="Supervisor visits")
    other = _call(opened, second["key"])
    with pytest.raises(service.Refused, match="same LLO"):
        calls.carry_over(opened, note.pk, {"items": [item.pk], "to": other.pk}, user=None, by="S")


# --- API ----------------------------------------------------------------------------------------


def _api(method, body=None, **headers):
    rf = RequestFactory()
    url = f"/labs/audit-reviews/api/{WORKFLOW}/calls/?opportunity_id=10301"
    if method == "GET":
        request = rf.get(url, **headers)
    else:
        request = rf.post(url, data=json.dumps(body or {}), content_type="application/json", **headers)
    request.user = _user()
    return api_views.calls_api(request, WORKFLOW)


def test_the_api_lists_calls_and_refuses_unknown_operations(dao, monkeypatch):  # noqa: F811
    from connect_labs.audit_reviews import call_import

    monkeypatch.setattr(service, "world", lambda source, **kw: {"entityInfo": {"llo:A": {"type": "llo", "name": "A"}}})
    monkeypatch.setattr(call_import, "reader_email", lambda: "reader@example.iam.gserviceaccount.com")
    response = _api("GET", HTTP_X_LABS_SANDBOX_FOR=str(WORKFLOW))
    assert response.status_code == 200
    assert json.loads(response.content) == {
        "calls": [],
        "llos": [{"key": "llo:A", "name": "A"}],
        "drive_reader": "reader@example.iam.gserviceaccount.com",
    }
    assert _api("POST", {"op": "drop_table"}).status_code == 400


def test_the_api_refuses_a_point_that_is_not_an_object(dao):  # noqa: F811
    assert _api("POST", {"op": "add_item", "id": 1, "item": ["x"]}).status_code == 400


def test_the_api_reads_only_its_own_workflows_calls(dao):  # noqa: F811
    assert _api("GET", HTTP_X_LABS_SANDBOX_FOR=str(WORKFLOW + 1)).status_code == 403
