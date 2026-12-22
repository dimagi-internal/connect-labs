"""Quotes side by side: the comparison's ranking as cards. THIS REPOSITORY IS PUBLIC. Every name here is invented."""

from decimal import Decimal

import pytest
from django.urls import reverse

from connect_labs.supply_chain import quote_cards
from connect_labs.supply_chain.tests import purchase_walk_world as walk

da = walk.da
account = walk.account
client_in_programme = walk.client_in_programme


def _row(quote_id, supplier, total):
    figure = {"amount": total, "currency": "USD"} if total else {"unconfirmed": "freight"}
    return {
        "quote_id": quote_id,
        "supplier_name": supplier,
        "as_quoted": "USD 0.50 per pack",
        "quantity_quoted": "100 packs",
        "figures": {quote_cards.TOTAL: figure},
    }


def _block(awards=()):
    a, b, c = _row(1, "Acacia", "50"), _row(2, "Baobab", "80"), _row(3, "Cedar", None)
    comparison = {"commodity_name": "Soap", "comparable": [a, b], "all_rows": [c, a, b]}
    quotes = [
        {"id": 1, "freight_basis": "included", "lead_time_days": 14},
        {"id": 2, "freight_basis": "excluded", "freight_amount": "30", "as_quoted_currency": "USD"},
        {"id": 3, "freight_basis": "not_specified", "freight_amount": None},
    ]
    return quote_cards.product_block(comparison, quotes, list(awards))


def test_cards_keep_the_ranking_and_put_an_unranked_quote_last():
    block = _block()
    assert [c["supplier"] for c in block["cards"]] == ["Acacia", "Baobab", "Cedar"]
    first, second, third = block["cards"]
    assert first["lowest"] and first["above_lowest"] is None
    assert second["above_lowest"] == Decimal("30") and not second["lowest"]
    assert third["total"] is None and third["bar"] == 0 and not third["lowest"]
    assert block["chosen"] is None and block["award"] is None


def test_freight_says_who_left_it_out():
    assert [c["freight"] for c in _block()["cards"]] == ["Included", "USD 30.00 on top", "Not stated"]
    assert quote_cards.freight_words({"freight_basis": "excluded"}) == "Not included"


def test_the_awarded_quote_is_marked_even_when_it_is_not_the_lowest():
    block = _block([{"id": 9, "quote_id": 2}])
    assert [c["awarded"] for c in block["cards"]] == [False, True, False]
    assert block["chosen"]["supplier"] == "Baobab"


@pytest.mark.django_db
def test_the_page_shows_each_quote_the_award_and_why(client_in_programme, da, monkeypatch):
    world = walk.build(da, monkeypatch, ordered=())
    response = client_in_programme.get(reverse("supply_chain:purchase_quotes", args=[world["tender"]["id"]]))
    assert response.status_code == 200
    body = response.content.decode()
    assert body.count('data-testid="quote-card"') == 1
    assert "Dabs Nutritional Products Ltd" in body and 'data-testid="awarded"' in body
    assert 'data-testid="award-reason"' in body


@pytest.mark.django_db
def test_the_purchase_links_to_it_and_a_missing_purchase_is_a_404(client_in_programme, da, monkeypatch):
    world = walk.build(da, monkeypatch, ordered=())
    tender_id = world["tender"]["id"]
    purchase = client_in_programme.get(reverse("supply_chain:purchase", args=[tender_id])).content.decode()
    assert reverse("supply_chain:purchase_quotes", args=[tender_id]) in purchase
    assert client_in_programme.get(reverse("supply_chain:purchase_quotes", args=[999999])).status_code == 404
