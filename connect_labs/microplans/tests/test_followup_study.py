"""The follow-up study mode: generating a plan, and the blinding rule.

Blinding rule: a follow-up plan's work areas, its Connect-import CSV, its solicitation snapshot
and anything else the survey firm sees carry no group, arm, weight or source. Only the key does,
and the key stays labs-side (a download on the plan page, never in ``plan_to_json``).
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from django.urls import reverse

from connect_labs.microplans.followup import frame as ff
from connect_labs.microplans.followup import study
from connect_labs.microplans.sampling.frame import FrameResult

# Two side-by-side 0.1° squares: the intervention ward (x 7.0–7.1) and the comparison ward (7.1–7.2).
INTERVENTION = {"type": "Polygon", "coordinates": [[[7.0, 12.0], [7.1, 12.0], [7.1, 12.1], [7.0, 12.1], [7.0, 12.0]]]}
COMPARISON = {"type": "Polygon", "coordinates": [[[7.1, 12.0], [7.2, 12.0], [7.2, 12.1], [7.1, 12.1], [7.1, 12.0]]]}
INPUT_AREAS = [
    {"kind": "admin_boundary", "name": "Gwale", "arm": "intervention", "geometry": INTERVENTION},
    {"kind": "admin_boundary", "name": "Dala", "arm": "comparison", "geometry": COMPARISON},
]

# Words and values that would tell the firm which group a household is in.
GIVEAWAYS = ("treated", "screened", "intervention", "comparison", "control", "arm", "weight", "psu", "source")


def _visit(entity, worker, outcome, lon, lat=12.05, date="2026-10-01"):
    form = {"form": {"anthropometric_appetite": {"muac_measurement": {"muac_qualifies": outcome}}}}
    return {
        "entity_id": entity,
        "username": worker,
        "visit_date": date,
        "location": f"{lat} {lon} 0 5",
        "form_json": form,
    }


def _visits():
    visits = [_visit(f"case-t{i}", "w1", "yes", 7.02 + i * 0.001) for i in range(12)]
    visits += [_visit(f"case-n{i}", f"w{i % 3}", "no", 7.03 + i * 0.0005) for i in range(60)]
    # Screened outside the intervention ward: in the comparison ward, and far away.
    visits += [_visit("case-out1", "w1", "yes", 7.15), _visit("case-out2", "w2", "no", 8.5)]
    return visits


def _pin(arm, lon, cluster):
    props = {"arm": arm, "sample_type": "primary", "cluster": cluster, "weight": 3.5, "geom_json": None}
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, 12.05]}, "properties": props}


def _fake_frame(areas, config):
    arms = sorted({a["arm"] for a in areas})
    assert arms == ["comparison", "intervention"]  # both wards go to the sampler, in one call
    pins = [_pin("intervention", 7.05 + i * 0.001, i % 3) for i in range(9)]
    pins += [_pin("comparison", 7.15 + i * 0.001, i % 3) for i in range(9)]
    alt = _pin("comparison", 7.16, 0)
    alt["properties"]["sample_type"] = "alternate"
    hull = {"type": "Feature", "geometry": INTERVENTION, "properties": {"arm": "intervention", "cluster": 0}}
    return FrameResult(
        pins_geojson={"type": "FeatureCollection", "features": pins + [alt]},
        hulls_geojson={"type": "FeatureCollection", "features": [hull]},
        stats=[{"arm": "intervention"}, {"arm": "comparison"}],
    )


def _generate(visits=None, input_areas=INPUT_AREAS, **config):
    return study.generate(
        _visits() if visits is None else visits,
        input_areas,
        resolve_boundary=lambda bid: None,
        frame_fn=_fake_frame,
        frame_config=SimpleNamespace(),
        config=ff.FollowupConfig(not_treated_n=config.pop("not_treated_n", 20), **config),
    )


def test_generate_draws_the_four_groups_from_inside_the_intervention_ward():
    out = _generate()
    summary = out["summary"]
    assert summary["by_group"] == {
        "treated": 12,  # census: every referred child screened inside the ward
        "screened_not_treated": 20,
        "intervention_area": 9,
        "comparison_area": 9,  # the alternate is not a survey target
    }
    assert summary["total"] == 50 == len(out["work_areas"]) == len(out["firm"]) == len(out["key"])
    assert summary["frame"]["screened_in_ward"] == 72
    assert summary["frame"]["referred_in_ward"] == 12
    assert summary["frame"]["dropped"]["outside_intervention_ward"] == 2
    assert {r["source"] for r in out["key"] if r["group"] == "treated"} == {f"case-t{i}" for i in range(12)}


def test_the_key_maps_every_firm_id_to_its_group_and_point():
    out = _generate()
    firm = {r["id"]: r for r in out["firm"]}
    for row in out["key"]:
        assert (row["lat"], row["lon"]) == (firm[row["id"]]["lat"], firm[row["id"]]["lon"])
        assert row["group"] in ff.GROUPS and row["weight"] > 0


def test_the_same_inputs_give_the_same_households():
    assert _generate()["key"] == _generate()["key"]


def test_work_areas_carry_only_an_id_and_a_point():
    out = _generate()
    ids = [r["id"] for r in out["firm"]]
    assert [w["id"] for w in out["work_areas"]] == ids
    for wa in out["work_areas"]:
        assert wa["arm"] == "" and wa["properties"] == {}
        assert wa["work_area_group"] in ("Gwale", "Dala")
        assert wa["geometry"]["type"] == "Polygon"
    # Every household is drawn the same size: a footprint would give the area groups away.
    from shapely.geometry import shape

    areas = [shape(w["geometry"]).area for w in out["work_areas"]]
    assert max(areas) / min(areas) < 1.001  # equal squares, float noise aside


def test_the_firm_list_has_only_id_lat_lon():
    for row in _generate()["firm"]:
        assert set(row) == {"id", "lat", "lon"}
        assert row["id"].startswith("HH-")


def test_a_study_without_a_comparison_ward_is_refused():
    with pytest.raises(study.FollowupError, match="comparison"):
        _generate(input_areas=INPUT_AREAS[:1])


def test_a_study_whose_visits_lie_elsewhere_is_refused_with_the_reason():
    visits = [_visit("c1", "w1", "yes", 9.0)]
    with pytest.raises(study.FollowupError, match="inside the intervention ward"):
        _generate(visits=visits)


def test_the_outcome_path_and_config_are_parsed_and_clamped():
    assert study.parse_path("") == ff.DEFAULT_REFERRED_PATH
    assert study.parse_path("form.a.b") == ("form", "a", "b")
    config = study.config_from_payload({"treated_census_max": "-5", "not_treated_n": "oops", "seed": 7})
    assert config.treated_census_max == 0 and config.not_treated_n == 200 and config.seed == 7


# --- the blinding rule, at every surface the firm can reach --------------------------------


def _assert_blind(text: str, key: list[dict]):
    lowered = text.lower()
    for word in GIVEAWAYS:
        assert word not in lowered, f"{word!r} leaks"
    for row in key:
        assert row["source"].lower() not in lowered, f"source {row['source']!r} leaks"


def test_the_connect_import_csv_is_blind():
    from connect_labs.microplans.core import plan as plan_lib
    from connect_labs.microplans.core.workarea import to_csv_rows

    out = _generate()
    rows = to_csv_rows(plan_lib.to_workarea_payloads(out["work_areas"], lga="Kano Municipal", state="Kano"))
    assert len(rows) == len(out["firm"])
    _assert_blind(json.dumps(rows), out["key"])


class _Plan:
    def __init__(self, data, pid=9):
        self.id, self.name, self.region = pid, "RUTF follow-up", "Gwale"
        self.data = data

    @property
    def mode(self):
        return self.data.get("mode")

    @property
    def work_areas(self):
        return self.data.get("work_areas", [])


def _followup_plan():
    out = _generate()
    record = study.followup_record(
        opportunity_id=10243, referred_path=ff.DEFAULT_REFERRED_PATH, config=ff.FollowupConfig(), generated=out
    )
    data = {"mode": "followup", "work_areas": out["work_areas"], "input_areas": INPUT_AREAS, "followup": record}
    return _Plan(data), out


def test_the_solicitation_snapshot_names_wards_and_household_count_only():
    from connect_labs.microplans.core.solicitation_snapshot import build_plan_snapshot

    plan, out = _followup_plan()
    da = SimpleNamespace(program_id=10242, get_plan=lambda pid: plan)
    snapshot = build_plan_snapshot(da, plan_id=plan.id)
    entry = snapshot["plans"][0]
    # Alphabetical, not intervention-first: the order must not say which ward is which arm.
    assert entry["wards"] == ["Dala", "Gwale"]
    assert [b["name"] for b in entry["boundaries"]] == ["Dala", "Gwale"]
    assert entry["household_count"] == len(out["firm"])
    assert "arms" not in entry and all("arm" not in b for b in entry["boundaries"])
    # What a reader of the solicitation sees: the plan entries and the suggested text (the
    # ``source_*`` keys are the snapshot's own provenance ids, not about any household).
    visible = {
        "plans": [{**entry, "boundaries": [b["name"] for b in entry["boundaries"]]}],
        "title": snapshot["suggested_title"],
        "scope": snapshot["suggested_scope"],
    }
    _assert_blind(json.dumps(visible), out["key"])


def test_plan_json_leaves_out_the_key_and_the_firm_list():
    from connect_labs.microplans import serialization

    plan, out = _followup_plan()
    plan.data.update({"revision": 0})
    body = serialization.plan_to_json(plan)
    assert body["followup"]["summary"]["by_group"]["treated"] == 12
    assert "key" not in body["followup"] and "firm" not in body["followup"]
    for row in out["key"]:
        assert row["source"] not in json.dumps(body["work_areas"])


# --- views: generate enqueues as the caller; downloads serve the firm list and the key ------


def _login(client, django_user_model):
    user = django_user_model.objects.create(username="owner", email="o@example.com")
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {"access_token": "test-token", "expires_at": time.time() + 3600}
    session.save()
    return user


class _FakeDA:
    plans: dict = {}
    workspace = None  # not a workspace program: no teams

    def __init__(self, program_id, *a, **k):
        self.program_id = int(program_id)
        self.restricted_to_teams = False

    def team_for_new_records(self, requested=None):
        return None

    def get_plan(self, pid):
        return self.plans.get(int(pid))

    def create_plan(self, **kwargs):
        pid = max(self.plans or {0: None}) + 1
        data = {"mode": kwargs["mode"], "input_areas": kwargs["input_areas"], "followup": kwargs.get("followup")}
        self.plans[pid] = _Plan(data, pid=pid)
        return self.plans[pid]

    def set_followup_inputs(self, pid, *, followup, input_areas=None):
        self.plans[int(pid)].data["followup"] = followup


@pytest.fixture
def fake_da(monkeypatch):
    _FakeDA.plans = {}
    monkeypatch.setattr("connect_labs.microplans.core.data_access.ProgramPlanDataAccess", _FakeDA)
    return _FakeDA


@pytest.mark.django_db
def test_generate_creates_the_plan_and_queues_the_generator_as_the_caller(
    client, django_user_model, monkeypatch, fake_da
):
    user = _login(client, django_user_model)
    from connect_labs.microplans.tasks import generate_followup_task

    calls = []
    monkeypatch.setattr(
        generate_followup_task, "delay", lambda *a, **k: calls.append(a) or SimpleNamespace(id="followup-1")
    )
    resp = client.post(
        reverse("microplans:program_followup_generate", args=[25]),
        data=json.dumps(
            {
                "name": "RUTF follow-up",
                "opportunity_id": 2230,
                "input_areas": INPUT_AREAS,
                "config": {"not_treated_n": 50},
            }
        ),
        content_type="application/json",
    )
    assert resp.status_code == 202, resp.content
    body = resp.json()
    assert body["poll_url"] and body["plan_id"] == 1 and "followup_key" in body["urls"]
    plan = fake_da.plans[1]
    assert plan.data["mode"] == "followup"
    assert plan.data["followup"]["opportunity_id"] == 2230
    assert plan.data["followup"]["config"]["not_treated_n"] == 50
    assert plan.data["followup"]["referred_path"] == ".".join(ff.DEFAULT_REFERRED_PATH)
    program_id, plan_id, token, user_id, _ = calls[0]
    assert (program_id, plan_id, token, user_id) == (25, 1, "test-token", user.pk)


@pytest.mark.django_db
def test_generate_needs_two_wards_for_a_new_plan(client, django_user_model, fake_da):
    _login(client, django_user_model)
    resp = client.post(
        reverse("microplans:program_followup_generate", args=[25]),
        data=json.dumps({"opportunity_id": 2230}),
        content_type="application/json",
    )
    assert resp.status_code == 400


@pytest.mark.django_db
def test_downloads_serve_the_firm_list_blind_and_the_key_in_full(client, django_user_model, fake_da):
    _login(client, django_user_model)
    plan, out = _followup_plan()
    fake_da.plans[9] = plan

    firm = client.get(reverse("microplans:program_followup_download", args=[25, 9, "firm"]))
    assert firm.status_code == 200
    text = firm.content.decode()
    assert text.splitlines()[0] == "id,lat,lon"
    assert len(text.strip().splitlines()) == len(out["firm"]) + 1
    _assert_blind(text, out["key"])

    key = client.get(reverse("microplans:program_followup_download", args=[25, 9, "key"]))
    assert key.status_code == 200
    lines = key.content.decode().splitlines()
    assert lines[0] == "id,group,weight,source,worker,lat,lon,quarter,batch,ward"
    assert any(",treated," in line for line in lines)

    assert client.get(reverse("microplans:program_followup_download", args=[25, 9, "other"])).status_code == 404


@pytest.mark.django_db
def test_the_generator_writes_households_and_key_to_the_plan(monkeypatch):
    """``generate_followup_plan`` end to end against a fake store, with the sampler stubbed."""
    from connect_labs.microplans import tasks

    monkeypatch.setattr("connect_labs.microplans.sampling.frame.generate_frame", _fake_frame)
    written = {}

    class DA(_FakeDA):
        def write_followup(self, pid, *, work_areas, followup, psu_hulls=None, base_revision=None, state=None):
            assert base_revision == 0  # the revision read before sampling guards the write
            assert state == "Borno"  # derived when the plan has none (Connect's importer needs it)
            plan = self.plans[int(pid)]
            plan.data.update({"work_areas": work_areas, "followup": followup, "psu_hulls": psu_hulls, "revision": 1})
            written.update(followup)
            return plan

    block = study.followup_record(
        opportunity_id=10243, referred_path="", config=ff.FollowupConfig(not_treated_n=20), generated=None
    )
    DA.plans = {3: _Plan({"mode": "followup", "input_areas": INPUT_AREAS, "followup": block, "revision": 0}, pid=3)}
    monkeypatch.setattr("connect_labs.microplans.view_helpers._adm1_state_for", lambda areas, hulls: "Borno")
    loaded = []
    out = tasks.generate_followup_plan(DA(10242), 3, visits_loader=lambda opp: loaded.append(opp) or _visits())
    assert loaded == [10243]
    assert out["status"] == "ok" and len(out["work_areas"]) == 50
    assert out["followup"]["summary"]["by_group"]["treated"] == 12
    assert "key" not in out["followup"] and len(written["key"]) == 50
    assert "followup_firm" in out["urls"]


@pytest.mark.django_db
def test_the_setup_page_offers_the_follow_up_mode(client, django_user_model, settings):
    settings.MAPBOX_TOKEN = "pk.test"
    _login(client, django_user_model)
    resp = client.get(reverse("microplans:program_create_plan_page", args=[25]) + "?mode=followup&opportunity=10243")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert 'id="btn-mode-followup"' in body and 'id="btn-generate-followup"' in body
    assert 'data-default-opportunity="10243"' in body
    assert ".".join(ff.DEFAULT_REFERRED_PATH) in body
    assert reverse("microplans:program_followup_generate", args=[25]) in body


@pytest.mark.django_db
def test_a_plan_changed_while_sampling_is_not_overwritten(monkeypatch):
    from connect_labs.microplans import tasks
    from connect_labs.microplans.core.data_access import StalePlanError

    monkeypatch.setattr("connect_labs.microplans.sampling.frame.generate_frame", _fake_frame)

    class DA(_FakeDA):
        def write_followup(self, *a, **k):
            raise StalePlanError("changed")

    monkeypatch.setattr("connect_labs.microplans.view_helpers._adm1_state_for", lambda areas, hulls: "")

    block = study.followup_record(opportunity_id=10243, referred_path="", config=ff.FollowupConfig(), generated=None)
    DA.plans = {3: _Plan({"mode": "followup", "input_areas": INPUT_AREAS, "followup": block, "revision": 4}, pid=3)}
    monkeypatch.setattr("connect_labs.microplans.core.data_access.ProgramPlanDataAccess", DA)
    monkeypatch.setattr(tasks, "load_opportunity_visits", lambda *a, **k: _visits())
    monkeypatch.setattr(tasks, "set_task_progress", lambda *a, **k: None)
    out = tasks.generate_followup_task.run(10242, 3, "tok")
    assert out["status"] == "conflict"
