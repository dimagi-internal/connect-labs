"""Deliveries: supplier to store, then store to each partner, with photos.

THIS REPOSITORY IS PUBLIC. Every name and figure here is invented.
"""

import base64
from datetime import date

import pytest
from django.urls import reverse

from connect_labs.supply_chain import deliveries, purchases
from connect_labs.supply_chain.tests import purchase_walk_world as walk
from connect_labs.supply_chain.tests.chlorine_world import op

TODAY = date(2026, 12, 3)
POINTS = {1: {"name": "Central store"}, 2: {"name": "North store"}, 3: {"name": "River store"}}
ITEMS = {7: {"name": "Sachets"}, 8: {"name": "Tablets"}}
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()


def _consignment(pk, to, **over):
    return {
        "id": pk,
        "status": "received",
        "from_supply_point_id": 1,
        "to_supply_point_id": to,
        "commodity_slug": "sachets",
        "item_id": 7,
        "quantity": "100",
        "quantity_unit": "unit",
        "carrier": "Truck",
        "dispatched_on": "2026-11-30",
        "expected_on": "2026-12-01",
        "received_on": "2026-12-01",
        "quantity_received": "100",
        **over,
    }


def _photo(pk, link, target, **over):
    return {
        "id": pk,
        "title": "Counted in",
        "is_stored": True,
        "content_type": "image/jpeg",
        "links": {f"{link}_id": target},
        **over,
    }


def _partner(consignments, documents=()):
    return deliveries.partner_legs(
        consignments, POINTS, {2: "North Star", 3: "Riverbend"}, ITEMS, list(documents), TODAY
    )


def test_two_products_on_one_truck_are_one_trip():
    legs = _partner([_consignment(1, 2), _consignment(2, 2, item_id=8), _consignment(3, 3)])
    assert [(leg["partner"], [line["product"] for line in leg["lines"]]) for leg in legs] == [
        ("North Star", ["Sachets", "Tablets"]),
        ("Riverbend", ["Sachets"]),
    ]


def test_products_that_arrived_on_different_days_stay_apart():
    legs = _partner([_consignment(1, 2), _consignment(2, 2, item_id=8, received_on="2026-12-02")])
    assert [leg["days_late"] for leg in legs] == [0, 1]


def test_a_short_arrival_says_how_much_is_missing():
    (leg,) = _partner([_consignment(1, 2, quantity_received="95")])
    assert leg["short"] and leg["lines"][0]["short"] == 5
    assert deliveries.roll_up([], [leg])["short"] == 1


def test_a_trip_still_on_the_road_past_its_day_is_late_so_far():
    (leg,) = _partner([_consignment(1, 2, status="dispatched", received_on=None, quantity_received=None)])
    assert (leg["arrived"], leg["days_late"]) == (False, 2)
    roll = deliveries.roll_up([], [leg])
    assert (roll["on_the_way"], roll["late"], roll["arrived"]) == (1, 1, 0)


def test_only_pictures_labs_holds_are_drawn():
    documents = [
        _photo(1, "consignment", 1),
        _photo(2, "consignment", 1, is_stored=False),
        _photo(3, "consignment", 1, content_type="application/pdf"),
        _photo(4, "consignment", 99),
    ]
    (leg,) = _partner([_consignment(1, 2)], documents)
    assert [p["id"] for p in leg["photos"]] == [1]


def test_a_supplier_leg_carries_what_was_refused_and_the_photos_of_both_ends():
    shipment = {
        "id": 5,
        "contract_id": 9,
        "status": "delivered",
        "dispatched_on": "2026-11-12",
        "expected_on": "2026-11-24",
        "lines": [{"item_id": 7, "quantity": "100", "quantity_unit": "unit"}],
    }
    receipt = {
        "id": 6,
        "shipment_id": 5,
        "supply_point_id": 1,
        "received_on": "2026-11-28",
        "lines": [{"quantity_rejected": "4", "quantity_unit": "unit", "rejection_reason": "Wet carton"}],
    }
    documents = [_photo(1, "shipment", 5), _photo(2, "receipt", 6)]
    contracts = {9: {"supplier_name": "Example Supplies"}}
    (leg,) = deliveries.supplier_legs([shipment], [receipt], contracts, POINTS, ITEMS, documents, TODAY)
    assert (leg["supplier"], leg["to"], leg["days_late"]) == ("Example Supplies", "Central store", 4)
    assert leg["refused"][0]["reason"] == "Wet carton"
    assert [p["id"] for p in leg["photos"]] == [1, 2]


def _size_summary(splits, planned):
    size, *_ = purchases.stages(
        tender={"id": 1, "partner_splits": splits, "lines": []},
        outreach=[],
        quotes=[],
        awards=[],
        orders=[],
        planned_orders=planned,
        steps=[type("Step", (), {"key": "quantities", "done": True})()],
        comparison_urls=[],
    )
    return size["summary"]


def test_two_products_are_not_two_llos():
    assert "LLOs" not in _size_summary([], 2)
    assert "for 2 LLOs" in _size_summary([{"org_id": 1}, {"org_id": 2}], 2)


# ---- the page ---------------------------------------------------------------

da = walk.da
account = walk.account
client_in_programme = walk.client_in_programme


@pytest.fixture
def world(da, monkeypatch, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    world = walk.build(da, monkeypatch, ordered=("north", "river"))
    walk.deliver(da, world, "north")
    return world


def _send(da, world):
    return op(
        da,
        "consignment_dispatch",
        data={
            "from_supply_point_id": world["places"]["north"]["id"],
            "to_supply_point_id": world["places"]["river"]["id"],
            "commodity_slug": "rutf",
            "quantity": "1",
            "quantity_unit": "carton",
            "dispatched_on": "2026-10-25",
            "source": "we_recorded",
        },
    )


@pytest.mark.django_db
def test_the_page_shows_each_partner_its_delivery_and_photo(client_in_programme, da, world):
    sent = _send(da, world)
    document = op(
        da,
        "document_attach",
        data={
            "kind": "photo",
            "source": "document",
            "title": "Cartons leaving the store",
            "consignment_id": sent["id"],
            "filename": "a.png",
            "content_type": "image/png",
            "content_base64": PNG,
        },
    )
    assert document["links"]["consignment_id"] == sent["id"]
    body = client_in_programme.get(reverse("supply_chain:deliveries")).content.decode()
    legs = body.split('data-testid="partner-legs"')[1]
    assert "Riverbend" in legs and "Cartons leaving the store" in legs
    assert f'<img src="{reverse("supply_chain:document_open", args=[document["id"]])}"' in legs
    assert 'data-testid="supplier-leg"' in body


@pytest.mark.django_db
def test_a_photo_is_added_from_the_page(client_in_programme, da, world):
    from django.core.files.uploadedfile import SimpleUploadedFile

    sent = _send(da, world)
    url = reverse("supply_chain:consignment_photo", args=[sent["id"]])
    assert client_in_programme.get(url).status_code == 200
    upload = SimpleUploadedFile("a.png", base64.b64decode(PNG), content_type="image/png")
    response = client_in_programme.post(
        url, {"kind": "photo", "title": "Counted in", "source": "document", "upload": upload}
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    assert [d["title"] for d in op(da, "document_list", consignment_id=sent["id"])] == ["Counted in"]


@pytest.mark.django_db
def test_a_photo_cannot_reach_another_programmes_delivery(client_in_programme, world):
    assert client_in_programme.get(reverse("supply_chain:consignment_photo", args=[987654])).status_code == 404


@pytest.mark.django_db
def test_stock_by_llo_links_to_deliveries(client_in_programme, world):
    body = client_in_programme.get(reverse("supply_chain:stock_by_llo")).content.decode()
    assert reverse("supply_chain:deliveries") in body
