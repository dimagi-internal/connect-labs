"""world2.json: the real service on SQLite, from parity case go_live_mid_history, with decisions, actions,
comments and a close, so every screen has something to show."""

import json
import sys

import django

django.setup()
from django.core.management import call_command  # noqa: E402 -- after django.setup()

call_command("migrate", verbosity=0)
from connect_labs.audit_reviews import service  # noqa: E402 -- after django.setup()
from connect_labs.audit_reviews.tests import test_service as T  # noqa: E402 -- after django.setup()

case = T.CASES["go_live_mid_history"]
service.read_run_state = lambda run: T.kc_state(run.kc, case["D"]["metrics"])
src, d = T.source_for(case)
service.sync(src, T.FakeDao(case), d)
T.store_decisions(src, case["decisions"])
w = service.world(src)
rv = [r for r in w["reviews"] if r["status"] == "open" and r["type"] == "flw"][0]
service.record_event(
    src,
    review_key=rv["key"],
    event_id="a1",
    type="action",
    payload={
        "action": "share_feedback",
        "option": "call_llo",
        "metrics": rv["metrics"][:1],
        "note": "Agreed a plan",
        "fields": {"call_done": True, "call_date": "2026-10-20"},
    },
    user=None,
    by="Staff One",
)
service.record_event(
    src,
    review_key=rv["key"],
    event_id="c1",
    type="comment",
    payload={"text": "Following up"},
    user=None,
    by="Staff Two",
)
service.save_settings(src, {"closeAfter": 2}, user=None, by="Staff One", note="Close after 2 green runs")
w = service.world(src)
json.dump(w, open(sys.argv[1], "w"))
print(
    len(w["reviews"]),
    "reviews;",
    sum(1 for p in w["latestProposals"] if p.get("pending")),
    "pending; flw review",
    rv["id"],
    "versions",
    len(w["settings_history"]),
)
