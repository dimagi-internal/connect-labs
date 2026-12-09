"""Boundary history: a newer release becomes current, the one it replaces is kept and still resolvable."""

from __future__ import annotations

import datetime as dt
import io
import json
import zipfile

import pytest
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.utils import timezone

from connect_labs.labs.admin_boundaries import grid3
from connect_labs.labs.admin_boundaries.management.commands import load_hdx_cod as cmd
from connect_labs.labs.admin_boundaries.models import AdminBoundary

pytestmark = pytest.mark.django_db

SQ = MultiPolygon(Polygon(((8, 13), (9, 13), (9, 14), (8, 14), (8, 13))), srid=4326)


def _row(bid, name="Ward", level=3, source="grid3", iso="NGA"):
    return AdminBoundary(iso_code=iso, admin_level=level, name=name, boundary_id=bid, geometry=SQ, source=source)


def test_a_new_release_is_current_and_the_old_one_is_kept_as_history():
    AdminBoundary.replace_layer("NGA", 3, "grid3", [_row("grid3-A01"), _row("grid3-A02")], version="")
    out = AdminBoundary.replace_layer("NGA", 3, "grid3", [_row("grid3-nga-ward-v4.0-1")], version="v4.0")
    assert out == {"created": 1, "retired": 2, "replaced": 0}
    assert list(AdminBoundary.objects.values_list("boundary_id", flat=True)) == ["grid3-nga-ward-v4.0-1"]
    assert AdminBoundary.all_versions.count() == 3
    old = AdminBoundary.all_versions.get(boundary_id="grid3-A01")
    assert old.superseded_at is not None


def test_reloading_the_current_release_replaces_it_rather_than_stacking_copies():
    AdminBoundary.replace_layer("NGA", 3, "grid3", [_row("grid3-x-1")], version="v4.0")
    out = AdminBoundary.replace_layer("NGA", 3, "grid3", [_row("grid3-x-1", name="Renamed")], version="v4.0")
    assert out["replaced"] == 1 and out["retired"] == 0
    assert AdminBoundary.all_versions.count() == 1
    assert AdminBoundary.objects.get().name == "Renamed"


def test_a_stored_id_from_an_earlier_release_still_resolves_and_the_current_row_wins():
    # COD-AB reuses p-codes across releases: the same id can be current and historical.
    AdminBoundary.replace_layer(
        "UGA", 3, "hdx", [_row("hdx-UGA.1", name="Old", source="hdx", iso="UGA")], version="2020"
    )
    AdminBoundary.replace_layer(
        "UGA",
        3,
        "hdx",
        [_row("hdx-UGA.1", name="New", source="hdx", iso="UGA"), _row("hdx-UGA.2", source="hdx", iso="UGA")],
        version="2026-12-08",
    )
    AdminBoundary.replace_layer("NGA", 3, "grid3", [_row("grid3-LASEOA01")], version="")
    AdminBoundary.replace_layer("NGA", 3, "grid3", [_row("grid3-nga-ward-v4.0-9")], version="v4.0")
    found = AdminBoundary.lookup(["hdx-UGA.1", "grid3-LASEOA01", "missing"])
    assert found["hdx-UGA.1"].name == "New", "the current row wins"
    assert found["grid3-LASEOA01"].superseded_at is not None, "a microplan's v1 ward still resolves"
    assert "missing" not in found
    assert AdminBoundary.lookup_one("grid3-LASEOA01").boundary_id == "grid3-LASEOA01"


def test_as_of_answers_which_boundaries_labs_held_at_a_moment():
    AdminBoundary.replace_layer("NGA", 3, "grid3", [_row("grid3-A01")], version="")
    between = timezone.now()
    AdminBoundary.replace_layer("NGA", 3, "grid3", [_row("grid3-nga-ward-v4.0-1")], version="v4.0")
    then = set(AdminBoundary.as_of(between).values_list("boundary_id", flat=True))
    now = set(AdminBoundary.as_of(timezone.now() + dt.timedelta(seconds=1)).values_list("boundary_id", flat=True))
    assert then == {"grid3-A01"} and now == {"grid3-nga-ward-v4.0-1"}


def test_a_foreign_key_still_reaches_a_superseded_boundary():
    from connect_labs.labs.indicators.models import IndicatorValue

    AdminBoundary.replace_layer("NGA", 3, "grid3", [_row("grid3-A01")], version="")
    value = IndicatorValue.objects.create(
        indicator="u5_population",
        boundary=AdminBoundary.objects.get(),
        year=2025,
        value=1.0,
        source="test",
        retrieved_at=timezone.now(),
    )
    AdminBoundary.replace_layer("NGA", 3, "grid3", [_row("grid3-nga-ward-v4.0-1")], version="v4.0")
    value = IndicatorValue.objects.get(pk=value.pk)
    assert value.boundary.boundary_id == "grid3-A01"


# -- COD-AB: Uganda's counties and sub-counties -------------------------------------------------


def _feature(**props):
    return {
        "type": "Feature",
        "properties": props,
        "geometry": {"type": "Polygon", "coordinates": [[[30, 0], [31, 0], [31, 1], [30, 1], [30, 0]]]},
    }


def _uga_zip():
    buf = io.BytesIO()
    a3 = [_feature(adm3_pcode="UGA.001.001.001", adm3_name="Buikwe", adm2_name="Buikwe", adm1_name="Central")]
    a4 = [
        _feature(
            adm4_pcode="UGA.001.001.001.001",
            adm4_name="Najja",
            adm3_pcode="UGA.001.001.001",
            adm3_name="Buikwe",
            adm2_name="Buikwe",
            adm1_name="Central",
        )
    ]
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("uga_admin3.geojson", json.dumps({"type": "FeatureCollection", "features": a3}))
        zf.writestr("uga_admin4.geojson", json.dumps({"type": "FeatureCollection", "features": a4}))
    return buf.getvalue()


def test_sub_counties_load_linked_to_the_counties_loaded_with_them():
    rows = cmd.build_rows(_uga_zip(), "UGA", "https://data.humdata.org/x.zip", "cod-ab-uga", only_level=[3, 4])
    by_level = {r.admin_level: r for r in rows}
    assert by_level[3].parent_boundary_id == "", "the shallowest level is linked by link_level3_parents"
    assert by_level[4].parent_boundary_id == "hdx-UGA.001.001.001"
    assert by_level[4].extra["parent_names"]["county"] == "Buikwe"


def test_supersede_source_retires_the_other_layer_so_a_country_keeps_one(monkeypatch):
    from django.core.management import call_command

    AdminBoundary.objects.create(
        iso_code="UGA", admin_level=3, name="Old county", boundary_id="UGA-ADM3-1", geometry=SQ, source="geoboundaries"
    )

    class _Resp:
        def __init__(self, payload=None, content=b""):
            self._payload, self.content = payload, content

        def raise_for_status(self):
            return self

        def json(self):
            return self._payload

    class _Http:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, params=None):
            if params:
                return _Resp(
                    {
                        "result": {
                            "title": "Uganda",
                            "last_modified": "2026-12-08T03:13:18",
                            "resources": [
                                {"name": "uga.geojson.zip", "url": "https://data.humdata.org/download/uga.geojson.zip"}
                            ],
                        }
                    }
                )
            return _Resp(content=_uga_zip())

    monkeypatch.setattr(cmd.httpx, "Client", _Http)
    call_command("load_hdx_cod", "UGA", "cod-ab-uga", "--only-level", "3", "4", "--supersede-source", "geoboundaries")
    current = {(b.admin_level, b.source) for b in AdminBoundary.objects.filter(iso_code="UGA")}
    assert current == {(3, "hdx"), (4, "hdx")}
    assert AdminBoundary.all_versions.get(boundary_id="UGA-ADM3-1").superseded_at is not None
    assert set(AdminBoundary.objects.filter(iso_code="UGA").values_list("version", flat=True)) == {"2026-12-08"}


# -- GRID3 ---------------------------------------------------------------------------------------


def _fake_fetch(features, meta=None):
    def fetch(url):
        if "/query?" in url:
            return {"features": features}
        return meta or {"editingInfo": {"lastEditDate": 1764633600000}}

    return fetch


def _ward(oid, ward="Ward A", lga="Eti Osa"):
    return {
        "type": "Feature",
        "properties": {
            "OBJECTID": oid,
            "ward": ward,
            "lga": lga,
            "state": "Lagos",
            "statecode": "LA",
            "ward_v1_grid3": ward,
        },
        "geometry": {"type": "Polygon", "coordinates": [[[3, 6], [4, 6], [4, 7], [3, 7], [3, 6]]]},
    }


def test_grid3_wards_v4_replace_v1_and_keep_it_as_history():
    AdminBoundary.objects.create(
        iso_code="NGA", admin_level=3, name="Old ward", boundary_id="grid3-LASEOA01", geometry=SQ, source="grid3"
    )
    out = grid3.load(grid3.DATASETS["nga-wards"], fetch=_fake_fetch([_ward(1), _ward(2, ward="Ward B"), _ward(1)]))
    assert out["version"] == "v4.0" and out["rows"] == 2 and out["retired"] == 1
    current = AdminBoundary.objects.filter(source="grid3")
    assert set(current.values_list("boundary_id", flat=True)) == {"grid3-nga-ward-v4.0-1", "grid3-nga-ward-v4.0-2"}
    assert current.get(boundary_id="grid3-nga-ward-v4.0-1").extra["parent_names"] == {
        "state": "Lagos",
        "lga": "Eti Osa",
    }
    assert AdminBoundary.lookup_one("grid3-LASEOA01").name == "Old ward"


def test_an_unversioned_grid3_layer_is_dated_by_its_last_edit_and_links_to_grid3_states():
    lga = {
        "type": "Feature",
        "properties": {"lgacode": "25008", "lganame": "Eti Osa", "statename": "Lagos", "statecode": "LA"},
        "geometry": {"type": "Polygon", "coordinates": [[[3, 6], [4, 6], [4, 7], [3, 7], [3, 6]]]},
    }
    out = grid3.load(grid3.DATASETS["nga-lgas"], fetch=_fake_fetch([lga]))
    assert out["version"] == "2025-12-02"
    row = AdminBoundary.objects.get(boundary_id="grid3-nga-lga-25008")
    assert row.parent_boundary_id == "grid3-nga-state-LA" and row.version == "2025-12-02"


def test_every_grid3_dataset_names_a_level_and_country():
    assert {(d.iso, d.level) for d in grid3.DATASETS.values()} == {
        ("NGA", 1),
        ("NGA", 2),
        ("NGA", 3),
        ("COD", 2),
        ("COD", 3),
        ("ZMB", 2),
        ("BFA", 2),
    }


# -- staying current ----------------------------------------------------------------------------


def test_the_monthly_check_flags_a_newer_grid3_version_and_a_newer_cod_ab_release():
    from connect_labs.labs.admin_boundaries import releases

    AdminBoundary.replace_layer(
        "UGA", 4, "hdx", [_row("hdx-UGA.1", source="hdx", iso="UGA", level=4)], version="2026-12-08"
    )
    AdminBoundary.replace_layer("NER", 3, "hdx", [_row("hdx-NE1", source="hdx", iso="NER")], version="2024-01-01")

    def fetch(url):
        if url.endswith("/services?f=json"):
            return {
                "services": [
                    {"name": "GRID3_NGA_operational_wards_v4_0"},
                    {"name": "GRID3_NGA_operational_wards_v5_0"},
                ]
            }
        if "package_show" in url:
            return {"result": {"last_modified": "2026-12-08T03:13:18"}}
        return {"editingInfo": {}}

    out = releases.check(fetch)
    assert out["grid3"] == [
        {
            "dataset": "nga-wards",
            "loaded": "GRID3_NGA_operational_wards_v4_0",
            "newer": ["GRID3_NGA_operational_wards_v5_0"],
        }
    ]
    assert out["hdx"] == [{"dataset": "cod-ab-ner", "loaded": "2024-01-01", "newer": ["2026-12-08"]}]


def test_a_grid3_layer_loads_page_by_page_and_dedupes_across_pages(monkeypatch):
    monkeypatch.setattr(grid3, "PAGE", 2)
    pages = [[_ward(1), _ward(2)], [_ward(2), _ward(3)], [_ward(4)]]

    def fetch(url):
        if "/query?" in url:
            offset = int(url.split("resultOffset=")[1].split("&")[0])
            return {"features": pages[offset // 2]}
        return {}

    out = grid3.load(grid3.DATASETS["nga-wards"], fetch=fetch)
    assert out["rows"] == 4 and out["created"] == 4
    assert AdminBoundary.objects.filter(source="grid3").count() == 4
