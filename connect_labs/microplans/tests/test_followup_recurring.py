"""A follow-up study run as continuous monitoring: quarters, monthly batches, back checks, Connect.

The rules these tests hold:

* every batch's blinded list, its Connect work-area CSV and the back-check team's files carry no
  group, arm, weight, source or worker (and a back check names neither the household it re-visits
  nor the enumerator it checks);
* household ids are unique across batches and quarters, and no two work areas in an opportunity
  overlap (Connect refuses an overlap above 5% of the smaller one);
* the monthly LQAS rule comes from the binomial for that month's n;
* the monitor reads the real Connect opportunities when they are set.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from django.urls import reverse
from shapely.geometry import shape
from shapely.wkt import loads as wkt_loads

from connect_labs.microplans.followup import actions, connect_visits
from connect_labs.microplans.followup import frame as ff
from connect_labs.microplans.followup import recurring, service, study, survey
from connect_labs.microplans.sampling.frame import FrameResult
from connect_labs.microplans.tests.test_followup_study import (  # noqa: F401
    GIVEAWAYS,
    INPUT_AREAS,
    _FakeDA,
    _login,
    _Plan,
    _visits,
    fake_da,
)

CFG = {"batches": 3, "treated_n": 6, "not_treated_n": 9, "exclude_quarters": 2, "backcheck_share": 0.1}


def _pin(arm, lon, lat, cluster):
    props = {"arm": arm, "sample_type": "primary", "cluster": cluster, "weight": 4.0, "geom_json": None}
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": props}


def _frame(areas, config):
    """Six clusters a ward, three pins each. Two intervention pins share a grid cell, on purpose."""
    pins = []
    for c in range(6):
        for k in range(3):
            pins.append(_pin("intervention", 7.05 + c * 0.002 + k * 0.0003, 12.05, c))
            pins.append(_pin("comparison", 7.15 + c * 0.002 + k * 0.0003, 12.05, c))
    pins.append(_pin("intervention", 7.05 + 0.00001, 12.05 + 0.00001, 0))  # same cell as cluster 0's first
    return FrameResult(
        pins_geojson={"type": "FeatureCollection", "features": pins},
        hulls_geojson={"type": "FeatureCollection", "features": []},
        stats=[],
    )


class _DA(_FakeDA):
    def write_followup(self, pid, *, work_areas, followup, psu_hulls=None, base_revision=None, state=None):
        plan = self.plans[int(pid)]
        plan.data.update(
            {"work_areas": work_areas, "followup": followup, "psu_hulls": psu_hulls, "state": state or "Borno"}
        )
        plan.data["revision"] = int(plan.data.get("revision") or 0) + 1
        return plan

    def update_followup(self, pid, *, followup, work_areas=None, base_revision=None):
        plan = self.plans[int(pid)]
        plan.data["followup"] = followup
        if work_areas is not None:
            plan.data["work_areas"] = work_areas
        plan.data["revision"] = int(plan.data.get("revision") or 0) + 1
        return plan

    def close(self):
        pass


def _recurring_plan(monkeypatch, pid=7, simulated_dates=None):
    from connect_labs.microplans import tasks

    monkeypatch.setattr("connect_labs.microplans.sampling.frame.generate_frame", _frame)
    monkeypatch.setattr("connect_labs.microplans.view_helpers._adm1_state_for", lambda areas, hulls: "Borno")
    block = study.followup_record(opportunity_id=10243, referred_path="", config=ff.FollowupConfig(), generated=None)
    block["recurring"] = {"config": recurring.recurring_config(CFG), "draw_quarter": 1}
    if simulated_dates:
        block["recurring"]["simulated_dates"] = dict(simulated_dates)
    _DA.plans = {
        pid: _Plan(
            {"mode": "followup", "input_areas": INPUT_AREAS, "followup": block, "revision": 0, "lga": "Maiduguri"},
            pid=pid,
        )
    }
    da = _DA(10242)
    tasks.generate_followup_plan(da, pid, visits_loader=lambda opp: _visits())
    return da, _DA.plans[pid]


def _next_quarter(da, plan):
    from connect_labs.microplans import tasks

    block = plan.data["followup"]
    block["recurring"]["draw_quarter"] = 1 + max(q["quarter"] for q in block["recurring"]["quarters"])
    tasks.generate_followup_plan(da, plan.id, visits_loader=lambda opp: _visits())
    return da.plans[plan.id]


def _assert_blind(text: str, key: list[dict]):
    # Connect's own column label "Work Area Group Name" is the importer's, not a study group.
    lowered = text.lower().replace("work area group name", "")
    for word in GIVEAWAYS + ("group", "enumerator", "household_id", "quarter", "batch", "sim-"):
        assert word not in lowered, f"{word!r} leaks"
    for row in key:
        assert str(row["source"]).lower() not in lowered


# --- pure: config, LQAS -------------------------------------------------------------------------


def test_the_quarter_defaults_are_the_planning_sizes():
    cfg = recurring.recurring_config({})
    assert (cfg["treated_n"], cfg["not_treated_n"], cfg["batches"]) == (105, 60, 3)
    assert cfg["target_clusters"] * cfg["primary_per_psu"] == 256  # about 255 rooftops a ward
    assert recurring.recurring_config({"batches": 0, "backcheck_share": 5})["batches"] == 1
    assert recurring.recurring_config({"backcheck_share": 5})["backcheck_share"] == 1.0


def test_the_lqas_rule_comes_from_the_binomial():
    rule = recurring.lqas_rule(19)
    assert rule["d"] == 13
    assert rule["alpha"] == pytest.approx(0.0676, abs=0.001)  # adequate month flagged
    assert rule["beta"] == pytest.approx(0.0835, abs=0.001)  # failing month passed
    assert rule["classifiable"]
    assert (
        recurring.lqas_rule(28)["d"] == 19
        and max(recurring.lqas_rule(28)["alpha"], recurring.lqas_rule(28)["beta"]) < 0.05
    )
    assert not recurring.lqas_rule(8)["classifiable"]
    assert recurring.lqas_rule(0)["d"] is None


def test_a_month_passes_fails_or_has_too_few():
    def rows(yes, no):
        answers = [{"reached": "yes", "child_under5": "yes", "received_rutf": "yes"}] * yes
        answers += [{"reached": "yes", "child_under5": "yes", "received_rutf": "no"}] * no
        return [({}, a) for a in answers]

    assert recurring.lqas_month(rows(15, 4), "treated")["status"] == "pass"
    assert recurring.lqas_month(rows(10, 9), "treated")["status"] == "fail"
    assert recurring.lqas_month(rows(4, 1), "treated")["status"] == "too_few"


# --- drawing quarters and batches ----------------------------------------------------------------


@pytest.mark.django_db
def test_quarter_one_is_drawn_and_only_batch_one_issued(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    block = plan.data["followup"]
    batches = block["recurring"]["batches"]
    assert [b["number"] for b in batches] == [1, 2, 3]
    assert [bool(b["issued_at"]) for b in batches] == [True, False, False]
    summary = block["recurring"]["quarters"][0]["summary"]
    assert summary["by_group"]["treated"] == 6 and summary["by_group"]["screened_not_treated"] == 9
    # A third of each list group, and two of each ward's six clusters, in every batch.
    for b in summary["by_batch"]:
        assert b["by_group"]["treated"] == 2 and b["by_group"]["screened_not_treated"] == 3
        assert b["by_group"]["comparison_area"] == 6
    key = block["key"]
    for rows in (recurring.batch_rows(key, 1, b) for b in (1, 2, 3)):
        clusters = {r["source"] for r in rows if r["group"] == "comparison_area"}
        assert len(clusters) == 2
    # The plan's work areas are batch 1 only, and the firm list too.
    assert {w["id"] for w in plan.data["work_areas"]} == {r["id"] for r in recurring.batch_rows(key, 1, 1)}
    assert {r["id"] for r in service.issued_firm_rows(block)} == {w["id"] for w in plan.data["work_areas"]}


@pytest.mark.django_db
def test_ids_run_on_and_work_areas_never_overlap_across_quarters(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    q1_key = list(plan.data["followup"]["key"])
    plan = _next_quarter(da, plan)
    block = plan.data["followup"]
    key = block["key"]
    ids = [r["id"] for r in key]
    assert len(ids) == len(set(ids))
    assert ids == [f"HH-{n:04d}" for n in range(1, len(ids) + 1)]
    assert [b["number"] for b in block["recurring"]["batches"]] == [1, 2, 3, 4, 5, 6]
    assert block["recurring"]["batches"][3]["issued_at"]  # quarter 2's batch 1 is issued
    # A rooftop drawn last quarter is not drawn again (same cell); the pins all repeat in the
    # fake frame, so quarter 2 has no rooftops left.
    q2 = [r for r in key if r["quarter"] == 2]
    assert not [r for r in q2 if r["group"].endswith("_area")]
    assert block["recurring"]["quarters"][1]["notes"]["dropped_recent_buildings"] > 0
    # No list case surveyed in quarter 1 is drawn in quarter 2.
    q1_sources = {r["source"] for r in q1_key if not r["group"].endswith("_area")}
    assert not q1_sources & {r["source"] for r in q2}
    # Every household, every quarter: cells distinct, polygons share no area.
    polys = [shape(recurring.cell_geometry(r["cell"])) for r in key]
    assert len({tuple(r["cell"]) for r in key}) == len(key)
    for i, a in enumerate(polys):
        for b in polys[i + 1 :]:
            assert a.intersection(b).area == 0


@pytest.mark.django_db
def test_two_households_in_one_cell_get_neighbouring_cells(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    notes = plan.data["followup"]["recurring"]["quarters"][0]["notes"]
    assert notes["moved_to_free_cell"] >= 1


@pytest.mark.django_db
def test_issuing_walks_the_batches_then_asks_for_the_next_quarter(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    assert service.issue_next_batch(da, plan)["number"] == 2
    assert service.issue_next_batch(da, da.plans[plan.id])["number"] == 3
    assert service.issue_next_batch(da, da.plans[plan.id]) is None
    block = da.plans[plan.id].data["followup"]
    assert len(service.issued_firm_rows(block)) == len(block["key"])


# --- the files the field teams get --------------------------------------------------------------


def _csv_rows(text):
    return list(csv.DictReader(io.StringIO(text)))


@pytest.mark.django_db
def test_a_batchs_files_are_blind_and_importable(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    block = plan.data["followup"]
    rows = service.batch_key_rows(block, service.find_batch(block, 1))
    text, missing = service.connect_csv(plan, rows)
    assert missing == []
    parsed = _csv_rows(text)
    assert len(parsed) == len(rows)
    assert list(parsed[0])[:9] == [
        "Area Slug",
        "Ward",
        "Centroid",
        "Boundary",
        "Building Count",
        "Expected Visit Count",
        "Target Population",
        "LGA",
        "State",
    ]
    assert {p["Area Slug"] for p in parsed} == {r["id"] for r in rows}
    for p in parsed:
        geom = wkt_loads(p["Boundary"])
        assert geom.geom_type == "Polygon" and geom.is_valid
        assert p["LGA"] == "Maiduguri" and p["State"] == "Borno"
        assert p["Ward"] in ("Gwale", "Dala")
    # Ward names are on every row, so "intervention"/"comparison" can't be inferred from a label.
    _assert_blind(text.replace("Gwale", "").replace("Dala", ""), block["key"])
    households = service.households_csv(recurring.firm_rows_for(rows))
    assert households.splitlines()[0] == "id,lat,lon"
    _assert_blind(households, block["key"])


# --- back checks --------------------------------------------------------------------------------


def _record_survey(plan, completion=1.0, seed=3, batch=None):
    block = plan.data["followup"]
    rows = service.issued_key_rows(block)
    if batch is not None:
        rows = [r for r in rows if r["batch"] == batch]
    visits = recurring.simulate_survey_visits(rows, seed=seed, completion=completion, days=5)
    service.record_visits(program_id=10242, plan=plan, firm="f", visits=visits, synthetic=True)
    return visits


@pytest.mark.django_db
def test_back_checks_are_a_share_of_completed_visits_and_one_per_enumerator(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    visits = _record_survey(plan)
    reached = [v for v in visits if v["answers"]["reached"] == "yes"]
    drawn = service.draw_backchecks(da, plan)
    rows = drawn["rows"]
    assert drawn["draw"] == 1 and len(rows) == max(len({v["enumerator"] for v in reached}), -(-len(reached) // 10))
    assert all(r["id"].startswith("BC-") for r in rows)
    assert {r["household_id"] for r in rows} <= {v["household_id"] for v in reached}
    assert all(r["enumerator"].startswith("sim-enumerator-") for r in rows)
    # Nothing new until more is completed; a new batch gets its own share.
    plan = da.plans[plan.id]
    assert service.draw_backchecks(da, plan)["rows"] == []
    service.issue_next_batch(da, plan)
    plan = da.plans[plan.id]
    _record_survey(plan, batch=2)
    second = service.draw_backchecks(da, da.plans[plan.id])
    assert second["draw"] == 2 and {r["batch"] for r in second["rows"]} == {2}
    ids = [r["id"] for r in da.plans[plan.id].data["followup"]["backcheck_key"]]
    assert len(ids) == len(set(ids))


@pytest.mark.django_db
def test_the_back_check_teams_files_name_no_household_enumerator_or_group(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    _record_survey(plan)
    rows = service.draw_backchecks(da, plan)["rows"]
    plan = da.plans[plan.id]
    block = plan.data["followup"]
    text, missing = service.connect_csv(plan, service.backcheck_work_rows(block, rows))
    households = service.households_csv(recurring.firm_rows_for(rows))
    for payload in (text, households):
        _assert_blind(payload.replace("Gwale", "").replace("Dala", ""), block["key"])
        assert "HH-" not in payload
    assert {p["Area Slug"] for p in _csv_rows(text)} == {r["id"] for r in rows}


# --- monitoring ---------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_monitor_pools_the_last_three_batches_and_flags_each_month(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    for _ in range(2):
        service.issue_next_batch(da, da.plans[plan.id])
    plan = _next_quarter(da, da.plans[plan.id])
    _record_survey(plan)
    result = service.owner_monitor(plan)
    assert result["recurring"] is True and result["source"] == "labs"
    assert result["rolling"]["batches"] == [2, 3, 4]
    assert [m["number"] for m in result["months"]] == [1, 2, 3, 4]
    flags = result["months"][0]["lqas"]
    assert {f["group"] for f in flags} == {"treated", "screened_not_treated"}
    assert all(f["status"] in ("pass", "fail", "too_few") for f in flags)
    assigned = sum(g["assigned"] for g in result["groups"])
    key = plan.data["followup"]["key"]
    assert assigned == sum(1 for r in key if (r["quarter"], r["batch"]) in {(1, 2), (1, 3), (2, 1)})


@pytest.mark.django_db
def test_back_check_agreement_flags_the_enumerator_who_disagrees(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    _record_survey(plan)
    rows = service.draw_backchecks(da, plan, share=1.0)["rows"]
    plan = da.plans[plan.id]
    survey_by_id = recurring.latest_visits(service.study_visits(plan)["survey"])
    careless = next(r for r in rows if r["enumerator"])["enumerator"]
    bc_visits = []
    for r in rows:
        original = survey_by_id[r["household_id"]]["answers"]
        answers = {"reached": "yes", "child_under5": original["child_under5"]}
        if r["enumerator"] == careless:
            answers["child_under5"] = "no" if original["child_under5"] == "yes" else "yes"
        bc_visits.append(
            {"household_id": r["id"], "visited_at": datetime.now(timezone.utc).isoformat(), "answers": answers}
        )
    service.record_backcheck_visits(program_id=10242, plan=plan, firm="bc", visits=bc_visits, synthetic=True)
    result = service.owner_monitor(plan)["backchecks"]
    by_name = {e["enumerator"]: e for e in result["enumerators"]}
    assert by_name[careless]["flag"] is True
    assert by_name[careless]["questions"][0]["share"] == 0
    assert result["revisited"] == len(rows)
    for name, e in by_name.items():
        if name != careless and e["overall"]["n"]:
            assert e["flag"] is False and e["overall"]["share"] == 1


def test_connect_visits_are_read_from_the_forms_top_level_fields():
    rows = [
        {
            "username": "enum-a",
            "visit_date": "2027-01-10",
            "form_json": {
                "form": {
                    "household_id": "hh-0003",
                    "gps": "11.8 13.1 0 5",
                    "reached": "yes",
                    "child_under5": "yes",
                    "child_screened": "yes",
                    "referred": "no",
                    "received_rutf": "dont_know",
                    "satisfaction": "4",
                }
            },
        },
        {
            "username": "enum-b",
            "visit_date": "2027-01-11",
            "work_area": "HH-0004",
            "form_json": {"form": {"reached": "no"}},
        },
        {"username": "enum-c", "visit_date": "2027-01-11", "form_json": {"form": {"reached": "yes"}}},
    ]
    out = connect_visits.survey_visits(rows)
    assert [v["household_id"] for v in out] == ["HH-0003", "HH-0004"]
    assert out[0]["enumerator"] == "enum-a"
    assert out[0]["answers"] == {
        "reached": "yes",
        "child_under5": "yes",
        "screened": "yes",
        "referred": "no",
        "received_rutf": "dont_know",
        "satisfaction": "4",
    }
    bc = connect_visits.backcheck_visits(
        [
            {
                "username": "bc-1",
                "form_json": {"form": {"household_id": "BC-0001", "bc_reached": "yes", "bc_child_screened": "no"}},
            }
        ]
    )
    assert bc[0]["answers"] == {"reached": "yes", "screened": "no"}


@pytest.mark.django_db
def test_the_monitor_reads_the_connect_opportunities_when_set(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    service.set_connect(da, plan, survey_opportunity_id=5001, backcheck_opportunity_id=5002)
    plan = da.plans[plan.id]
    hid = service.issued_key_rows(plan.data["followup"])[0]["id"]
    loaded = []

    def loader(opp):
        loaded.append(opp)
        if opp == 5001:
            form = {"household_id": hid, "reached": "yes", "child_under5": "yes", "child_screened": "yes"}
            return [{"username": "enum-a", "visit_date": "2027-01-10", "form_json": {"form": form}}]
        return []

    result = service.owner_monitor(plan, loader)
    assert loaded == [5001, 5002]
    assert result["source"] == "connect" and result["total"]["visited"] == 1
    service.issue_next_batch(da, plan)  # the first batch is over: its back checks can be drawn
    plan = da.plans[plan.id]
    drawn = service.draw_backchecks(da, plan, visits_loader=loader)
    assert [r["household_id"] for r in drawn["rows"]] == [hid] and drawn["rows"][0]["enumerator"] == "enum-a"

    def broken(opp):
        raise RuntimeError("403")

    failed = service.owner_monitor(da.plans[plan.id], broken)
    assert failed["errors"] and failed["total"]["visited"] == 0
    # The monitor can show what it has, but a draw or a dataset from a failed read would be wrong.
    for step in (
        lambda p: service.draw_backchecks(da, p, visits_loader=broken),
        lambda p: actions.preview(p, "draw_backchecks", visits_loader=broken, check_connect=False),
        lambda p: service.require_read(service.study_visits(p, broken)),
    ):
        with pytest.raises((service.FollowupFieldworkError, actions.ActionError), match="Could not read opportunity"):
            step(da.plans[plan.id])


# --- views and tools ----------------------------------------------------------------------------


@pytest.mark.django_db
def test_batch_downloads_serve_the_issued_batches_only(client, django_user_model, monkeypatch, fake_da):  # noqa: F811
    _login(client, django_user_model)
    da, plan = _recurring_plan(monkeypatch)
    fake_da.plans[plan.id] = plan
    url = reverse("microplans:program_followup_batch_download", args=[10242, plan.id, "batch", 1, "work_areas"])
    resp = client.get(url)
    assert resp.status_code == 200 and resp["X-Microplan-Connect-Ready"] == "true"
    text = resp.content.decode()
    n = len(recurring.batch_rows(plan.data["followup"]["key"], 1, 1))
    assert resp["X-Followup-Rows"] == str(n) and len(_csv_rows(text)) == n
    resp = client.get(url.replace("/work_areas.csv", "/households.csv"))
    assert resp.content.decode().splitlines()[0] == "id,lat,lon"
    unissued = reverse("microplans:program_followup_batch_download", args=[10242, plan.id, "batch", 2, "work_areas"])
    assert client.get(unissued).status_code == 404
    firm = client.get(reverse("microplans:program_followup_download", args=[10242, plan.id, "firm"]))
    assert len(firm.content.decode().strip().splitlines()) == n + 1


@pytest.mark.django_db
def test_the_monitor_page_shows_months_and_back_checks(client, django_user_model, monkeypatch, fake_da):  # noqa: F811
    _login(client, django_user_model)
    da, plan = _recurring_plan(monkeypatch)
    fake_da.plans[plan.id] = plan
    _record_survey(plan)
    service.draw_backchecks(da, plan)
    page = client.get(reverse("microplans:program_followup_monitor", args=[10242, plan.id]))
    assert page.status_code == 200
    html = page.content.decode()
    for text in ("Continuous monitoring", "Monthly alarms (LQAS)", "Back checks by enumerator", "sim-enumerator-"):
        assert text in html


@pytest.fixture
def recurring_tools(monkeypatch, db):
    from connect_labs.mcp.tools import microplans_followup as tools
    from connect_labs.solicitations.tests.factories import make_user

    da, plan = _recurring_plan(monkeypatch)
    monkeypatch.setattr(tools, "_require_program_access", lambda user, program_id: None)
    monkeypatch.setattr(tools, "_data_access", lambda user, program_id: da)
    from connect_labs.labs.synthetic import local_records_backend as lrb

    monkeypatch.setattr(lrb, "is_labs_only_program_id", lambda pid: int(pid) == 10242)
    monkeypatch.setattr(lrb, "is_labs_only_opportunity_id", lambda pid: False)
    return {"da": da, "plan": plan, "user": make_user("owner-rec")}


def _call(user, name, args):
    from connect_labs.mcp.testing import call_tool, mint_token

    return call_tool(mint_token(user, name="t")[1], name, args)["result"]


@pytest.mark.django_db
def test_the_batch_tool_returns_the_csv_and_the_urls(recurring_tools):
    user, plan = recurring_tools["user"], recurring_tools["plan"]
    body = _call(user, "microplans_followup_batch", {"program_id": 10242, "plan_id": plan.id})["structuredContent"]
    assert body["batch"] == 1 and body["households"] == len(_csv_rows(body["work_areas_csv"]))
    assert body["urls"]["work_areas_csv"].endswith("/followup/batch/1/work_areas.csv")
    key = plan.data["followup"]["key"]
    _assert_blind(body["work_areas_csv"].replace("Gwale", "").replace("Dala", ""), key)
    _assert_blind(body["households_csv"], key)


@pytest.mark.django_db
def test_simulated_fieldwork_and_back_checks_through_the_tools(recurring_tools):
    user, plan = recurring_tools["user"], recurring_tools["plan"]
    args = {"program_id": 10242, "plan_id": plan.id}
    sim = _call(user, "microplans_followup_simulate_visits", args)["structuredContent"]
    assert sim["recorded"] > 0 and sim["firm"] == "simulated-firm"
    drawn = _call(user, "microplans_followup_draw_backchecks", args)["structuredContent"]
    again = _call(user, "microplans_followup_draw_backchecks", args)["structuredContent"]
    assert again["backchecks"] == 0 and "has its share" in again["note"]
    assert all(r["do_not_send"] and r["do_by"] for r in drawn["organisation_list"])
    assert drawn["backchecks"] >= 1 and drawn["draw"] == 1
    _assert_blind(drawn["households_csv"], plan.data["followup"]["key"])
    sim = _call(user, "microplans_followup_simulate_visits", args)["structuredContent"]
    assert sim["backchecks"]["recorded"] >= 0
    monitor = _call(user, "microplans_followup_monitor", args)["structuredContent"]
    assert monitor["recurring"] and monitor["months"][0]["number"] == 1
    listed = _call(user, "microplans_followup_backchecks", args)["structuredContent"]
    assert listed["draws"][0]["draw"] == 1
    issued = _call(user, "microplans_followup_issue_batch", args)["structuredContent"]
    assert issued["batch"] == 2


@pytest.mark.django_db
def test_simulated_fieldwork_dates_a_synthetic_call_before_it(monkeypatch, db):
    from connect_labs.solicitations.tests.factories import grant, make_call, make_org, make_response, make_user

    org = make_org("owner-org-2")
    owner = make_user("owner-2")
    grant(owner, org)
    call = make_call(org, listed=False, source_plan_ids=[77])
    response = make_response(call, None, llo_entity=make_org("firm-2"), synthetic=True)
    response.status = "awarded"
    response.awarded_at = datetime.now(timezone.utc)
    response.submission_date = datetime.now(timezone.utc)
    response.save()
    start = datetime.now(timezone.utc) - timedelta(days=12)
    out = service.backdate_synthetic_call(77, start)
    assert out["changed"] is True
    response.refresh_from_db()
    call.refresh_from_db()
    assert response.submission_date < start and response.awarded_at < start
    assert call.published_on < response.submission_date.date()
    assert call.application_deadline < start.date()

    real = make_call(org, listed=False, source_plan_ids=[78])
    make_response(real, None, llo_entity=make_org("firm-3"), synthetic=False)
    assert service.backdate_synthetic_call(78, start)["changed"] is False


def test_nothing_new_here_leaks_through_plan_json(monkeypatch):
    block = {"key": [1], "firm": [2], "backcheck_key": [3], "recurring": {"batches": []}}
    assert set(study.public_followup(block)) == {"recurring"}
    assert json.dumps(survey.KEY_FIELDS)
    _ = SimpleNamespace


# --- as of: the study as it stood at an earlier moment (time-based simulations) ----------------


def _dated_survey(plan, start, days, seed=5):
    rows = service.issued_key_rows(plan.data["followup"])
    visits = recurring.simulate_survey_visits(rows, seed=seed, completion=1.0, days=days, start=start)
    service.record_visits(program_id=10242, plan=plan, firm="f", visits=visits, synthetic=True)
    return visits


def test_as_of_parses_a_day_as_its_end_and_refuses_junk():
    end = service.parse_as_of("2026-11-16")
    assert (end.hour, end.minute, end.tzinfo is not None) == (23, 59, True)
    assert service.parse_as_of("") is None
    with pytest.raises(service.FollowupFieldworkError):
        service.parse_as_of("last tuesday")
    assert service.at_or_before("2026-11-16T10:00:00+00:00", end)
    assert not service.at_or_before("2026-11-17", end)
    assert not service.at_or_before(None, end)  # undated: cannot be placed in time
    assert service.at_or_before(None, None)


@pytest.mark.django_db
def test_simulated_dates_stamp_the_quarter_and_the_first_issue(monkeypatch):
    da, plan = _recurring_plan(
        monkeypatch,
        simulated_dates={
            "drawn_at": "2026-11-02T09:00:00+00:00",
            "first_batch_issued_at": "2026-11-15T09:00:00+00:00",
        },
    )
    rec_block = plan.data["followup"]["recurring"]
    assert rec_block["quarters"][0]["drawn_at"] == "2026-11-02T09:00:00+00:00"
    assert rec_block["batches"][0]["issued_at"] == "2026-11-15T09:00:00+00:00"
    assert "simulated_dates" not in rec_block


@pytest.mark.django_db
def test_a_simulation_can_hold_batch_one_and_issue_it_at_its_own_frame(monkeypatch):
    da, plan = _recurring_plan(
        monkeypatch, simulated_dates={"drawn_at": "2026-11-06T09:00:00+00:00", "hold_first_batch": True}
    )
    assert all(b["issued_at"] is None for b in plan.data["followup"]["recurring"]["batches"])
    assert service.owner_monitor(plan)["total"]["assigned"] == 0
    issued = service.issue_next_batch(da, plan, at=service.parse_as_of("2026-11-20T09:00:00+00:00"))
    assert issued["number"] == 1 and issued["issued_at"].startswith("2026-11-20")
    assert service.owner_monitor(da.plans[plan.id])["total"]["assigned"] > 0


def test_the_monitor_has_no_as_of_any_more(monkeypatch):
    # Earlier moments are saved runs of the followup_monitor workflow, never a date filter.
    import inspect

    assert "as_of" not in inspect.signature(service.owner_monitor).parameters
    assert not hasattr(service, "plan_json_as_of")


@pytest.mark.django_db
def test_a_draw_at_a_simulated_moment_sees_only_the_visits_done_by_then(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    _dated_survey(plan, datetime(2026, 11, 16, tzinfo=timezone.utc), days=10)
    at = service.parse_as_of("2026-11-17")
    drawn = service.draw_backchecks(da, plan, at=at, share=1.0)
    done_by_then = {
        v["household_id"]
        for v in service.visits_as_of(service.plan_visits(plan.id), at)
        if v["answers"].get("reached") == "yes"
    }
    assert {r["household_id"] for r in drawn["rows"]} <= done_by_then
    assert all(r["drawn_at"] == at.isoformat() for r in drawn["rows"])


def test_dated_back_check_visits_come_after_their_own_draw():
    rows = [
        {
            "id": f"BC-{i:04d}",
            "household_id": f"HH-{i:04d}",
            "lat": 0,
            "lon": 0,
            "enumerator": "e",
            "drawn_at": "2026-11-20T10:00:00+00:00",
        }
        for i in range(1, 30)
    ]
    out = recurring.simulate_backcheck_visits(
        rows, {}, seed=2, start=datetime(2026, 1, 1, tzinfo=timezone.utc), after_draw=True
    )
    assert out and all("2026-11-21" <= v["visited_at"][:10] <= "2026-11-23" for v in out)


@pytest.mark.django_db
def test_the_monitor_data_is_the_pages_content_as_json(client, django_user_model, monkeypatch, fake_da):  # noqa: F811
    _login(client, django_user_model)
    da, plan = _recurring_plan(monkeypatch)
    fake_da.plans[plan.id] = plan
    _dated_survey(plan, datetime(2026, 11, 16, tzinfo=timezone.utc), days=14)
    service.draw_backchecks(da, plan)
    data = client.get(reverse("microplans:program_followup_monitor_data", args=[10242, plan.id]))
    assert data.status_code == 200
    body = data.json()
    assert body["plan"]["id"] == plan.id and body["recurring"] is True
    assert {g["group"] for g in body["groups"]} >= {"treated", "screened_not_treated"}
    assert body["months"][0]["number"] == 1 and body["backchecks"]["drawn"] >= 1
    assert body["urls"]["monitor"] == reverse("microplans:program_followup_monitor", args=[10242, plan.id])
    html = client.get(reverse("microplans:program_followup_monitor", args=[10242, plan.id])).content.decode()
    assert f"{body['monitor']['total']['visited']} <span" in html  # the page draws the same numbers
    # ?as_of= is gone: it is ignored, never a filter.
    later = client.get(
        reverse("microplans:program_followup_monitor_data", args=[10242, plan.id]) + "?as_of=2000-01-01"
    )
    assert later.json()["monitor"]["total"] == body["monitor"]["total"]


@pytest.mark.django_db
def test_simulated_visits_step_forward_with_until(recurring_tools):
    user, plan = recurring_tools["user"], recurring_tools["plan"]
    args = {"program_id": 10242, "plan_id": plan.id, "start_date": "2026-11-16", "days": 14, "completion": 1.0}
    first = _call(user, "microplans_followup_simulate_visits", {**args, "until": "2026-11-19"})["structuredContent"]
    early = {(v["household_id"], v["visited_at"]) for v in service.plan_visits(plan.id)}
    assert early and all(when[:10] <= "2026-11-19" for _hh, when in early)
    second = _call(user, "microplans_followup_simulate_visits", {**args, "until": "2026-11-26"})["structuredContent"]
    later = {(v["household_id"], v["visited_at"]) for v in service.plan_visits(plan.id)}
    assert second["recorded"] > first["recorded"]
    assert early < later  # stepping time forward only adds visits; the earlier ones are the same
    refused = _call(
        user, "microplans_followup_simulate_visits", {"program_id": 10242, "plan_id": plan.id, "until": "2026-11-19"}
    )
    assert refused.get("isError")


@pytest.mark.django_db
def test_a_followup_monitor_saved_run_freezes_the_monitor(monkeypatch, fake_da):  # noqa: F811
    from connect_labs.workflow.templates import TEMPLATES, build_snapshot_for_template

    template = TEMPLATES["followup_monitor"]
    assert template["supports_saved_runs"] and callable(template["build_snapshot"])
    da, plan = _recurring_plan(monkeypatch)
    fake_da.plans[plan.id] = plan
    _dated_survey(plan, datetime(2026, 11, 16, tzinfo=timezone.utc), days=4)
    snap = build_snapshot_for_template(
        "followup_monitor",
        pipelines={},
        state={"plan_id": plan.id, "note": "W2 D5"},
        opportunity_id=None,
        program_id=10242,
    )
    frozen = snap["state"]["monitor"]
    assert snap["state"]["plan_id"] == plan.id and snap["state"]["note"] == "W2 D5"
    assert frozen["monitor"]["total"]["visited"] > 0 and frozen["months"][0]["number"] == 1
    json.dumps(snap)  # stored as a labs record: plain JSON
    visited_then = frozen["monitor"]["total"]["visited"]
    _dated_survey(plan, datetime(2026, 11, 20, tzinfo=timezone.utc), days=10, seed=9)  # time moves on
    assert snap["state"]["monitor"]["monitor"]["total"]["visited"] == visited_then
    with pytest.raises(ValueError):
        build_snapshot_for_template("followup_monitor", pipelines={}, state={}, opportunity_id=None, program_id=10242)


@pytest.mark.django_db
def test_simulated_dates_are_for_synthetic_programmes_only(recurring_tools, monkeypatch):
    from connect_labs.labs.synthetic import local_records_backend as lrb

    user, plan = recurring_tools["user"], recurring_tools["plan"]
    args = {"program_id": 10242, "plan_id": plan.id, "at": "2026-11-25"}
    issued = _call(user, "microplans_followup_issue_batch", args)["structuredContent"]
    assert issued["batch"] == 2
    batch2 = recurring_tools["da"].plans[plan.id].data["followup"]["recurring"]["batches"][1]
    assert batch2["issued_at"].startswith("2026-11-25")
    monkeypatch.setattr(lrb, "is_labs_only_program_id", lambda pid: False)
    refused = _call(user, "microplans_followup_issue_batch", args)
    assert refused.get("isError")


# --- replaying a simulation ----------------------------------------------------------------------


def _replayable(monkeypatch):
    dates = {"drawn_at": "2026-10-26T00:00:00+00:00", "hold_first_batch": True}
    return _recurring_plan(monkeypatch, simulated_dates=dates)


@pytest.mark.django_db
def test_a_simulated_study_rewinds_to_a_day_and_replays_the_same(recurring_tools, monkeypatch):
    from connect_labs.microplans.models import FollowupVisit

    da, plan = _replayable(monkeypatch)
    user, args = recurring_tools["user"], {"program_id": 10242, "plan_id": plan.id}
    key = [dict(r) for r in plan.data["followup"]["key"]]

    def act(action, at):
        body = _call(user, "microplans_followup_action", {**args, "action": action, "at": at, "run": True})
        assert not body.get("isError"), body

    def simulate(until):
        sim = {**args, "seed": 3, "start_date": "2026-11-10", "until": until}
        _call(user, "microplans_followup_simulate_visits", sim)

    def play():
        act("issue_batch", "2026-11-09")
        act("assign", "2026-11-09")
        simulate("2026-11-16")
        act("draw_backchecks", "2026-11-16")
        act("assign_backchecks", "2026-11-16")
        act("issue_batch", "2026-11-16")
        act("assign", "2026-11-16")
        simulate("2026-12-05")
        act("close_fieldwork", "2026-12-05")
        block = da.plans[plan.id].data["followup"]
        visits = FollowupVisit.objects.filter(plan_id=plan.id).order_by("household_id")
        return (
            [b["issued_at"] for b in block["recurring"]["batches"]],
            block["backcheck_key"],
            [(v.household_id, v.enumerator, v.visited_at, v.answers) for v in visits],
        )

    first = play()
    assert first[1] and any(h.startswith("BC-") for h, *_ in first[2])
    body = _call(user, "microplans_followup_rewind", {**args, "to": "2026-11-08"})["structuredContent"]
    assert body["before"]["issued_batches"] == 2 and body["before"]["closed_at"]
    assert body["after"] == {"issued_batches": 0, "assigned_batches": 0, "backchecks": 0, "closed_at": None}
    assert not FollowupVisit.objects.filter(plan_id=plan.id).exists()
    assert da.plans[plan.id].data["followup"]["key"] == key  # the same households
    assert play() == first

    # Part way: week one's work stays, everything after it goes.
    body = _call(user, "microplans_followup_rewind", {**args, "to": "2026-11-14"})["structuredContent"]
    assert body["after"]["issued_batches"] == body["after"]["assigned_batches"] == 1
    kept = FollowupVisit.objects.filter(plan_id=plan.id)
    assert kept.exists() and all(v.visited_at.date().isoformat() <= "2026-11-14" for v in kept)


@pytest.mark.django_db
def test_a_study_with_real_fieldwork_is_never_rewound(recurring_tools, monkeypatch):
    from connect_labs.labs.synthetic import local_records_backend as lrb
    from connect_labs.microplans.models import FollowupVisit

    da, plan = _replayable(monkeypatch)
    user, args = recurring_tools["user"], {"program_id": 10242, "plan_id": plan.id, "to": "2026-11-08"}
    assert _call(user, "microplans_followup_rewind", {**args, "to": "2026-10-01"})["isError"]  # before the draw
    visit = FollowupVisit.objects.create(
        program_id=10242, plan_id=plan.id, household_id="HH-0001", visited_at="2026-11-20T09:00:00+00:00"
    )
    assert _call(user, "microplans_followup_rewind", args)["isError"]
    visit.delete()
    da.plans[plan.id].data["followup"]["connect"] = {"survey_opportunity_id": 2586}
    assert _call(user, "microplans_followup_rewind", args)["isError"]
    da.plans[plan.id].data["followup"]["connect"] = {}
    monkeypatch.setattr(lrb, "is_labs_only_program_id", lambda pid: False)
    assert _call(user, "microplans_followup_rewind", args)["isError"]


@pytest.mark.django_db
def test_a_refresh_says_when_the_visits_were_read_and_when_it_reused_them(recurring_tools, monkeypatch):
    """A refresh reuses a copy read in the last five minutes; an agent once polled it for want of being told."""
    from datetime import timedelta

    from django.utils import timezone as dj_timezone

    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.integrations.connect.export_client import ExportAPIClient
    from connect_labs.mcp.tools import microplans_followup as tools

    da, plan, user = recurring_tools["da"], recurring_tools["plan"], recurring_tools["user"]
    service.set_connect(da, plan, survey_opportunity_id=5001)
    monkeypatch.setattr(tools, "require_connect_token", lambda user: "t")
    walks = []

    def walk(self, *a, **k):
        walks.append(1)
        yield [{"id": len(walks), "username": "enum-a", "visit_date": "2027-01-10", "form_json": {"form": {}}}]

    monkeypatch.setattr(ExportAPIClient, "paginate", walk)
    args = {"program_id": 10242, "plan_id": plan.id, "refresh": True}
    first = _call(user, "microplans_followup_monitor", args)["structuredContent"]
    (read,) = first["reads"]
    assert read["opportunity_id"] == 5001 and read["reused"] is False and "refresh_again_at" not in read

    again = _call(user, "microplans_followup_monitor", args)["structuredContent"]["reads"][0]
    assert len(walks) == 1  # the copy was reused, and the answer says so
    assert again["reused"] is True and again["read_at"] == read["read_at"]
    due = datetime.fromisoformat(read["read_at"]) + timedelta(minutes=5)
    assert datetime.fromisoformat(again["refresh_again_at"]) == due
    assert (
        "refresh_again_at"
        in _call(user, "microplans_followup_dataset", {k: args[k] for k in ("program_id", "plan_id")})[
            "structuredContent"
        ]["reads"][0]
    )

    RawVisitCache.objects.update(created_at=dj_timezone.now() - timedelta(minutes=6))
    assert _call(user, "microplans_followup_monitor", args)["structuredContent"]["reads"][0]["reused"] is False
    assert len(walks) == 2
