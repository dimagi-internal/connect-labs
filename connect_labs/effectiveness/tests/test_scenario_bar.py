"""The scenario bar (effectiveness/scenario_bar.py): on when a link changes the model, off at the published model and
for a saved scenario, and the same note wherever a scenario is shown."""

from pathlib import Path

import pytest
from django.urls import reverse

from connect_labs.effectiveness import scenario_bar

HEADER = Path(__file__).resolve().parents[2] / "templates" / "effectiveness" / "scenario_header.html"


def test_the_published_model_has_no_bar():
    assert scenario_bar.bar({"models": "chc"}, "models") == {"on": False}


def test_a_changed_input_turns_the_bar_on_and_back_keeps_programmes_and_places():
    b = scenario_bar.bar({"models": "kc", "iso": "NGA", "i.kc.cost": "99", "s": "cost"}, "market")
    assert b["on"] and b["changed"] == 1 and b["note"] == scenario_bar.NOTE
    assert len(b["items"]) == 1 and b["areas"][0]["count"] == 1
    assert b["published"] == "models=kc&iso=NGA"


def test_a_saved_scenario_does_not_turn_the_bar_on():
    b = scenario_bar.bar({"scenario": "7", "i.kc.cost": "99"}, "market")
    assert b == {"on": False, "saved": True, "note": scenario_bar.NOTE}


def test_a_page_that_does_not_run_the_models_has_no_bar():
    assert scenario_bar.bar({"models": "kc", "i.kc.cost": "99"}, "investigations") == {"on": False}


def test_a_saved_scenarios_header_says_the_same_note():
    assert scenario_bar.NOTE in HEADER.read_text(encoding="utf-8")


@pytest.mark.django_db
def test_the_endpoint_answers_for_a_page(client, django_user_model):
    client.force_login(django_user_model.objects.create_user(username="bar", password="x"))
    r = client.get(reverse("cea:scenario_bar"), {"page": "market", "models": "kc", "i.kc.cost": "99"})
    assert r.status_code == 200 and r.json()["on"] is True
