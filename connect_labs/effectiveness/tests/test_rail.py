"""The scenario pages' settings rail: one section per CEA area, generated from ``describe.AREA_OF``, so a control and
the line that describes it can never sit in different areas. ``rail_contract.json`` is the rail as the page receives
it; ``static/effectiveness/rail.test.js`` reads the same file, so the script that draws the rail is held to it too."""

import json
import re
from pathlib import Path

import pytest
from django.urls import reverse

from connect_labs.effectiveness import describe, groups

CONTRACT = Path(__file__).with_name("rail_contract.json")


def test_the_rail_runs_programmes_places_then_the_cea_areas_then_the_plan():
    keys = [s["key"] for s in describe.rail()]
    assert keys == ["programmes", "places", "baseline", "counterfactual", "effectiveness", "cost", "other", "plan"]
    titles = {s["key"]: s["title"] for s in describe.rail()}
    assert titles["baseline"] == groups.TITLES["baseline"] and titles["other"] == groups.TITLES["other"]
    hints = {s["key"]: s["hint"] for s in describe.rail()}
    assert hints["counterfactual"] == "What happens without the programme"


def test_every_setting_sits_in_the_section_of_the_area_describe_gives_it_and_only_there():
    placed = {}
    for section in describe.rail():
        for key in section["settings"]:
            assert key not in placed, f"{key} is in two sections"
            placed[key] = section["key"]
    expected = {
        k: a
        for k, a in describe.AREA_OF.items()
        if a != describe.BY_PART and k not in describe.LEAVES_OUT[describe.MARKET]
    }
    assert placed == expected


def test_every_setting_has_a_control_on_some_page():
    """Each page leaves out what it does not use (``describe.LEAVES_OUT``); nothing is left out of every page."""
    drawn = {k for page in describe.LEAVES_OUT for s in describe.rail(page) for k in s["settings"]}
    assert drawn == {k for k, a in describe.AREA_OF.items() if a != describe.BY_PART}


def test_each_key_area_lists_the_models_own_assumptions_and_nothing_else_does():
    assert [s["key"] for s in describe.rail() if s["inputs"]] == list(groups.KEY_GROUPS)


def test_the_contract_the_script_is_tested_against_is_the_rail_itself():
    """Every page's rail (``describe.LEAVES_OUT``). Regenerate with: ``python -c "import json; from
    connect_labs.effectiveness import describe; print(json.dumps({p: describe.rail(p) for p in describe.LEAVES_OUT},
    indent=2))" > connect_labs/effectiveness/tests/rail_contract.json``."""
    assert json.loads(CONTRACT.read_text(encoding="utf-8")) == {p: describe.rail(p) for p in describe.LEAVES_OUT}


@pytest.fixture
def client_in(client, django_user_model):
    client.force_login(django_user_model.objects.create_user(username="rail", password="x"))
    return client


@pytest.mark.django_db
class TestThePagesCarryIt:
    def _data(self, client, name, **params):
        body = client.get(reverse(name), params).content.decode()
        return body, json.loads(re.search(r'id="scenario-data"[^>]*>(.*?)</script>', body, re.S).group(1))

    def test_both_scenario_pages_embed_the_description_and_the_rail(self, client_in):
        for name in ("cea:workspace", "cea:market"):
            body, data = self._data(client_in, name, models="mbw", **{"st.mbw_effect": "home"})
            assert data["rail"] == describe.rail()
            eff = next(a for a in data["description"]["areas"] if a["key"] == "effectiveness")
            assert [i["key"] for i in eff["changes"]] == ["st.mbw_effect"]
            # one rail, one summary: no separate stances card and no second "where these numbers come from" panel
            assert 'id="controls"' in body and 'id="stances"' not in body and 'id="provenance"' not in body
            assert 'data-testid="scenario-summary"' in body
            # the places are chosen with Labs' shared area picker
            assert "labs/area_picker.js" in body
