"""world3.json: go-live = the latest run and nothing decided, so Triage has proposals waiting."""

import json
import sys

import django

django.setup()
from django.core.management import call_command  # noqa: E402 -- after django.setup()

call_command("migrate", verbosity=0)
from connect_labs.audit_reviews import service  # noqa: E402 -- after django.setup()
from connect_labs.audit_reviews.tests import test_service as T  # noqa: E402 -- after django.setup()

case = T.CASES["go_live_first_run"]
service.read_run_state = lambda run: T.kc_state(run.kc, case["D"]["metrics"])
last = case["D"]["runs"][-1]["run_id"]
src, d = T.source_for({**case, "opts": {"goLiveRunId": last}})
service.sync(src, T.FakeDao(case), d)
w = service.world(src)
json.dump(w, open(sys.argv[1], "w"))
print(sum(1 for p in w["latestProposals"] if p.get("pending")), "pending")
