"""Training and pay: one opportunity's workers, or each partner of a programme.

THIS REPOSITORY IS PUBLIC. Every worker and figure here is invented.
"""

from unittest.mock import patch

import pytest
from django.urls import reverse

from connect_labs.users.models import User
from connect_labs.workers.training_and_pay import opportunity_rows, roll_up

DATA = {
    "currency": "USD",
    "user_data": [
        {"username": "a", "name": "Worker A", "completed_learn_date": "2026-12-03", "payment_accrued": 30},
        {"username": "b", "name": "Worker B", "payment_accrued": None},
    ],
    "completed_module": [{"username": "a", "module": "One"}, {"username": "a", "module": "Two"}],
    "assessment": [
        {"username": "a", "date": "2026-12-02", "score": 60, "passing_score": 80, "passed": "False"},
        {"username": "a", "date": "2026-12-03", "score": 90, "passing_score": 80, "passed": "True"},
    ],
    "payment": [{"username": "a", "amount": "20.00", "date_paid": "2026-12-14", "confirmed": True}],
}


def test_a_worker_reads_as_trained_paid_and_still_owed():
    a, b = opportunity_rows(DATA)
    assert (a["modules"], a["score"], a["tries"]) == (2, 90, 2)
    assert (a["earned"], a["paid"], a["owed"]) == (30, 20, 10)
    assert b["trained_on"] is None and b["earned"] is None and b["score"] is None
    rolled = roll_up([a, b])
    assert (rolled["workers"], rolled["trained"], rolled["first_time"], rolled["passed"]) == (2, 1, 0, 1)


@pytest.fixture
def page(client):
    client.force_login(User.objects.create(username="viewer", email="viewer@example.com"))
    mine = {"opportunities": [{"id": 1, "name": "Opp 1", "program": 9}, {"id": 2, "name": "Opp 2", "program": 9}]}

    def get(**params):
        with (
            patch("connect_labs.labs.context.get_org_data", return_value=mine),
            patch("connect_labs.workers.views.fetch", return_value=DATA),
        ):
            return client.get(reverse("workers:training_and_pay"), params)

    return get


@pytest.mark.django_db
def test_a_programme_reads_partner_by_partner(page):
    body = page(program_id=9).content.decode()
    assert "Opp 1" in body and "Opp 2" in body and "USD 60" in body
    assert "Worker A" not in body


@pytest.mark.django_db
def test_one_opportunity_reads_worker_by_worker(page):
    body = page(opportunity_id=1).content.decode()
    assert "Worker A" in body and "USD 20.00" in body


@pytest.mark.django_db
def test_an_opportunity_that_is_not_yours_is_not_found(page):
    assert page(opportunity_id=3).status_code == 404 and page(program_id=8).status_code == 404
