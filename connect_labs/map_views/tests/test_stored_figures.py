"""A choropleth whose figures come from the indicator store: read when drawn, everywhere they are shown."""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.exceptions import ValidationError

from connect_labs.effectiveness.tests.helpers import boundary, value
from connect_labs.labs.admin_boundaries.models import AdminBoundary
from connect_labs.labs.indicators.models import IndicatorValue, License
from connect_labs.map_views import layers, service, stored

from .test_map_views import _square, area, make_user

pytestmark = pytest.mark.django_db

RATE, CASES = "acute_malnutrition_rate", "acute_malnutrition_cases"
LAYER = {
    "id": "regions",
    "kind": "areas",
    "title": "Acute malnutrition by region",
    "provenance": "real",
    "indicator": RATE,
    "scale": {"label": "Cases a year per 100 under-fives", "format": "integer", "breaks": [50, 60]},
    "ranked": True,
    "columns": [
        {"key": "cases", "label": "Cases a year", "format": "integer", "indicator": CASES},
        {"key": "malaria", "format": "integer", "indicator": "malaria_incidence"},
    ],
    "areas": [area("Bay", "r-bay"), area("Hiraan", "r-hiraan")],
}


@pytest.fixture(autouse=True)
def outlines(monkeypatch):
    monkeypatch.setattr("connect_labs.solicitations.service_areas._resolve_geometry", lambda desc: _square(43, 2))


@built_once
def places():
    out = {}
    for x, (name, bid) in enumerate([("Bay", "r-bay"), ("Hiraan", "r-hiraan")]):
        out[name] = boundary(1, name, bid, x * 2, 0, iso="SOM")
        AdminBoundary.objects.filter(pk=out[name].pk).update(source=AdminBoundary.Source.HDX)
    return out


@built_once
def bay(places):
    value(places["Bay"], RATE, 60.4, year=2026)
    value(places["Bay"], CASES, 226_000, year=2026)
    return places["Bay"]


def _clean(**changes):
    [layer] = layers.clean_layers([{**LAYER, **changes}])
    return layer


def test_value_and_columns_are_read_when_drawn_and_reach_every_reading(bay):
    layer = _clean()
    assert "value" not in layer["areas"][0]
    body = layers._render_areas(layer)
    painted = {a["name"]: a for a in body["areas"]}
    assert "Cases a year per 100 under-fives: 60" in painted["Bay"]["tip"]
    assert "Cases a year: 226,000" in painted["Bay"]["tip"]
    [row] = body["ranking"]["rows"]
    # Stored as 60.4 and shown as 60, so banded with the 60s and not above them.
    band = next(item for item in body["legend"] if item["colour"] == row["colour"])
    assert row["value"] == "60" and band["count"] == 1 and band["label"].endswith("60")
    IndicatorValue.objects.filter(indicator=RATE).update(value=41)
    assert layers.ranking(layer)["rows"][0]["value"] == "41"
    assert layers.summary(layer)["areas"][0]["value"] == 41


def test_a_place_without_a_figure_is_no_data_never_zero(bay):
    body = layers._render_areas(_clean())
    hiraan = next(a for a in body["areas"] if a["name"] == "Hiraan")
    assert hiraan["colour"] == layers.NO_DATA_COLOUR and "under-fives: no data" in hiraan["tip"]
    assert body["legend"][-1] == {"label": "No data", "colour": layers.NO_DATA_COLOUR, "count": 1}
    assert [r["name"] for r in body["ranking"]["rows"]] == ["Bay"]
    assert "Hiraan" in body["problems"][0]


def test_an_empty_store_still_draws(places):
    body = layers._render_areas(_clean())
    assert len(body["areas"]) == 2 and body["ranking"]["rows"] == []


def test_the_source_line_is_the_stored_one(bay):
    IndicatorValue.objects.update(source_ref="FSNAU, September 2026")
    assert layers._render_areas(_clean())["source"] == "FSNAU, September 2026"
    twin = boundary(1, "Hiiraan", "g-hii", 2, 0, iso="SOM")
    value(twin, "malaria_incidence", 88, year=2024)
    line = layers._render_areas(_clean(source="Outlines: OCHA"))["source"]
    assert line.startswith("FSNAU, September 2026; ") and line.endswith("Outlines: OCHA") and "2024" in line


def test_a_region_reads_the_figure_of_the_same_region_on_the_indicators_boundaries(bay):
    value(boundary(1, "Hiiraan", "g-hii", 2, 0, iso="SOM"), "malaria_incidence", 88, year=2024)
    value(boundary(0, "Somalia", "g-som", 0, 0, 9, iso="SOM"), "malaria_incidence", 50, year=2024)
    drawn = stored.with_stored(_clean())
    facts = {a["name"]: a["facts"] for a in drawn["areas"]}
    assert facts["Hiraan"]["malaria"] == 88
    assert "malaria" not in facts["Bay"]  # the country's rate is not Bay's


def test_a_district_never_takes_a_regions_figure(places):
    value(boundary(1, "Bay", "g-bay", 0, 0, iso="SOM"), RATE, 70, year=2026)
    drawn = stored.with_stored(_clean(areas=[area("Bay", "d-bay", level=2)]))
    assert "value" not in drawn["areas"][0]


def test_an_internal_only_figure_is_not_drawn(bay):
    IndicatorValue.objects.filter(indicator=RATE).update(license_code=License.IHME_INTERNAL)
    drawn = stored.with_stored(_clean())
    assert "value" not in drawn["areas"][0]


def test_a_layer_read_back_can_be_saved_again(bay):
    user = make_user("owner")
    view = service.save(user, "need", title="Need", country="SOM", layers=[LAYER])[0]
    [read] = service.describe(view, user, geometry=True)["layers"]
    assert read["areas"][0]["value"] == 60 and read["stored_sources"][0]["indicator"] == RATE
    service.save(user, "need", title="Need", country="SOM", layers=[read])
    view.refresh_from_db()
    [saved] = view.layers
    assert saved["indicator"] == RATE and "value" not in saved["areas"][0] and "stored_sources" not in saved
    assert not saved.get("source")


def test_a_calls_need_is_the_stored_figures(bay):
    IndicatorValue.objects.update(source_ref="FSNAU, September 2026")
    user = make_user("owner")
    service.save(user, "need", title="Need", country="SOM", layers=[LAYER])
    need = service.need_layer("need:regions")
    assert need["source"] == "FSNAU, September 2026"
    assert [r["name"] for r in need["ranking"]["rows"]] == ["Bay"]


def test_typed_values_are_drawn_as_before_beside_a_stored_column(bay):
    layer = _clean(
        indicator=None,
        source="A report",
        columns=[{"key": "own", "label": "Own"}, {"indicator": CASES, "format": "integer"}],
        areas=[area("Bay", "r-bay", value=12, facts={"own": 3})],
    )
    drawn = stored.with_stored(layer)
    assert drawn["areas"][0]["value"] == 12 and drawn["areas"][0]["facts"] == {"own": 3, CASES: 226_000}
    plain = _clean(indicator=None, columns=[], areas=[area("Bay", "r-bay", value=12)])
    assert stored.with_stored(plain) is plain


def test_a_share_is_shown_as_one(places):
    value(places["Bay"], "share_beyond_2h", 41.0, year=2020)
    layer = _clean(indicator="share_beyond_2h", scale={"format": "percent"}, columns=[])
    assert stored.with_stored(layer)["areas"][0]["value"] == pytest.approx(0.41)


@pytest.mark.parametrize(
    "bad",
    [
        {"indicator": "acute_malnutrition"},
        {"columns": [{"indicator": "nope"}]},
        {"style": "categorical", "categories": [{"key": "a", "label": "A"}]},
    ],
)
def test_an_indicator_that_cannot_be_drawn_is_refused_when_saved(bad):
    with pytest.raises(ValidationError, match="indicator"):
        _clean(**bad)
