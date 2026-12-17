"""Market size's map (it took in the Workspace page) and the old Workspace address, which now opens Market size."""

import json
import re
from pathlib import Path

import pytest
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.urls import reverse

from connect_labs.labs.admin_boundaries.models import AdminBoundary

STATIC_CSS = Path(__file__).resolve().parents[2] / "static" / "effectiveness" / "market.css"


@pytest.fixture
def client_in(client, django_user_model):
    client.force_login(django_user_model.objects.create_user(username="workspace", password="x"))
    return client


def test_the_workspace_has_its_own_address():
    assert reverse("cea:workspace") == "/labs/cea/workspace/"
    assert reverse("cea:workspace_shapes") == "/labs/cea/workspace/shapes/"


def _data(body: str) -> dict:
    return json.loads(re.search(r'id="scenario-data"[^>]*>(.*?)</script>', body, re.S).group(1))


@pytest.mark.django_db
class TestPage:
    def test_market_size_has_the_map_and_the_tabs(self, client_in):
        body = client_in.get(reverse("cea:market"), {"models": "kc", "grain": "country"}).content.decode()
        assert 'data-testid="cea-tabs"' in body and 'id="map"' in body
        # each place's result by source is in Rank places' UN and IHME columns, not a card of its own
        assert 'id="spread"' not in body
        assert _data(body)["shapes_url"] == "/labs/cea/workspace/shapes/"
        assert "Workspace" not in body.split('data-testid="cea-tabs"', 1)[1].split("</nav>", 1)[0]

    def test_the_old_workspace_address_opens_market_size_and_keeps_the_link(self, client_in):
        got = client_in.get(reverse("cea:workspace"), {"models": "kc", "grain": "country", "kc_reach": "30"})
        assert got.status_code == 302
        assert got["Location"].startswith("/labs/cea/market/?") and "kc_reach=30" in got["Location"]
        assert "grain=country" in got["Location"]

    def test_an_old_workspace_link_with_no_grain_keeps_its_territories(self, client_in):
        assert "grain=territory" in client_in.get(reverse("cea:workspace"))["Location"]
        assert "grain=" not in client_in.get(reverse("cea:workspace"), {"scenario": "4"})["Location"]

    def test_on_a_phone_the_tabs_are_one_row_and_the_settings_stack_above_the_numbers(self, client_in):
        # The phone layout is CSS: the page opts in (scn-page), the tabs carry their one-row rule, and below 900px the
        # settings rail (its sections collapsed, rail.js) comes before the results; the tiles stay first of them.
        body = client_in.get(reverse("cea:market"), {"models": "kc", "grain": "country"}).content.decode()
        assert 'class="mk scn-page"' in body
        assert "@media (max-width: 700px)" in body and "flex-wrap:nowrap" in body
        assert body.index('id="tiles"') < body.index('class="controls"')
        css = STATIC_CSS.read_text(encoding="utf-8")
        phone = css[css.index("/* the title, the scenario and its summary, then the settings") :]
        assert ".controls {\n    order: 1;" in phone and ".results > * {\n    order: 2;" in phone

    def test_market_size_starts_at_countries_and_a_link_that_says_territories_wins(self, client_in):
        assert _data(client_in.get(reverse("cea:market")).content.decode())["state"]["grain"] == "country"
        body = client_in.get(reverse("cea:market"), {"grain": "territory"}).content.decode()
        assert _data(body)["state"]["grain"] == "territory"

    def test_the_numbers_come_from_the_market_api(self, client_in):
        assert _data(client_in.get(reverse("cea:market")).content.decode())["api_url"] == reverse("cea:market_data")


@pytest.mark.django_db
class TestShapes:
    def test_a_country_outline_is_keyed_by_the_code_a_market_row_carries(self, client_in):
        ring = Polygon(((0, 0), (0, 5), (5, 5), (5, 0), (0, 0)))
        AdminBoundary.objects.create(
            name="Niger",
            iso_code="NER",
            admin_level=0,
            boundary_id="NER-ADM0-test",
            source=AdminBoundary.Source.GEOBOUNDARIES,
            geometry=MultiPolygon(ring),
        )
        got = client_in.get(reverse("cea:workspace_shapes")).json()
        assert got["type"] == "FeatureCollection"
        ner = next(f for f in got["features"] if f["properties"]["iso"] == "NER")
        assert ner["id"] == "NER" and ner["properties"]["name"] == "Niger" and ner["properties"]["key"] == "NER"

    def test_the_outlines_do_not_depend_on_the_scenario(self, client_in):
        a = client_in.get(reverse("cea:workspace_shapes")).content
        b = client_in.get(reverse("cea:workspace_shapes"), {"models": "kc", "indicator": "u5mr"}).content
        assert a == b

    def test_a_territory_outline_is_keyed_by_the_id_a_territory_market_row_carries(self, client_in):
        ring = Polygon(((0, 0), (0, 2), (2, 2), (2, 0), (0, 0)))
        kano = AdminBoundary.objects.create(
            name="Kano",
            iso_code="NGA",
            admin_level=1,
            boundary_id="NGA-KN-test",
            source=AdminBoundary.Source.GEOBOUNDARIES,
            geometry=MultiPolygon(ring),
        )
        got = client_in.get(reverse("cea:workspace_shapes"), {"grain": "territory"}).json()
        feature = next(f for f in got["features"] if f["properties"]["name"] == "Kano")
        assert feature["id"] == str(kano.pk) == feature["properties"]["key"]
        assert feature["properties"]["iso"] == "NGA" and feature["properties"]["country"] == "Nigeria"
        # country outlines carry no territories
        countries = client_in.get(reverse("cea:workspace_shapes")).json()
        assert all(f["properties"]["name"] != "Kano" for f in countries["features"])
