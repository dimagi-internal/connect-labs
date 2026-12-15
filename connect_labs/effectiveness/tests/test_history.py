"""Input history: each change of a model input's value, with its reason, and what Labs says when there is none."""

from __future__ import annotations

import json
import shutil

import pytest
from django.urls import reverse

from connect_labs.effectiveness import engine, explore, history
from connect_labs.effectiveness.management.commands import effectiveness_vendor
from connect_labs.effectiveness.views import changes

DRAFT = "with-history"


@pytest.fixture
def record(tmp_path, monkeypatch):
    """Write MBW's history file into a draft of the live models; returns the function that writes it."""
    monkeypatch.setattr(engine, "DRAFTS", tmp_path / "drafts")
    d = tmp_path / "drafts" / DRAFT
    (d / "history").mkdir(parents=True)
    for m in engine.MODELS:
        shutil.copyfile(engine.DATA / f"{m}.json", d / f"{m}.json")
    (d / "SOURCE.json").write_text(json.dumps({"repo": "x/connect-cea-models", "commit": "d" * 40}), encoding="utf-8")
    engine.spec.cache_clear()

    def write(changes: dict, **first):
        now = {i["key"]: i["value"] for i in engine.spec("mbw")["inputs"]}
        body = {"first": {"version": "1.0, October 2026", "values": {**now, **first}}, "changes": changes}
        (d / "history" / "mbw.json").write_text(json.dumps(body), encoding="utf-8")
        history.clear()

    yield write
    engine.spec.cache_clear()
    history.clear()


def change(to, was, version="1.1, December 2026", day="2026-12-03", **more):
    return {
        "version": version,
        "date": day,
        "from": was,
        "to": to,
        "reason": "Why",
        "sources": [{"text": "Where", "url": "https://x.org/a"}],
        **more,
    }


def of(key):
    with engine.using(DRAFT):
        return next(i for i in explore.inputs("mbw") if i["key"] == key)["history"]


def test_a_model_with_no_record_says_nothing(record):
    assert of("cost") is None


def test_an_input_that_never_changed_says_since_when(record):
    record({})
    assert of("cost") == {"since": "1.0, October 2026", "changes": [], "unexplained": None}


def test_a_change_carries_its_values_reason_and_source(record):
    cost = engine.defaults("mbw")["cost"]
    record({"cost": [change(cost, 8.0)]}, cost=8.0)
    got = of("cost")
    assert got["unexplained"] is None
    c = got["changes"][0]
    assert (c["from"], c["to"], c["reason"], c["place"]) == (8.0, cost, "Why", None)
    assert c["sources"] == [{"text": "Where", "url": "https://x.org/a"}]


def test_only_an_https_link_is_passed_on(record):
    cost = engine.defaults("mbw")["cost"]
    record({"cost": [change(cost, 8.0, sources=[{"text": "A", "url": "javascript:x"}, {"text": "B"}])]}, cost=8.0)
    assert of("cost")["changes"][0]["sources"] == [{"text": "A", "url": None}, {"text": "B", "url": None}]


def test_a_value_that_moved_without_a_reason_is_said_not_hidden(record):
    record({}, cost=8.0)
    assert of("cost")["unexplained"] == {"was": 8.0}


def test_a_country_figures_change_is_named_and_is_not_the_models_own(record):
    record({"ebf": [change(0.5, 0.6, place="NGA")]})
    got = of("ebf")
    assert got["changes"][0]["place"] == "Nigeria" and got["unexplained"] is None


def test_the_changes_are_listed_by_version_newest_first(record):
    cost = engine.defaults("mbw")["cost"]
    record(
        {
            "cost": [change(cost, 9.0, "1.2, March 2027", "2027-03-01"), change(9.0, 8.0)],
            "iv": [change(engine.defaults("mbw")["iv"], None)],
        },
        cost=8.0,
    )
    with engine.using(DRAFT):
        releases = changes.input_changes()
    assert [(r["version"], len(r["changes"])) for r in releases] == [("1.2, March 2027", 1), ("1.1, December 2026", 2)]
    added = next(c for c in releases[1]["changes"] if c["key"] == "iv")
    assert added["was"] is None and added["now"]


def test_the_refresh_copies_the_history_beside_the_evidence(tmp_path, monkeypatch):
    root, dest = tmp_path / "checkout", tmp_path / "dest"
    for m in engine.MODELS:
        (root / "models" / m).mkdir(parents=True)
        shutil.copyfile(engine.DATA / f"{m}.json", root / "models" / m / "spec.json")
    (root / "history").mkdir()
    (root / "history" / "mbw.json").write_text('{"first": {}, "changes": {}}', encoding="utf-8")

    class Done:
        returncode, stdout, stderr = 0, "c" * 40, ""

    monkeypatch.setattr(effectiveness_vendor, "_git", lambda *_a: Done)
    got = effectiveness_vendor.vendor(root, dest)
    assert "history/mbw.json" in got["files"] and "history/chc.json" not in got["files"]
    assert (dest / "history" / "mbw.json").is_file()


@pytest.mark.django_db
def test_the_pages_show_the_history(client, django_user_model, record, monkeypatch):
    cost = engine.defaults("mbw")["cost"]
    record({"cost": [change(cost, 8.0, reason="Pilot cost")]}, cost=8.0)
    client.force_login(django_user_model.objects.create_user(username="hist", password="x"))
    page = client.get(reverse("cea:models"), {"models": "mbw", "model_version": DRAFT}).content.decode()
    assert "Pilot cost" in page and "effectiveness/inputpanel.js" in page

    with engine.using(DRAFT):
        rows = changes.input_changes()
    monkeypatch.setattr(changes, "input_changes", lambda: rows)
    body = client.get(reverse("cea:changes")).content.decode()
    assert 'data-testid="input-changes"' in body and "Pilot cost" in body and "$8.00 → " in body
