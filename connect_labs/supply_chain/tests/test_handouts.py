"""Hand-outs: one bag per worker, both sides of the handover, and whether it adds up.

THIS REPOSITORY IS PUBLIC. Every name and figure here is invented.
"""

from decimal import Decimal

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse

from connect_labs.supply_chain import handouts
from connect_labs.supply_chain.models import DistributionLine
from connect_labs.supply_chain.tests import purchase_walk_world as walk
from connect_labs.supply_chain.tests.chlorine_world import op
from connect_labs.supply_chain.update_links.models import UpdateLinkSubmission

POINTS = {1: {"name": "North store"}, 11: {"name": "Asha"}, 12: {"name": "Bilan"}}
NAMES = {"7": "Salts", "8": "Capsules"}


def _run(pk, item, lines, day="2026-12-01"):
    return {
        "id": pk,
        "supply_point_id": 1,
        "commodity_slug": "x",
        "distributed_on": day,
        "lines": [
            {
                "id": pk * 10 + n,
                "to_supply_point_id": to,
                "item_id": item,
                "quantity": given or "5",
                "quantity_given": given,
                "quantity_received": got,
                "received_on": "2026-12-01" if got else None,
                "received_by": "",
                "quantity_unit": "unit",
            }
            for n, (to, given, got) in enumerate(lines)
        ],
    }


def test_two_products_on_one_day_are_one_bag():
    runs = [_run(1, 7, [(11, "120", "120"), (12, "120", None)]), _run(2, 8, [(11, "60", "50"), (12, "60", "60")])]
    (bag,) = handouts.bags(runs, POINTS, NAMES)
    assert bag["products"] == ["Capsules", "Salts"]
    # The one with a difference comes first; the one still to confirm a product is not signed.
    assert [(r["name"], r["differs"], r["signed"]) for r in bag["rows"]] == [
        ("Asha", True, True),
        ("Bilan", False, False),
    ]
    assert (bag["people"], bag["signed"], bag["differs"]) == (2, 1, 1)


def test_another_day_is_another_hand_out_newest_first():
    runs = [_run(1, 7, [(11, "120", None)]), _run(2, 7, [(11, "100", None)], day="2026-12-08")]
    assert [b["day"] for b in handouts.bags(runs, POINTS, NAMES)] == ["2026-12-08", "2026-12-01"]


def test_a_worker_topped_up_twice_in_a_day_is_one_figure():
    runs = [_run(1, 7, [(11, "100", "100")]), _run(2, 7, [(11, "20", None)])]
    (bag,) = handouts.bags(runs, POINTS, NAMES)
    cell = bag["rows"][0]["cells"][0]
    assert cell["given"] == 120 and cell["state"] == "waiting"


def test_a_planned_hand_out_is_neither_given_nor_confirmed():
    runs = [_run(1, 7, [(11, None, None)])]
    (bag,) = handouts.bags(runs, POINTS, NAMES)
    assert bag["signed"] == 0
    (total,) = handouts.totals(runs, {}, NAMES)
    assert total["given"] == 0 and total["signed_percent"] is None


def test_the_totals_follow_a_product_from_the_store_to_the_count():
    runs = [_run(1, 8, [(11, "60", "50"), (12, "60", "60")])]

    def held(used, left, off):
        amount = {"unit": "unit"}
        return {
            "dispensed": {**amount, "amount": used},
            "returned": {**amount, "amount": "5"},
            "on_hand": {**amount, "amount": left},
            "reported": None if off is None else {**amount, "amount": "1"},
            "variance_reported_minus_ledger": None if off is None else {**amount, "amount": off},
        }

    (total,) = handouts.totals(runs, {"8": [held("40", "20", "-10"), held("30", "30", None)]}, NAMES)
    assert (total["given"], total["used"], total["returned"], total["left"]) == (120, 70, 10, 50)
    assert (total["signed"], total["handovers"], total["missing"]) == (2, 2, 10)
    assert (total["counted"], total["people"], total["count_off"], total["count_differs"]) == (1, 2, -10, 1)


da = walk.da
account = walk.account
client_in_programme = walk.client_in_programme


@built_once
def bag(db, da):
    """One worker handed two products by one store on one day."""
    partner = op(da, "org_upsert", data={"slug": "north", "name": "North Star"})
    made = {"partner": partner, "runs": []}
    for slug, name, unit in (("salts", "Oral salts", "sachet"), ("caps", "Vitamin capsules", "capsule")):
        op(da, "commodity_upsert", data={"slug": slug, "name": name, "base_unit": unit, "pack_unit": "box"})
    for key, kind in (("store", "regional_store"), ("worker", "user_held")):
        made[key] = op(
            da,
            "supply_point_upsert",
            data={
                "slug": key,
                "name": key.capitalize(),
                "kind": kind,
                "source": "we_recorded",
                "managed_by_org_id": partner["id"],
                **({"connect_username": "asha", "opportunity_id": 4244} if kind == "user_held" else {}),
            },
        )
    for slug, unit, given in (("salts", "sachet", "120"), ("caps", "capsule", "60")):
        line = {"to_supply_point_id": made["worker"]["id"], "quantity": given, "quantity_unit": unit}
        made["runs"].append(
            op(
                da,
                "distribution_record",
                data={
                    "supply_point_id": made["store"]["id"],
                    "opportunity_id": 4244,
                    "commodity_slug": slug,
                    "distributed_on": "2026-12-01",
                    "lines": [line],
                    "source": "partner_reported",
                },
            )
        )
    return made


def _link(client, da, bag, *places):
    issued = op(
        da,
        "update_link_issue",
        data={"org_id": bag["partner"]["id"], "supply_point_ids": [p["id"] for p in places], "label": "Worker"},
    )
    return reverse("supply_chain:update_link_public", args=[issued["token"]])


def _answer(salts, caps):
    by_unit = {line.quantity_unit: line.pk for line in DistributionLine.objects.all()}
    return {
        "action": "confirm_bag",
        f"confirm_bag-got_{by_unit['sachet']}": salts,
        f"confirm_bag-got_{by_unit['capsule']}": caps,
        "confirm_bag-received_on": "2026-12-01",
    }


def test_a_worker_confirms_the_whole_bag_in_one_go(client, da, bag):
    url = _link(client, da, bag, bag["worker"])
    body = client.get(url).content.decode()
    assert "Handed to you" in body and "Confirm what you were given" in body
    # The one-product form would ask the same thing again.
    assert "Confirm what you received" not in body
    response = client.post(url, _answer("120", "58"))
    assert response.status_code == 302, response.content.decode()[:2000]
    got = dict(DistributionLine.objects.values_list("quantity_unit", "quantity_received"))
    assert got == {"sachet": Decimal("120"), "capsule": Decimal("58")}
    said = UpdateLinkSubmission.objects.get().summary
    assert said == "120 sachets of Oral salts, 58 capsules of Vitamin capsules (60 given)"
    assert "Handed to you" not in client.get(url).content.decode()


def test_a_bag_confirmed_twice_is_recorded_once(client, da, bag):
    url = _link(client, da, bag, bag["worker"])
    answer = _answer("120", "60")
    client.post(url, answer)
    again = client.post(url, {**answer, f"{next(k for k in answer if 'got_' in k)}": "1"})
    assert again.status_code == 200 and "changed since the page was opened" in again.content.decode()
    assert UpdateLinkSubmission.objects.count() == 1


def test_a_link_over_several_places_does_not_guess_whose_bag_it_is(client, da, bag):
    body = client.get(_link(client, da, bag, bag["worker"], bag["store"])).content.decode()
    assert "Handed to you" not in body and "Confirm what you received" in body


def test_one_confirmation_cannot_speak_for_two_places(da, bag):
    other = op(
        da,
        "supply_point_upsert",
        data={"slug": "other", "name": "Other", "kind": "facility", "source": "we_recorded"},
    )
    run = op(
        da,
        "distribution_record",
        data={
            "supply_point_id": bag["store"]["id"],
            "opportunity_id": 4244,
            "commodity_slug": "caps",
            "distributed_on": "2026-12-01",
            "lines": [{"to_supply_point_id": other["id"], "quantity": "5", "quantity_unit": "capsule"}],
            "source": "partner_reported",
        },
    )
    ids = [bag["runs"][0]["lines"][0]["id"], run["lines"][0]["id"]]
    with pytest.raises(ValueError, match="different places"):
        op(
            da,
            "distribution_receipts_confirm",
            data={"lines": [{"line_id": pk, "quantity_received": "5"} for pk in ids]},
        )
    assert not DistributionLine.objects.filter(quantity_received__isnull=False).exists()


def test_the_page_shows_both_sides_of_each_hand_over(client_in_programme, da, bag):
    lines = [
        {"line_id": run["lines"][0]["id"], "quantity_received": got} for run, got in zip(bag["runs"], ("120", "58"))
    ]
    op(da, "distribution_receipts_confirm", data={"lines": lines, "received_on": "2026-12-01"})
    response = client_in_programme.get(reverse("supply_chain:handouts"))
    body = response.content.decode()
    assert response.status_code == 200
    assert body.count('data-testid="handout-total"') == 2 and body.count('data-testid="handout-row"') == 1
    assert "FLW got 58" in body and "2 capsules did not arrive" in body and "1 of 1 confirmed" in body


def test_the_page_can_show_one_partner(client_in_programme, da, bag):
    url = reverse("supply_chain:handouts")
    assert 'data-testid="handout"' in client_in_programme.get(url, {"llo": bag["partner"]["id"]}).content.decode()
    # An organisation that hands nothing out here is not a filter: the page shows everything.
    assert 'data-testid="handout"' in client_in_programme.get(url, {"llo": "999999"}).content.decode()


def test_stock_by_llo_links_to_hand_outs(client_in_programme, da, bag):
    body = client_in_programme.get(reverse("supply_chain:stock_by_llo")).content.decode()
    assert reverse("supply_chain:handouts") in body


def test_stock_a_worker_hands_back_is_returned_and_no_longer_theirs(client_in_programme, da, bag):
    item = op(
        da,
        "item_upsert",
        data={
            "sku": "caps-jar",
            "name": "Capsules, jar",
            "commodity_slug": "caps",
            "base_unit": "capsule",
            "pack_unit": "jar",
        },
    )
    given = {"item_id": item["id"], "commodity_slug": "caps", "quantity_unit": "capsule", "source": "we_recorded"}
    store, worker = bag["store"]["id"], bag["worker"]["id"]
    op(
        da,
        "distribution_record",
        data={
            "supply_point_id": store,
            "opportunity_id": 4244,
            "commodity_slug": "caps",
            "distributed_on": "2026-12-01",
            "lines": [
                {"to_supply_point_id": worker, "item_id": item["id"], "quantity": "60", "quantity_unit": "capsule"}
            ],
            "source": "partner_reported",
        },
    )

    def hand_back(quantity):
        return op(
            da,
            "movement_record",
            data={
                **given,
                "kind": "return",
                "occurred_on": "2026-12-02",
                "quantity": quantity,
                "from_supply_point_id": worker,
                "to_supply_point_id": store,
            },
        )

    hand_back("12")
    wrong = hand_back("7")
    op(da, "movement_remove", movement_id=wrong["id"], reason="Counted twice by mistake")
    (row,) = (w for w in op(da, "worker_stock", item_id=item["id"])["workers"] if w["supply_point_id"] == worker)
    assert Decimal(row["returned"]["amount"]) == 12
    assert Decimal(row["on_hand"]["amount"]) == 48
    body = client_in_programme.get(reverse("supply_chain:handouts")).content.decode()
    assert "Returned" in body and "12 capsules" in body
