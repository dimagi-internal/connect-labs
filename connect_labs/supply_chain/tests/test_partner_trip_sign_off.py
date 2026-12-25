"""Signing, by phone, for stock that came from another of the programme's stores.

THIS REPOSITORY IS PUBLIC. Every organisation, place and figure here is invented.
"""

import io
from datetime import date
from decimal import Decimal

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from connect_labs.labs.access.scopes import SYSTEM
from connect_labs.supply_chain import deliveries
from connect_labs.supply_chain.data_access import SupplyDataAccess
from connect_labs.supply_chain.models import Consignment, SupplyPoint
from connect_labs.supply_chain.operations import call_operation
from connect_labs.supply_chain.stock.services import ledger
from connect_labs.supply_chain.update_links.models import UpdateLinkSubmission
from connect_labs.supply_chain.values import Quantity

pytestmark = pytest.mark.django_db

PROGRAM = 10511
TITLE = "Sign for stock from another store"


def op(da, name, **payload):
    return call_operation(name, da, payload)


@built_once
def da():
    return SupplyDataAccess(access_token="unused", program_id=PROGRAM, caller=SYSTEM)


@built_once
def world(da):
    op(da, "commodity_upsert", data={"slug": "rutf", "name": "RUTF", "base_unit": "sachet", "pack_unit": "carton"})
    sender = op(da, "org_upsert", data={"slug": "a-lead", "name": "A Lead"})
    partner = op(da, "org_upsert", data={"slug": "a-partner", "name": "A Partner"})

    def place(slug, org):
        return op(
            da,
            "supply_point_upsert",
            data={
                "slug": slug,
                "name": slug.replace("-", " ").capitalize(),
                "kind": "facility",
                "source": "we_recorded",
                "managed_by_org_id": org["id"],
            },
        )

    central, office, elsewhere = place("central", sender), place("partner-office", partner), place("other", sender)
    op(
        da,
        "movement_record",
        data={
            "kind": "adjustment",
            "to_supply_point_id": central["id"],
            "occurred_on": "2026-11-01",
            "commodity_slug": "rutf",
            "quantity": "500",
            "quantity_unit": "sachet",
            "source": "we_recorded",
        },
    )

    def send(to):
        return op(
            da,
            "consignment_dispatch",
            data={
                "from_supply_point_id": central["id"],
                "to_supply_point_id": to["id"],
                "commodity_slug": "rutf",
                "quantity": "100",
                "quantity_unit": "sachet",
                "dispatched_on": "2026-11-09",
                "source": "we_recorded",
            },
        )

    link = op(
        da,
        "update_link_issue",
        data={"org_id": partner["id"], "supply_point_ids": [office["id"]], "label": "Partner office"},
    )
    return {"office": office, "mine": send(office), "not_mine": send(elsewhere), "link": link}


def url(world):
    return reverse("supply_chain:update_link_public", args=[world["link"]["token"]])


def sign(client, world, *, consignment="mine", **extra):
    fields = {
        "consignment": world[consignment]["id"],
        "received_on": "2026-11-10",
        "quantity_received": "100",
        "received_by": "Test Receiver",
        **extra,
    }
    return client.post(
        url(world), {"action": "receive_stock", **{f"receive_stock-{k}": v for k, v in fields.items()}}, follow=True
    )


def held(world):
    return Consignment.objects.get(pk=world["mine"]["id"])


def test_the_partner_signs_and_the_stock_is_theirs(client, da, world):
    page = client.get(url(world)).content.decode()
    assert TITLE in page and "100 sachets of RUTF, from Central to Partner office" in page
    body = sign(client, world).content.decode()
    assert "100 sachets of RUTF received at Partner office from Central, signed for by Test Receiver" in body
    consignment = held(world)
    assert (consignment.status, consignment.received_by) == ("received", "Test Receiver")
    assert ledger.balance(PROGRAM, SupplyPoint.objects.get(pk=world["office"]["id"])) == Quantity(
        Decimal("100"), "sachet"
    )
    # Offered once: it has been signed for.
    assert TITLE not in client.get(url(world)).content.decode()


def test_a_short_delivery_needs_a_reason_and_keeps_it(client, world):
    assert "Say why any are missing" in sign(client, world, quantity_received="90").content.decode()
    assert held(world).status == "dispatched"
    body = sign(client, world, quantity_received="90", shortfall_reason="one carton wet").content.decode()
    assert "10 missing (one carton wet)" in body
    assert held(world).shortfall_reason == "one carton wet"


@pytest.mark.parametrize(
    "wrong", [{"received_by": ""}, {"quantity_received": "101"}, {"received_on": "2026-11-08"}], ids=str
)
def test_a_wrong_answer_records_nothing(client, world, wrong):
    sign(client, world, **wrong)
    assert held(world).status == "dispatched" and not UpdateLinkSubmission.objects.exists()


def test_a_link_cannot_sign_for_a_delivery_to_somebody_else(client, world):
    sign(client, world, consignment="not_mine")
    assert Consignment.objects.get(pk=world["not_mine"]["id"]).status == "dispatched"


def test_the_photo_is_kept_with_the_delivery(client, world):
    picture = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(picture, "JPEG")
    sign(client, world, photo=SimpleUploadedFile("cartons.jpg", picture.getvalue(), content_type="image/jpeg"))
    assert held(world).documents.get().kind == "photo"


def test_the_deliveries_page_says_who_signed_and_why_it_was_short(client, da, world):
    sign(client, world, quantity_received="90", shortfall_reason="one carton wet")
    legs = deliveries.partner_legs(op(da, "consignment_list"), {}, {}, {}, [], date(2026, 11, 12))
    signed = next(leg for leg in legs if leg["arrived"])
    assert signed["signed_by"] == ["Test Receiver"] and signed["lines"][0]["reason"] == "one carton wet"


def test_the_page_opens_on_what_is_on_its_way_until_it_is_signed_for(client, world):
    body = client.get(url(world)).content.decode()
    assert "On its way to you" in body
    assert 'href="#sign-receive_stock"' in body and 'id="sign-receive_stock"' in body

    sign(client, world)
    assert "On its way to you" not in client.get(url(world)).content.decode()
