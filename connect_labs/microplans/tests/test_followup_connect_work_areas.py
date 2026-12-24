"""A follow-up study's work areas uploaded and assigned in Connect through its token API.

Connect's HTTP layer is a fake (``httpx.MockTransport``) that keeps work areas the way Connect's
``work_areas/``, ``bulk_create/``, ``bulk_update/`` and ``audit_report_entries/`` do. The rules:

* issuing a batch uploads its work areas to the survey opportunity, only the slugs Connect lacks,
  in chunks Connect accepts, and reads them back; a refusal keeps the batch issued and falls back
  to the hand-off with the reason; a dated simulation or a labs-only opportunity never reaches
  Connect (a labs-only programme pointed at a real opportunity does);
* assigning resolves usernames from audit entries, then the caller's ``access_ids`` (kept on the
  study per opportunity and reused), PATCHes in chunks and confirms each slug's username; a missing
  access id falls back naming the usernames; a 404 says the acting user must be a PM-org admin;
* preview says which path run would take and writes nothing to Connect.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from connect_labs.labs.integrations.connect import export_client
from connect_labs.labs.integrations.connect.export_client import ExportAPIClient
from connect_labs.microplans.followup import actions
from connect_labs.microplans.followup import connect_work_areas as cwa
from connect_labs.microplans.followup import service
from connect_labs.microplans.tests.test_followup_recurring import (  # noqa: F401
    _call,
    _recurring_plan,
    recurring_tools,
)

OPP = 555
TOKEN = "tok-123"


class FakeConnect:
    """Connect's work-area export API for one opportunity."""

    def __init__(self, workers=None):
        self.areas: dict[str, dict] = {}
        self.audit: list[dict] = []
        self.calls: list[tuple[str, str, object]] = []
        self.fail: dict[tuple[str, str], tuple[int, object]] = {}
        self.workers = dict(workers or {101: "ada", 102: "bo"})
        self.groups: dict[str, dict] = {}
        self._next = 1

    def _group(self, name, ward):
        """A group by name, made when it is new (as Connect's importer does)."""
        return self.groups.setdefault(name, {"id": 900 + len(self.groups), "name": name, "ward": ward})

    def add_area(self, slug, username=None, centroid=None, group=None):
        """``centroid`` is "lon lat" (as sent); Connect reads it back as GeoJSON."""
        point = None
        if centroid:
            lon, lat = (float(v) for v in centroid.split())
            point = {"type": "Point", "coordinates": [lon, lat]}
        self.areas[slug] = {
            "id": self._next,
            "slug": slug,
            "status": "NOT_STARTED",
            "username": username,
            "centroid": point,
            "work_area_group_name": group,
        }
        self._next += 1

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        prefix = f"/export/opportunity/{OPP}/"
        assert request.url.path.startswith(prefix), request.url.path
        tail = request.url.path[len(prefix) :]
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, tail, body))
        if (request.method, tail) in self.fail:
            status, payload = self.fail[(request.method, tail)]
            return httpx.Response(status, json=payload)
        if request.method == "GET" and tail == "work_areas/":
            return httpx.Response(200, json={"next": None, "results": list(self.areas.values())})
        if request.method == "GET" and tail == "audit_report_entries/":
            return httpx.Response(200, json={"next": None, "results": self.audit})
        if request.method == "POST" and tail == "work_areas/bulk_create/":
            assert len(body) <= cwa.CREATE_MAX
            for item in body:
                assert item["slug"] not in self.areas, "a slug Connect already has was sent again"
                name = item.get("work_area_group_name") or None
                if name:
                    assert self._group(name, item["ward"])["ward"] == item["ward"]
                self.add_area(item["slug"], centroid=item.get("centroid"), group=name)
            return httpx.Response(201, json={"created": len(body)})
        if request.method == "GET" and tail == "work_area_groups/":
            return httpx.Response(200, json={"next": None, "results": list(self.groups.values())})
        if request.method == "POST" and tail == "work_area_groups/write/":
            assert body["name"] not in self.groups, "Connect refuses a second group of the same name"
            made = self._group(body["name"], body["ward"])
            return httpx.Response(201, json={"name": made["name"], "ward": made["ward"], "centroid": None})
        if request.method == "PATCH" and tail == "work_areas/bulk_update/":
            assert len(body) <= cwa.UPDATE_MAX
            by_id = {a["id"]: a for a in self.areas.values()}
            for item in body:
                if "opportunity_access" in item:
                    by_id[item["id"]]["username"] = self.workers.get(item["opportunity_access"])
                    by_id[item["id"]]["status"] = "NOT_VISITED"
                if "work_area_group" in item:
                    group = next(g for g in self.groups.values() if g["id"] == item["work_area_group"])
                    by_id[item["id"]]["work_area_group_name"] = group["name"]
            return httpx.Response(200, json=[{"id": i["id"]} for i in body])
        return httpx.Response(404, json={"detail": "Not found."})

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture
def connect(monkeypatch):
    fake = FakeConnect()

    def client(access_token):
        c = ExportAPIClient(base_url="https://connect.test", access_token=access_token)
        c.http_client.close()
        c.http_client = httpx.Client(
            transport=httpx.MockTransport(fake.handler),
            headers={"Authorization": f"Bearer {access_token}", "Accept": export_client.VERSION_HEADER},
        )
        return c

    monkeypatch.setattr(cwa, "_client", client)
    monkeypatch.setattr(export_client, "_record_export_audit", lambda *a, **k: None)
    return fake


def _study(monkeypatch, opportunity=OPP):
    da, plan = _recurring_plan(monkeypatch)
    service.set_connect(da, plan, survey_opportunity_id=opportunity, backcheck_opportunity_id=opportunity)
    return da, da.plans[plan.id]


def _as_me():
    return actions.ConnectAccess(token=lambda: TOKEN)


def _batch_slugs(plan, number):
    block = plan.data["followup"]
    return [r["id"] for r in service.batch_key_rows(block, service.find_batch(block, number))]


def _upload_batch_1(connect, plan):
    for slug in _batch_slugs(plan, 1):
        connect.add_area(slug)


# --- issue_batch -> upload ----------------------------------------------------------------------


def test_issuing_a_batch_uploads_only_the_missing_work_areas_in_chunks(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    monkeypatch.setattr(cwa, "CREATE_MAX", 3)
    slugs = _batch_slugs(plan, 2)
    connect.add_area(slugs[0])  # already in Connect: never sent again

    done = actions.run(da, plan, "issue_batch", {}, connect=_as_me())

    up = done["connect_upload"]
    assert done["batch"] == 2 and service.find_batch(da.plans[plan.id].data["followup"], 2)["issued_at"]
    assert up["opportunity_id"] == OPP and up["sent"] == len(slugs) - 1 and up["already_in_connect"] == 1
    assert "error" not in up and done["handoff"] is None
    assert [w["slug"] for w in up["work_areas"]] == slugs and all(w["id"] for w in up["work_areas"])
    posts = [c for c in connect.writes() if c[1] == "work_areas/bulk_create/"]
    assert len(posts) == -(-(len(slugs) - 1) // 3) and all(len(p[2]) <= 3 for p in posts)
    item = posts[0][2][0]
    assert set(item) == {
        "slug",
        "ward",
        "centroid",
        "boundary",
        "building_count",
        "expected_visit_count",
        "target_population",
        "lga",
        "state",
        "work_area_group_name",
        "implementation_area_name",
    }
    assert item["lga"] == "Maiduguri" and item["state"] == "Borno"
    assert item["boundary"].startswith("POLYGON") and len(item["centroid"].split(" ")) == 2


def test_a_refused_upload_keeps_the_batch_issued_and_falls_back_with_the_reason(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    connect.fail[("POST", "work_areas/bulk_create/")] = (
        404,
        {"detail": "Microplanning flag is not enabled for this opportunity."},
    )

    done = actions.run(da, plan, "issue_batch", {}, connect=_as_me())

    assert done["done"] is True and service.find_batch(da.plans[plan.id].data["followup"], 2)["issued_at"]
    up = done["connect_upload"]
    assert "Microplanning is not turned on" in up["error"] and up["sent"] == 0
    assert "not for the organization" in up["error"]
    assert done["handoff"] and done["connect_pages"]
    assert "hand-off" in done["summary"]


def test_no_connect_sign_in_falls_back(monkeypatch, connect):
    da, plan = _study(monkeypatch)

    def no_token():
        raise RuntimeError("Connect sign-in expired")

    done = actions.run(da, plan, "issue_batch", {}, connect=actions.ConnectAccess(token=no_token))
    assert "Connect sign-in expired" in done["connect_upload"]["skipped"]
    assert done["handoff"] and connect.calls == []


def test_a_dated_simulation_or_a_labs_only_opportunity_never_reaches_connect(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    at = datetime(2026, 3, 2, 9, tzinfo=timezone.utc)
    done = actions.run(da, plan, "issue_batch", {}, at=at, connect=_as_me())
    assert "dated simulation" in done["connect_upload"]["skipped"]
    monkeypatch.setattr(
        "connect_labs.labs.synthetic.local_records_backend.is_labs_only_opportunity_id", lambda opp: True
    )
    done = actions.run(da, plan, "issue_batch", {}, connect=_as_me())
    assert f"Opportunity {OPP} is labs-only" in done["connect_upload"]["skipped"]
    assert connect.calls == []


def test_a_study_in_a_labs_only_programme_still_acts_on_its_real_connect_opportunity(monkeypatch, connect):
    """The RUTF study lives in synthetic programme 10242 but points at real opportunity 2554: the
    gate is the target opportunity, so its batches go to Connect (live preview on 10 Dec said
    'A labs-only programme: nothing is sent to Connect')."""
    monkeypatch.setattr(
        "connect_labs.labs.synthetic.local_records_backend.is_labs_only_program_id", lambda program: True
    )
    da, plan = _study(monkeypatch)
    done = actions.run(da, plan, "issue_batch", {}, connect=_as_me())
    assert done["connect_upload"]["sent"] > 0 and "skipped" not in done["connect_upload"]


def test_a_back_check_draw_uploads_to_the_back_check_opportunity(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    hid = _batch_slugs(plan, 1)[0]

    def loader(opp):
        form = {"household_id": hid, "reached": "yes", "child_under5": "yes", "child_screened": "yes"}
        return [{"username": "enum-a", "visit_date": "2027-01-10", "form_json": {"form": form}}]

    service.issue_next_batch(da, plan)  # the first batch is over: its back checks can be drawn
    plan = da.plans[plan.id]
    done = actions.run(da, plan, "draw_backchecks", {}, visits_loader=loader, connect=_as_me())

    up = done["connect_upload"]
    assert done["drawn"] == 1 and up["sent"] == 1 and up["opportunity_id"] == OPP
    assert up["work_areas"][0]["slug"].startswith("BC-") and done["handoff"] is None
    (post,) = (c for c in connect.writes() if c[1] == "work_areas/bulk_create/")
    assert post[2][0]["slug"] == up["work_areas"][0]["slug"] and post[2][0]["ward"]


# --- assign -> bulk_update ----------------------------------------------------------------------


def test_assign_resolves_access_ids_from_audit_entries(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    monkeypatch.setattr(cwa, "UPDATE_MAX", 2)
    _upload_batch_1(connect, plan)
    connect.audit = [
        {"username": "ada", "opportunity_access": 101},
        {"username": "bo", "opportunity_access": 102},
    ]

    done = actions.run(da, plan, "assign", {"batch": 1, "enumerators": ["ada", "bo"]}, connect=_as_me())

    result = done["connect_assignment"]
    assert result["assigned_in_connect"] is True and result["assigned"] == len(_batch_slugs(plan, 1))
    assert result["access_id_sources"] == {"audit_entries": 2, "supplied": 0}
    assert {w["username"] for w in result["work_areas"]} == {"ada", "bo"}
    assert {w["slug"] for w in result["work_areas"]} == set(_batch_slugs(plan, 1))
    patches = [c for c in connect.writes() if c[1] == "work_areas/bulk_update/"]
    assert patches and all(len(p[2]) <= 2 for p in patches)
    assert done["handoff"] is None
    kept = service.assignments(da.plans[plan.id].data["followup"])["1"]
    assert kept["connect"]["assigned_in_connect"] is True


def test_a_supplied_mapping_assigns_and_is_kept_for_next_time(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    _upload_batch_1(connect, plan)
    args = {"batch": 1, "enumerators": ["ada", "bo"]}

    done = actions.run(
        da,
        plan,
        "assign",
        {**args, "access_ids": [{"username": "ada", "access_id": 101}, {"username": "bo", "access_id": 102}]},
        connect=_as_me(),
    )
    assert done["connect_assignment"]["assigned_in_connect"] is True
    assert done["connect_assignment"]["access_id_sources"] == {"audit_entries": 0, "supplied": 2}
    block = da.plans[plan.id].data["followup"]
    assert service.connect_access_ids(block, OPP) == {"ada": 101, "bo": 102}

    # Reassign the other way round with no mapping given: the kept one is used.
    for area in connect.areas.values():
        area["username"] = None
    again = actions.run(da, plan, "assign", {"batch": 1, "enumerators": ["bo", "ada"]}, connect=_as_me())
    assert again["connect_assignment"]["assigned_in_connect"] is True
    assert again["connect_assignment"]["access_id_sources"]["supplied"] == 2

    # The {username: id} form is accepted too.
    assert actions.access_ids({"ada": "101"}) == {"ada": 101}


def test_a_partial_mapping_falls_back_naming_the_missing_usernames(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    _upload_batch_1(connect, plan)
    done = actions.run(
        da,
        plan,
        "assign",
        {"batch": 1, "enumerators": ["ada", "bo", "cy"], "access_ids": {"ada": 101}},
        connect=_as_me(),
    )
    result = done["connect_assignment"]
    assert result["assigned_in_connect"] is False
    assert "no access id for usernames bo, cy" in result["reason"]
    assert "connect_list_microplanning_assignees" in result["reason"]
    assert connect.writes() == []
    assert done["handoff"] and done["assignment_csv"] and done["connect_pages"]
    # The partial mapping is still kept for next time.
    assert service.connect_access_ids(da.plans[plan.id].data["followup"], OPP) == {"ada": 101}


def test_work_areas_not_yet_in_connect_fall_back(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    done = actions.run(
        da, plan, "assign", {"batch": 1, "enumerators": ["ada"], "access_ids": {"ada": 101}}, connect=_as_me()
    )
    assert done["connect_assignment"]["assigned_in_connect"] is False
    assert f"not in opportunity {OPP} yet" in done["connect_assignment"]["reason"]


def test_a_404_from_bulk_update_says_a_program_manager_admin_is_needed(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    _upload_batch_1(connect, plan)
    connect.fail[("PATCH", "work_areas/bulk_update/")] = (404, {"detail": "Not found."})
    done = actions.run(
        da,
        plan,
        "assign",
        {"batch": 1, "enumerators": ["ada", "bo"], "access_ids": {"ada": 101, "bo": 102}},
        connect=_as_me(),
    )
    result = done["connect_assignment"]
    assert result["assigned_in_connect"] is False
    assert (
        "program-manager organisation" in result["reason"]
        and "not only of the organisation holding" in result["reason"]
    )
    assert done["handoff"]


def test_back_checks_are_assigned_on_the_back_check_opportunity(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    block = plan.data["followup"]
    rows = [
        {
            "id": "BC-0001",
            "household_id": _batch_slugs(plan, 1)[0],
            "lat": 12.0,
            "lon": 7.0,
            "cell": [70000, 120000],
            "draw": 1,
            "batch": 1,
        },
        {
            "id": "BC-0002",
            "household_id": _batch_slugs(plan, 1)[1],
            "lat": 12.001,
            "lon": 7.001,
            "cell": [70010, 120010],
            "draw": 1,
            "batch": 1,
        },
    ]
    block["backcheck_key"] = rows
    connect.add_area("BC-0001")
    connect.add_area("BC-0002")
    done = actions.run(
        da,
        plan,
        "assign_backchecks",
        {"backcheckers": ["ada", "bo"], "access_ids": {"ada": 101, "bo": 102}, "assign_in_connect": True},
        connect=_as_me(),
    )
    assert done["connect_assignment"]["assigned_in_connect"] is True
    assert {w["slug"] for w in done["connect_assignment"]["work_areas"]} == {"BC-0001", "BC-0002"}
    # The back-checker's app says when to go, as the enumerators' does.
    assert all(", back check" in a["work_area_group_name"] for a in connect.areas.values())


# --- preview --------------------------------------------------------------------------------------


def test_preview_says_which_path_run_takes_and_writes_nothing(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    _upload_batch_1(connect, plan)
    connect.audit = [{"username": "ada", "opportunity_access": 101}]

    shown = actions.preview(plan, "assign", {"batch": 1, "enumerators": ["ada", "bo"]}, connect=_as_me())
    assert shown["connect_path"]["path"] == "handoff" and "bo" in shown["connect_path"]["reason"]

    shown = actions.preview(
        plan, "assign", {"batch": 1, "enumerators": ["ada", "bo"], "access_ids": {"bo": 102}}, connect=_as_me()
    )
    assert shown["connect_path"]["path"] == "connect" and shown["handoff"] is None

    shown = actions.preview(plan, "issue_batch", {}, connect=_as_me())
    assert shown["connect_path"]["path"] == "connect"
    assert shown["connect_path"]["would_send"] == len(_batch_slugs(plan, 2))

    assert connect.writes() == []
    assert not service.connect_access_ids(da.plans[plan.id].data["followup"], OPP)


def test_preview_without_an_opportunity_is_the_hand_off(monkeypatch):
    _da, plan = _recurring_plan(monkeypatch)
    shown = actions.preview(plan, "assign", {"enumerators": ["ada"]}, connect=_as_me())
    assert shown["connect_path"]["path"] == "handoff"
    assert "No survey Connect opportunity" in shown["connect_path"]["reason"]


# --- the MCP tool ---------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_action_tool_takes_access_ids_and_keeps_them(recurring_tools):  # noqa: F811
    user, plan, da = recurring_tools["user"], recurring_tools["plan"], recurring_tools["da"]
    service.set_connect(da, plan, survey_opportunity_id=OPP)
    args = {"program_id": 10242, "plan_id": plan.id, "action": "assign", "enumerators": ["ada"]}
    shown = _call(user, "microplans_followup_action", {**args, "access_ids": [{"username": "ada", "access_id": 7}]})
    assert shown["structuredContent"]["connect_path"]["path"] == "handoff"
    done = _call(user, "microplans_followup_action", {**args, "access_ids": {"ada": 7}, "run": True})
    result = done["structuredContent"]["connect_assignment"]
    # No Connect token for this user in the test: nothing goes to Connect, the mapping is kept.
    assert result["assigned_in_connect"] is False and "No Connect sign-in" in result["reason"]
    assert service.connect_access_ids(da.plans[plan.id].data["followup"], OPP) == {"ada": 7}


# --- a second study on the same opportunity reuses household ids --------------------------------


def _elsewhere(connect, slug):
    """``slug`` already in Connect, but at another household (another study's HH-0001)."""
    connect.add_area(slug, centroid="13.1000 11.8000")


def test_an_upload_refuses_a_slug_connect_holds_at_another_place(monkeypatch, connect):
    """Live, 2026-12-10: a second study on opportunity 2554 restarted at HH-0001, which the first
    study had already uploaded; a slug-only check would skip the upload and later assign the first
    study's household."""
    da, plan = _study(monkeypatch)
    _elsewhere(connect, _batch_slugs(plan, 2)[0])

    shown = actions.preview(plan, "issue_batch", {}, connect=_as_me())
    assert shown["connect_path"]["path"] == "handoff"
    assert "at other places" in shown["connect_path"]["reason"]

    done = actions.run(da, plan, "issue_batch", {}, connect=_as_me())
    up = done["connect_upload"]
    assert up["sent"] == 0 and "own Connect opportunity" in up["error"]
    assert not [c for c in connect.writes() if c[1] == "work_areas/bulk_create/"]
    assert done["handoff"]


def test_a_slug_at_the_same_place_is_ours_and_not_sent_again(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    items, _ = service.connect_items(
        plan, service.batch_key_rows(plan.data["followup"], service.find_batch(plan.data["followup"], 2))
    )
    first = items[0]
    connect.add_area(first["slug"], centroid=first["centroid"])

    done = actions.run(da, plan, "issue_batch", {}, connect=_as_me())
    up = done["connect_upload"]
    assert up["already_in_connect"] == 1 and up["sent"] == len(items) - 1 and "error" not in up


def test_assign_refuses_a_slug_connect_holds_at_another_place(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    slugs = _batch_slugs(plan, 1)
    _elsewhere(connect, slugs[0])
    for slug in slugs[1:]:
        connect.add_area(slug)
    connect.audit = [{"username": "ada", "opportunity_access": 101}, {"username": "bo", "opportunity_access": 102}]

    done = actions.run(da, plan, "assign", {"batch": 1, "enumerators": ["ada", "bo"]}, connect=_as_me())

    result = done["connect_assignment"]
    assert result["assigned_in_connect"] is False and "at other places" in result["reason"]
    assert slugs[0] in result["reason"]
    assert not [c for c in connect.writes() if c[1] == "work_areas/bulk_update/"]
    assert done["handoff"]


# --- issue_batch with an issued `batch`: re-send, never re-issue ----------------------------------


def test_an_issued_batch_is_re_sent_without_issuing_anything(monkeypatch, connect):
    """Batch 1 is issued at creation but never reached Connect (a simulation, or a refusal such as the
    flag 404 on 10 Dec): issue_batch with batch=1 sends only its missing work areas and issues nothing."""
    da, plan = _study(monkeypatch)
    slugs = _batch_slugs(plan, 1)
    connect.add_area(slugs[0])
    before = [b.get("issued_at") for b in service.batches(da.plans[plan.id].data["followup"])]

    shown = actions.preview(plan, "issue_batch", {"batch": 1}, connect=_as_me())
    assert shown["resend"] is True and shown["batch"] == 1 and connect.writes() == []
    assert shown["connect_path"] == {
        "path": "connect",
        "opportunity_id": OPP,
        "would_send": len(slugs) - 1,
        "already_in_connect": 1,
        "would_move": 0,
        "detail": f"run uploads {len(slugs) - 1} work area(s) to opportunity {OPP} in Connect, as you.",
    }

    done = actions.run(da, plan, "issue_batch", {"batch": 1}, connect=_as_me())

    assert done["batch"] == 1 and done["connect_upload"]["sent"] == len(slugs) - 1
    assert sorted(connect.areas) == sorted(slugs)
    after = [b.get("issued_at") for b in service.batches(da.plans[plan.id].data["followup"])]
    assert after == before, "re-sending must not issue a batch"


def test_the_previewed_next_batch_number_still_issues_it(monkeypatch, connect):
    """The monitor's Run button sends back the previewed batch number for issue_batch."""
    da, plan = _study(monkeypatch)
    shown = actions.preview(plan, "issue_batch", {}, connect=_as_me())
    done = actions.run(da, plan, "issue_batch", {"batch": shown["batch"]}, connect=_as_me())
    assert done["batch"] == shown["batch"] == 2
    assert service.find_batch(da.plans[plan.id].data["followup"], 2)["issued_at"]
    assert "resend" not in done


def test_re_sending_names_the_flag_when_connect_refuses(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    connect.fail[("POST", "work_areas/bulk_create/")] = (
        404,
        {"detail": "Microplanning flag is not enabled for this opportunity."},
    )
    done = actions.run(da, plan, "issue_batch", {"batch": 1}, connect=_as_me())
    assert "microplanning flag" in done["connect_upload"]["error"] and done["handoff"]


def test_an_unknown_batch_is_refused(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    with pytest.raises(actions.ActionError, match="no batch 99"):
        actions.preview(plan, "issue_batch", {"batch": 99}, connect=_as_me())


def test_closing_takes_unvisited_households_off_the_phones(monkeypatch, connect):
    """Connect lists every opportunity's work areas together on a worker's phone, so what a closed
    study leaves assigned would turn up in the next study's list."""
    da, plan = _study(monkeypatch)
    _upload_batch_1(connect, plan)
    slugs = _batch_slugs(plan, 1)
    visited, foreign, *left = slugs
    for slug in slugs:
        connect.areas[slug].update(username="ada", status="NOT_VISITED")
    connect.areas[visited]["status"] = "EXPECTED_VISIT_REACHED"
    _elsewhere(connect, foreign)
    connect.areas[foreign].update(username="ada", status="NOT_VISITED")
    connect.add_area("HH-9999", username="ada")
    connect.areas["HH-9999"]["status"] = "NOT_VISITED"

    out = actions.run(da, plan, "close_fieldwork", connect=_as_me())

    assert out["done"] and out["connect_taken_back"]["survey"]["taken_back"] == len(left)
    assert f"{len(left)} household(s) nobody visited were taken off" in out["summary"]
    assert {s for s in slugs if connect.areas[s]["username"]} == {visited, foreign}
    assert connect.areas["HH-9999"]["username"] == "ada"


def test_a_refused_take_back_still_closes_and_says_so(monkeypatch, connect):
    da, plan = _study(monkeypatch)
    _upload_batch_1(connect, plan)
    slug = _batch_slugs(plan, 1)[0]
    connect.areas[slug].update(username="ada", status="NOT_VISITED")
    connect.fail[("PATCH", "work_areas/bulk_update/")] = (502, {"error": "HQ is down"})

    out = actions.run(da, plan, "close_fieldwork", connect=_as_me())

    assert service.recurring_block(da.plans[plan.id])["recurring"]["closed_at"]
    assert "may still be on phones" in out["summary"] and "HQ is down" in out["summary"]
