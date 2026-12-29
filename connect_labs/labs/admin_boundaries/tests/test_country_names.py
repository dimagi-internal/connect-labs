"""A country's boundary carries the country's name, whatever its source calls the shape."""

import importlib

import httpx
import pytest
from django.apps import apps

from connect_labs.labs.admin_boundaries.models import AdminBoundary
from connect_labs.labs.admin_boundaries.services import GeoBoundariesLoader
from connect_labs.labs.indicators.tests.test_resolve import make_boundary

pytestmark = pytest.mark.django_db

SQUARE = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}


def _loader(country, shape):
    """The real loader over geoBoundaries' two answers: the release's metadata, then its shapes."""

    def answer(request):
        if request.url.path.endswith(".geojson"):
            feature = {"type": "Feature", "properties": {"shapeName": shape, "shapeID": "x1"}, "geometry": SQUARE}
            return httpx.Response(200, json={"features": [feature]})
        return httpx.Response(200, json={"boundaryName": country, "gjDownloadURL": "https://example.test/x.geojson"})

    loader = GeoBoundariesLoader()
    loader.http_client = httpx.Client(transport=httpx.MockTransport(answer))
    return loader


@pytest.mark.parametrize(
    "level, country, stored",
    [(0, "India", "India"), (0, None, "Puducherry"), (1, "India", "Puducherry")],
    ids=["country", "country-unnamed-by-the-release", "region-keeps-its-own-name"],
)
def test_a_country_takes_the_releases_country_name_and_a_region_its_own(level, country, stored):
    result = _loader(country, "Puducherry").load_boundary_level("IND", level)
    assert result.success, result.error
    assert AdminBoundary.objects.get(iso_code="IND", admin_level=level).name == stored


def test_the_migration_renames_only_the_mislabelled_country_shape():
    india = make_boundary("IND", 0, "Puducherry", "ind-0")
    territory = make_boundary("IND", 1, "Puducherry", "ind-1")
    nigeria = make_boundary("NGA", 0, "the Federal Republic of Nigeria", "nga-0")

    importlib.import_module("connect_labs.labs.admin_boundaries.migrations.0005_country_shape_names").rename(
        apps, None
    )

    for row in (india, territory, nigeria):
        row.refresh_from_db()
    assert (india.name, territory.name) == ("India", "Puducherry")
    assert nigeria.name == "the Federal Republic of Nigeria"
