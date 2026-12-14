"""Sources and Guide: built from what Labs runs, and readable by a newcomer."""

import pytest
from django.urls import reverse

from connect_labs.effectiveness import engine, explore, guide
from connect_labs.effectiveness.views import about


def test_sources_lists_every_model_and_every_input():
    models = about._models()
    assert len(models) == len(engine.MODELS)
    for m, key in zip(models, engine.MODELS):
        assert len(m["inputs"]) == len(explore.inputs(key))


def test_sources_lists_the_source_families():
    labels = [f["label"] for f in about._families()]
    assert any("IGME" in x for x in labels) and any("GBD" in x for x in labels)


def test_the_guide_names_every_cea_tab_and_the_scenario_note():
    pages = [t for t, _ in guide.STEPS]
    for name in ("CEA models", "Implementations", "Market size", "Changes and feedback", "Sources"):
        assert name in pages
    scenario = dict(w for _, words in guide.WORDS for w in words)["Scenario"]
    assert "validated before they are shared" in scenario


@pytest.mark.django_db
@pytest.mark.parametrize("name, mark", [("cea:sources", "source-families"), ("cea:guide", "guide-steps")])
def test_the_pages_render(client, django_user_model, name, mark):
    client.force_login(django_user_model.objects.create_user(username="about", password="x"))
    body = client.get(reverse(name)).content.decode()
    assert f'data-testid="{mark}"' in body and 'data-testid="cea-tabs"' in body
