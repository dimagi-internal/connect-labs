"""CHC RoofTop WA Picker: its page, starting a pull, who may read a pull, and the two downloads."""

from __future__ import annotations

import csv
import io
import json
import time
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from connect_labs.microplans.rooftop import export, select, tasks, views
from connect_labs.microplans.tests.test_rooftop_select import _round, _wa

pytestmark = pytest.mark.django_db

ORG_DATA = {
    "organizations": [{"slug": "jhf", "name": "JHF"}],
    "programs": [{"id": 217, "name": "CHC - NG - RCT"}],
    "opportunities": [
        {"id": 2154, "name": "CHC JHF", "program": 217, "organization": "jhf"},
        {"id": 2304, "name": "CHC JHF R1", "program": 217, "organization": "jhf"},
        {"id": 2155, "name": "CHC EHA", "program": 217, "organization": "eha"},
        {"id": 9, "name": "Elsewhere", "program": 5, "organization": "jhf"},
    ],
}


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    cache.clear()
    monkeypatch.setattr(views, "get_org_data", lambda request: ORG_DATA)
    started = []

    def delay(user_id, rounds, refresh, uploads=()):
        started.append((user_id, rounds, refresh, list(uploads)))
        return SimpleNamespace(id=f"task-{len(started)}")

    monkeypatch.setattr(tasks.pull_rounds, "delay", delay)
    return started


def _login(client, django_user_model, username="tester"):
    user = django_user_model.objects.create(username=username, email=f"{username}@example.com")
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {"access_token": "test-token", "expires_at": time.time() + 3600}
    session.save()
    return user


def _start(client, rounds, refresh=False, program_id=217):
    return client.post(
        reverse("microplans:rooftop_start"),
        data=json.dumps({"program_id": program_id, "rounds": rounds, "refresh": refresh}),
        content_type="application/json",
    )


R0_R1 = [{"opportunity_id": 2154, "label": "R0"}, {"opportunity_id": 2304, "label": "R1"}]


def test_the_hub_links_to_the_picker(client, django_user_model):
    _login(client, django_user_model)
    resp = client.get(reverse("microplans:hub"))
    assert b'id="rooftop-picker-link"' in resp.content and b"CHC RoofTop WA Picker" in resp.content


def test_the_page_lists_programs_and_opportunities_with_their_llo(client, django_user_model):
    _login(client, django_user_model)
    resp = client.get(reverse("microplans:rooftop"))
    assert resp.status_code == 200
    data = resp.context["page_data"]
    assert data["programs"] == [{"id": 217, "name": "CHC - NG - RCT"}]
    assert {o["id"]: o["organization_name"] for o in data["opportunities"]}[2154] == "JHF"
    assert data["defaults"] == {"min_visits": 10, "child_found_per_ward": 18, "ncf_per_ward": 6, "expected_visits": 3}


def test_start_runs_the_pull_as_the_person_and_reuses_it_until_fresh_data_is_asked_for(
    client, django_user_model, _setup
):
    user = _login(client, django_user_model)
    first = _start(client, R0_R1).json()
    assert first == {"task_id": "task-1", "reused": False}
    assert _setup[0][0] == user.id
    assert [r["opportunity_id"] for r in _setup[0][1]] == [2154, 2304]
    assert _setup[0][1][1]["name"] == "CHC JHF R1"
    assert _start(client, R0_R1).json() == {"task_id": "task-1", "reused": True}
    assert _start(client, R0_R1, refresh=True).json()["task_id"] == "task-2"
    assert _setup[1][2] is True


@pytest.mark.parametrize(
    "rounds, why",
    [
        ([], "between 1 and"),
        ([{"opportunity_id": 9}], "Not in this program"),
        ([{"opportunity_id": 2154}, {"opportunity_id": 2155}], "one LLO"),
        ([{"opportunity_id": 2154}, {"opportunity_id": 2154}], "twice"),
    ],
)
def test_start_refuses(client, django_user_model, rounds, why):
    _login(client, django_user_model)
    resp = _start(client, rounds)
    assert resp.status_code == 400 and why in resp.json()["error"]


def _payload():
    # Ward "Gidan Maikano": a Child Found square with 12 visits over two rounds, an NCF square far
    # away, and a Child Found square with 3 visits (not eligible).
    r0 = _round(
        [_wa(0, 0, ward="Gidan Maikano"), _wa(9, 9, ward="Gidan Maikano"), _wa(20, 20, ward="Gidan Maikano")],
        {"c0_0": (7, 0), "c9_9": (0, 2), "c20_20": (3, 0)},
    )
    r1 = _round([_wa(0, 0, case_id="r1", slug="R1SLUG", ward="Gidan_Maikano")], {"r1": (5, 0)}, "R1")
    rounds = [
        {"opportunity_id": 2154, "label": "R0", "name": "CHC JHF", "work_areas": 3, "visits": 12, "hsd": 10, "ncf": 2},
        {
            "opportunity_id": 2304,
            "label": "R1",
            "name": "CHC JHF R1",
            "work_areas": 1,
            "visits": 5,
            "hsd": 5,
            "ncf": 0,
        },
    ]
    return tasks.page_payload(rounds, select.build_squares([r0, r1]))


@pytest.fixture
def pulled(client, django_user_model, monkeypatch):
    _login(client, django_user_model)
    task_id = _start(client, R0_R1).json()["task_id"]
    payload = _payload()
    monkeypatch.setattr(views, "_result_of", lambda tid: payload if tid == task_id else None)
    return task_id, {s["slug"]: s for s in payload["squares"]}


def _export(client, task_id, keys, which="connect", min_visits=10):
    return client.post(
        reverse("microplans:rooftop_export", args=[task_id]),
        data=json.dumps({"keys": keys, "min_visits": min_visits, "which": which}),
        content_type="application/json",
    )


def test_result_gives_the_squares_with_rounds_merged(client, pulled):
    task_id, _ = pulled
    body = client.get(reverse("microplans:rooftop_result", args=[task_id])).json()
    assert body["program_id"] == 217 and len(body["squares"]) == 3
    merged = next(s for s in body["squares"] if s["slug"] == "S0_0")
    assert merged["hsd"] == 12 and [p["slug"] for p in merged["rounds"]] == ["S0_0", "R1SLUG"]


def test_another_person_cannot_read_or_export_a_pull(client, django_user_model, pulled):
    task_id, squares = pulled
    _login(client, django_user_model, username="someone-else")
    assert client.get(reverse("microplans:rooftop_status", args=[task_id])).status_code == 404
    assert client.get(reverse("microplans:rooftop_result", args=[task_id])).status_code == 404
    assert _export(client, task_id, [squares["S0_0"]["key"]]).status_code == 404


def test_the_connect_upload_has_three_expected_visits_and_connects_columns(client, pulled):
    task_id, squares = pulled
    resp = _export(client, task_id, [squares["S9_9"]["key"], squares["S0_0"]["key"]])
    assert resp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(resp.content.decode())))
    assert [r["Area Slug"] for r in rows] == ["S0_0", "S9_9"]  # Child Found first within the ward
    first = rows[0]
    assert first["Expected Visit Count"] == "3"
    assert first["Ward"] == "Gidan_Maikano" and first["Implementation Area"] == "Gidan Maikano"
    assert first["LGA"] == "Shongom" and first["State"] == "Gombe" and first["Building Count"] == "3"
    assert first["Boundary"].startswith("POLYGON ((") and len(first["Centroid"].split()) == 2


def test_a_pick_that_breaks_the_rules_is_exported_and_the_detail_file_says_why(client, pulled):
    # The user's choice (2026-12-17): any work area may be picked; the rules guide, they do not forbid.
    task_id, squares = pulled
    keys = [squares["S0_0"]["key"], squares["S20_20"]["key"]]
    connect = _export(client, task_id, keys)
    assert connect.status_code == 200
    assert [r["Area Slug"] for r in csv.DictReader(io.StringIO(connect.content.decode()))] == ["S0_0", "S20_20"]
    detail = {
        r["Area Slug"]: r
        for r in csv.DictReader(io.StringIO(_export(client, task_id, keys, which="detail").content.decode()))
    }
    assert detail["S0_0"]["Meets the rules"] == "Yes"
    assert "fewer than 10" in detail["S20_20"]["Meets the rules"]
    # The minimum is the page's: at 3 visits the same square meets them.
    detail = _export(client, task_id, [squares["S20_20"]["key"]], which="detail", min_visits=3)
    assert next(csv.DictReader(io.StringIO(detail.content.decode())))["Meets the rules"] == "Yes"


def test_an_unknown_pick_is_refused(client, pulled):
    task_id, _ = pulled
    resp = _export(client, task_id, ["not-a-square"])
    assert resp.status_code == 400 and "pull the data again" in resp.json()["error"]


def test_the_detail_file_shows_every_round(client, pulled):
    task_id, squares = pulled
    resp = _export(client, task_id, [squares["S0_0"]["key"]], which="detail")
    row = next(csv.DictReader(io.StringIO(resp.content.decode())))
    assert row["Picked as"] == "Child Found" and row["Service-delivery visits (all rounds)"] == "12"
    assert (row["R0 slug"], row["R0 service-delivery visits"]) == ("S0_0", "7")
    assert (row["R1 slug"], row["R1 service-delivery visits"]) == ("R1SLUG", "5")


def test_export_of_an_expired_pull_says_so(client, django_user_model, monkeypatch):
    _login(client, django_user_model)
    task_id = _start(client, R0_R1).json()["task_id"]
    monkeypatch.setattr(views, "_result_of", lambda tid: None)
    assert _export(client, task_id, ["x"]).status_code == 409


def test_the_pull_finishes_by_returning_the_squares_so_the_result_is_there_when_it_says_done(
    django_user_model, monkeypatch
):
    # Found on labs: the pull said "done" (set_task_progress is_complete) before it returned,
    # and the page, asking for the result in that moment, got the progress meta instead.
    import connect_labs.labs.analysis.pipeline as pipeline_module
    import connect_labs.labs.connect_tokens as connect_tokens
    from connect_labs.microplans.rooftop import fetch

    user = django_user_model.objects.create(username="puller", email="puller@example.com")
    calls = []
    monkeypatch.setattr(tasks, "set_task_progress", lambda task, message, **meta: calls.append(meta))
    monkeypatch.setattr(connect_tokens, "get_valid_access_token", lambda u: "token")
    monkeypatch.setattr(pipeline_module, "AnalysisPipeline", lambda access_token: None)
    monkeypatch.setattr(fetch, "fetch_work_areas", lambda opp, pipeline: [_wa(0, 0), _wa(5, 5)])
    monkeypatch.setattr(
        fetch,
        "fetch_visits",
        lambda opp, pipeline, refresh: [
            {"wa_case_id": "c0_0", "form_name": select.HSD_FORM_NAME, "status": "approved"}
        ],
    )
    result = tasks.pull_rounds.run(user.id, [{"opportunity_id": 2154, "label": "R0", "name": "CHC JHF"}])
    assert len(result["squares"]) == 2 and result["rounds"][0]["hsd"] == 1
    assert not any(c.get("is_complete") for c in calls)


def test_a_result_nested_in_progress_meta_is_still_read(monkeypatch):
    import celery.result

    payload = _payload()
    monkeypatch.setattr(
        celery.result,
        "AsyncResult",
        lambda tid: SimpleNamespace(state="SUCCESS", result={"message": "Done", "result": payload}),
    )
    assert views._result_of("t")["squares"] == payload["squares"]


# ----------------------------------------------------------------- work areas from a CSV


def _microplan_csv(squares) -> bytes:
    """A file as Simple Microplan downloads it: Connect's work-area import columns."""
    header, rows = export.connect_rows(squares)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=header)
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


def _csv_squares(ward="Kalshingi"):
    built = select.build_squares([_round([_wa(40, 40, ward=ward), _wa(41, 40, ward=ward)])])
    return tasks.page_payload([], built)["squares"]


def test_a_simple_microplan_file_reads_back_as_the_same_work_areas():
    from connect_labs.microplans.rooftop import upload

    squares = _csv_squares(ward="Gidan Maikano")
    parsed = upload.parse(_microplan_csv(squares), "gm.csv")
    assert parsed["rows"] == 2 and parsed["skipped"] == 0 and parsed["wards"] == ["Gidan Maikano"]
    by_slug = {wa["slug"]: wa for wa in parsed["work_areas"]}
    original = {s["slug"]: s for s in squares}
    for slug, wa in by_slug.items():
        assert wa["lon"] == pytest.approx(original[slug]["lon"]) and wa["lat"] == pytest.approx(original[slug]["lat"])
        assert len(wa["boundary"]["coordinates"][0]) == 5 and wa["buildings"] == 3 and wa["status"] == ""
        assert (wa["lga"], wa["state"]) == ("Shongom", "Gombe")


def test_a_file_without_the_microplan_columns_is_refused_by_name(client, django_user_model):
    _login(client, django_user_model)
    resp = client.post(
        reverse("microplans:rooftop_upload"),
        {"file": SimpleUploadedFile("x.csv", b"name,lat,lon\na,1,2\n", content_type="text/csv")},
    )
    assert resp.status_code == 400 and "Area Slug" in resp.json()["error"]


def test_rows_without_a_boundary_are_skipped_and_counted():
    from connect_labs.microplans.rooftop import upload

    data = _microplan_csv(_csv_squares()).decode().splitlines()
    data.append("BAD1,Kalshingi,,,1,3,0,Shongom,Gombe,Kalshingi,G1")
    parsed = upload.parse("\n".join(data).encode(), "k.csv")
    assert (parsed["rows"], parsed["skipped"], len(parsed["work_areas"])) == (3, 1, 2)


def test_files_alone_start_a_pull_and_only_their_uploader_may_name_them(client, django_user_model, _setup):
    _login(client, django_user_model)
    up = client.post(
        reverse("microplans:rooftop_upload"),
        {"file": SimpleUploadedFile("k.csv", _microplan_csv(_csv_squares()), content_type="text/csv")},
    ).json()
    assert up["work_areas"] == 2 and up["wards"] == ["Kalshingi"]
    started = client.post(
        reverse("microplans:rooftop_start"),
        data=json.dumps({"program_id": 217, "rounds": [], "uploads": [up["upload_id"]]}),
        content_type="application/json",
    )
    assert started.status_code == 200 and _setup[-1][1] == [] and _setup[-1][3] == [up["upload_id"]]

    _login(client, django_user_model, username="someone-else")
    refused = client.post(
        reverse("microplans:rooftop_start"),
        data=json.dumps({"program_id": 217, "rounds": [], "uploads": [up["upload_id"]]}),
        content_type="application/json",
    )
    assert refused.status_code == 400 and "expired" in refused.json()["error"]


def test_a_pull_of_a_round_and_a_file_adds_the_files_wards_as_not_visited(django_user_model, monkeypatch):
    import connect_labs.labs.analysis.pipeline as pipeline_module
    import connect_labs.labs.connect_tokens as connect_tokens
    from connect_labs.microplans.rooftop import fetch, upload

    user = django_user_model.objects.create(username="puller", email="puller@example.com")
    upload_id = upload.store(user.id, upload.parse(_microplan_csv(_csv_squares()), "k.csv"))
    monkeypatch.setattr(tasks, "set_task_progress", lambda task, message, **meta: None)
    monkeypatch.setattr(connect_tokens, "get_valid_access_token", lambda u: "token")
    monkeypatch.setattr(pipeline_module, "AnalysisPipeline", lambda access_token: None)
    monkeypatch.setattr(fetch, "fetch_work_areas", lambda opp, pipeline: [_wa(0, 0), _wa(1, 0)])
    monkeypatch.setattr(fetch, "fetch_visits", lambda opp, pipeline, refresh: [])
    result = tasks.pull_rounds.run(user.id, [{"opportunity_id": 2154, "label": "R0"}], uploads=[upload_id])
    assert [(r["label"], r["uploaded"], r["work_areas"]) for r in result["rounds"]] == [
        ("R0", False, 2),
        ("CSV 1", True, 2),
    ]
    kal = [s for s in result["squares"] if s["ward"] == "Kalshingi"]
    assert len(kal) == 2 and {s["status"] for s in kal} == {select.NOT_VISITED}
    assert kal[0]["rounds"] == [{"r": 1, "slug": kal[0]["slug"], "status": "", "hsd": 0, "ncf": 0}]


def test_a_files_only_pull_needs_no_connect_sign_in(django_user_model, monkeypatch):
    import connect_labs.labs.connect_tokens as connect_tokens
    from connect_labs.microplans.rooftop import upload

    user = django_user_model.objects.create(username="puller", email="puller@example.com")
    upload_id = upload.store(user.id, upload.parse(_microplan_csv(_csv_squares()), "k.csv"))
    monkeypatch.setattr(tasks, "set_task_progress", lambda task, message, **meta: None)

    def no_token(u):
        raise AssertionError("asked Connect for a token")

    monkeypatch.setattr(connect_tokens, "get_valid_access_token", no_token)
    assert len(tasks.pull_rounds.run(user.id, [], uploads=[upload_id])["squares"]) == 2
