"""worker_day: the Aiki surface's numbers (families, earnings, pay rules, the job in focus), and the
Aiki pages that show them: same forms, same ?tab= keys, the post-submit poll kept."""

from datetime import date

import pytest
from django.urls import reverse

from connect_labs.connect_web import service, views, worker_day

from . import fakes

TODAY = date(2026, 12, 4)
UNITS = [
    {"id": 1, "name": "Home Visit", "amount": 1500, "max_total": 30, "max_daily": 10},
    {"id": 2, "name": "Baby Registration", "amount": 1500, "max_total": 10},
]


def _visit(name, entity, unit="1", status="approved", day="2026-12-04T09:00:00Z", **extra):
    return {
        "id": abs(hash((name, day))) % 10_000,
        "entity_name": name,
        "entity_id": entity,
        "deliver_unit_slug": unit,
        "deliver_unit_name": "Home Visit" if unit == "1" else "Baby Registration",
        "status": status,
        "visit_date": day,
        "reason": "",
        "flags": {},
        **extra,
    }


# Entity ids shaped like prod's KMC app (worker_day docstring): registration <Name><digits>,
# follow-ups <root>-1-<uuid> / <root>-Additional-<uuid>.
VISITS = [
    _visit("Aminu – Visit 2", "Aminu8031-Additional-bbb", day="2026-12-01T10:00:00Z"),
    _visit("Aminu – Visit 1", "Aminu8031-1-aaa", day="2026-11-27T10:00:00Z"),
    _visit("Aminu", "Aminu8031", unit="2", day="2026-11-25T10:00:00Z"),
    _visit(
        "Yusuf – Visit 1", "Yusuf8091-1-ccc", status="rejected", day="2026-12-03T15:00:00Z", reason="Photo missing"
    ),
    _visit("Yusuf", "Yusuf8091", unit="2", day="2026-11-29T10:00:00Z"),
    _visit(
        "Usman", "Usman8125", unit="2", status="pending", day="2026-12-04T09:00:00Z", flags={"gps": "Outside area"}
    ),
]


# -- small readers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "amount, currency, text",
    [
        ("9000.00", "NGN", "NGN 9,000"),
        (2.5, "USD", "USD 2.50"),
        (None, "NGN", "NGN 0"),
        ("x", "", "0"),
        (1500, "", "1,500"),
    ],
)
def test_money_reads_currency_first_with_thousands(amount, currency, text):
    assert worker_day.money(amount, currency) == text


@pytest.mark.parametrize(
    "value, text",
    [
        ("2026-12-04T09:00:00Z", "today"),
        ("2026-12-03", "yesterday"),
        ("2026-12-01T10:00:00Z", "3 days ago"),
        ("2026-11-20", "on 20 Nov"),
        ("", ""),
        ("not a date", ""),
    ],
)
def test_relative_day(value, text, settings):
    settings.TIME_ZONE = "UTC"
    assert worker_day.relative_day(value, TODAY) == text


def test_ring_dash_is_the_filled_share_of_the_circumference():
    assert worker_day.ring_dash(0, 15, 52) == 0
    assert worker_day.ring_dash(15, 15, 52) == pytest.approx(326.73, abs=0.01)
    assert worker_day.ring_dash(30, 15, 52) == worker_day.ring_dash(15, 15, 52)  # capped
    assert worker_day.ring_dash(3, None, 52) == 0


# -- families --------------------------------------------------------------------------------


def test_families_group_by_the_entity_root_and_say_which_visit_is_next(settings):
    settings.TIME_ZONE = "UTC"
    families = {f["name"]: f for f in worker_day.families(VISITS, UNITS, "NGN", TODAY)}
    assert set(families) == {"Aminu", "Yusuf", "Usman"}
    aminu = families["Aminu"]
    assert [v["title"] for v in aminu["visits"]] == ["Visit 2", "Visit 1", "Baby Registration"]
    assert aminu["next_label"] == "Visit 3 next" and aminu["last_when"] == "3 days ago"
    # A turned-down visit is not counted as done: Yusuf's next is visit 1 again.
    yusuf = families["Yusuf"]
    assert yusuf["next_number"] == 1 and yusuf["needs_fix"] == 1
    assert yusuf["visits"][0]["reason"] == "Photo missing" and yusuf["visits"][0]["state_label"] == "Needs fixing"
    usman = families["Usman"]
    assert usman["waiting"] == 1 and usman["visited_today"]
    assert usman["visits"][0]["reason"] == "Outside area"  # a flag's description stands in for a reason
    assert aminu["visits"][0]["amount_text"] == "NGN 1,500"


def test_families_put_the_longest_unvisited_first():
    order = [f["name"] for f in worker_day.families(VISITS, UNITS, "", TODAY)]
    assert order == ["Aminu", "Yusuf", "Usman"]


def test_a_family_without_the_entity_shape_falls_back_to_the_name():
    rows = [
        _visit("House 1 – Visit 2", "", day="2026-12-02"),
        _visit("House 1", "", unit="2", day="2026-12-01"),
        _visit("Mary - Visit 1", "", day="2026-12-01"),
    ]
    families = worker_day.families(rows, UNITS, "", TODAY)
    assert sorted(f["name"] for f in families) == ["House 1", "Mary"]
    assert next(f for f in families if f["name"] == "Mary")["next_number"] == 2


def test_visit_counts_by_tone():
    assert worker_day.visit_counts(VISITS) == {"approved": 4, "waiting": 1, "needs_fix": 1}
    assert worker_day.visit_counts([{"status": "over_limit"}, {}]) == {"approved": 0, "waiting": 1, "needs_fix": 1}


# -- earnings --------------------------------------------------------------------------------


def _claimed_detail(payments=None, accrued=6000, deliveries=VISITS):
    opp = fakes.opportunity(
        currency="NGN", payment_units=UNITS, claim={"max_payments": 40, "date_claimed": "2026-11-20"}
    )
    delivery = {"payment_accrued": accrued, "deliveries": deliveries, "payments": payments or []}
    return {
        "opp": opp,
        "claimed": True,
        "delivery": delivery,
        "deliveries": service._newest_first(deliveries),
        "payments": service._payments(delivery),
    }


def test_earnings_statement():
    detail = _claimed_detail(
        payments=[
            {"id": 5, "payment_id": "p-new", "amount": "3000.00", "date_paid": "2026-12-03", "confirmed": False},
            {"id": 4, "payment_id": "p-old", "amount": "1500.00", "date_paid": "2026-11-20", "confirmed": True},
        ]
    )
    e = worker_day.earnings(detail, TODAY)
    assert e["earned_text"] == "NGN 6,000"
    assert e["paid_text"] == "NGN 4,500" and e["confirmed_text"] == "NGN 1,500"
    assert e["to_confirm_text"] == "NGN 3,000" and [p["confirm_id"] for p in e["waiting_payments"]] == ["p-new"]
    assert e["owed_text"] == "NGN 1,500"
    assert e["pending_value_text"] == "NGN 1,500"  # Usman's registration, waiting for review
    assert e["paid_pct"] == 75
    assert e["waiting_payments"][0]["paid_when"] == "yesterday"
    assert len(e["ledger"]) == len(VISITS)


def test_earnings_never_owes_a_negative_and_survives_no_delivery():
    detail = _claimed_detail(
        payments=[{"id": 1, "payment_id": "p", "amount": "9000", "confirmed": True}], accrued=6000
    )
    e = worker_day.earnings(detail, TODAY)
    assert e["owed"] == 0 and e["paid_pct"] == 100
    empty = worker_day.earnings({"opp": fakes.opportunity(), "delivery": None, "deliveries": [], "payments": []})
    assert empty["earned_text"] == "USD 0" and empty["paid_pct"] == 0 and empty["ledger"] == []


def test_pay_rules_say_what_each_unit_pays_and_its_limits():
    rules = worker_day.pay_rules({"currency": "NGN", "payment_units": UNITS})
    assert rules[0] == {"name": "Home Visit", "amount_text": "NGN 1,500", "limits": "up to 30 in all, 10 a day"}
    assert rules[1]["limits"] == "up to 10 in all"


# -- the job in focus ------------------------------------------------------------------------


def _focus_detail(uuid, visits=(), claimed="2026-11-01"):
    return {
        "opp": {"opportunity_id": uuid, "claim": {"date_claimed": claimed}},
        "deliveries": [{"visit_date": v} for v in visits],
    }


def test_pick_focus_prefers_the_asked_then_the_most_recently_active():
    a = _focus_detail("a", ["2026-12-01T10:00:00Z"])
    b = _focus_detail("b", ["2026-12-03T10:00:00Z"])
    c = _focus_detail("c", [], claimed="2026-12-02")
    assert worker_day.pick_focus([a, b, c]) is b
    assert worker_day.pick_focus([a, c]) is c  # claimed after a's last visit
    assert worker_day.pick_focus([a, b, c], "a") is a
    assert worker_day.pick_focus([a, b], "gone") is b
    assert worker_day.pick_focus([]) is None


# -- the Aiki pages --------------------------------------------------------------------------

OPP = fakes.OPP_UUID


def _claimed_page_detail():
    delivery = fakes.FakeServers().delivery_progress
    opp = fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"}, deliver_progress=2)
    learn = service.learn_status(opp, {"completed_modules": [{"module": 1}, {"module": 2}], "assessments": []})
    return {
        "opp": opp,
        **service.summary_of(opp),
        "claimed": True,
        "learn": learn,
        "can_claim": False,
        "delivery": delivery,
        "deliveries": service._newest_first(delivery["deliveries"]),
        "payments": service._payments(delivery),
    }


@pytest.fixture
def aiki(client, staff, pool_worker, monkeypatch):
    claimed = fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"}, deliver_progress=2)
    offer = fakes.opportunity(
        opportunity_id="3f2a6b8e-0000-4000-8000-000000000003",
        name="New nets",
        learn_progress={"total_modules": 2, "completed_modules": 0},
    )
    items = [{"opp": o, **service.summary_of(o)} for o in (claimed, offer)]
    monkeypatch.setattr(service, "list_opportunities", lambda s: items)
    monkeypatch.setattr(service, "opportunity_detail", lambda s, oid: _claimed_page_detail())
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    client.get(reverse("connect_web:opportunities") + "?surface=aiki")
    return client


@pytest.mark.django_db
def test_aiki_today_shows_the_claimed_job_its_families_and_the_payment_question(aiki):
    response = aiki.get(reverse("connect_web:opportunities"))
    assert response.templates[0].name == "connect_web/aiki/opportunities.html"
    html = response.content.decode()
    ctx = response.context
    assert ctx["focus"]["opp"]["opportunity_id"] == OPP and ctx["view"] == "today"
    assert [f["name"] for f in ctx["families"]] == ["House 1", "House 2"]
    assert 'data-testid="ak-today"' in html and 'data-testid="ak-family"' in html
    # The offer is its own card; the confirm dialog posts the SAME form as connect-default's.
    assert "New nets" in html and [i["opp"]["name"] for i in ctx["offers"]] == ["New nets"]
    assert reverse("connect_web:confirm_payment", args=[OPP]) in html
    assert 'name="payment_id" value="9b0c-pay-uuid"' in html and 'name="decision" value="confirm"' in html
    assert reverse("connect_web:form_entry", args=[OPP, "deliver"]) in html
    assert 'id="cw-work-areas-root"' in html


@pytest.mark.django_db
@pytest.mark.parametrize("view, testid", [("visits", "ak-visits"), ("earnings", "ak-earnings")])
def test_aiki_visits_and_earnings_views(aiki, view, testid):
    response = aiki.get(reverse("connect_web:opportunities") + f"?view={view}")
    assert response.context["nav_current"] == view
    assert f'data-testid="{testid}"' in response.content.decode()


@pytest.mark.django_db
def test_aiki_with_no_job_puts_the_next_step_in_focus(aiki, monkeypatch):
    offer = fakes.opportunity(name="Only offer", learn_progress={"total_modules": 2, "completed_modules": 0})
    monkeypatch.setattr(service, "list_opportunities", lambda s: [{"opp": offer, **service.summary_of(offer)}])
    response = aiki.get(reverse("connect_web:opportunities"))
    assert response.context.get("focus") is None
    assert response.context["next_step"]["opp"]["name"] == "Only offer"
    assert 'data-testid="ak-next-step"' in response.content.decode()


@pytest.mark.django_db
def test_aiki_remembers_the_chosen_job(aiki):
    aiki.get(reverse("connect_web:opportunities") + f"?opp={OPP}")
    assert aiki.session[views.AIKI_FOCUS_KEY] == OPP


@pytest.mark.django_db
@pytest.mark.parametrize(
    "tab, screen, nav",
    [
        ("deliver", "dashboard", "today"),
        ("payments", "payment", "earnings"),
        ("visits", "visits", "visits"),
        ("more", "more", ""),
    ],
)
def test_aiki_opportunity_tabs_keep_their_keys(aiki, tab, screen, nav):
    response = aiki.get(reverse("connect_web:opportunity", args=[OPP]) + f"?tab={tab}")
    assert response.templates[0].name == "connect_web/aiki/opportunity.html"
    assert response.context["screen"] == screen and response.context["nav_current"] == nav
    assert f'data-testid="cw-tab-{tab}"' in response.content.decode()


@pytest.mark.django_db
def test_aiki_back_from_the_player_keeps_the_progress_poll(aiki):
    response = aiki.get(reverse("connect_web:opportunity", args=[OPP]) + "?tab=deliver&submitted=deliver")
    html = response.content.decode()
    assert 'data-cw-progress data-url="' in html and 'data-kind="deliver"' in html
    for hook in (
        "data-cw-progress-icon",
        "data-cw-progress-label",
        "data-cw-progress-text",
        'id="cw-progress-baseline"',
    ):
        assert hook in html
    assert "connect-web-bundle.js" in html


@pytest.mark.django_db
def test_aiki_before_a_claim_offers_learning_and_the_claim_with_the_same_forms(aiki, monkeypatch):
    opp = fakes.opportunity(learn_progress={"total_modules": 2, "completed_modules": 0})
    learn = service.learn_status(opp, {"completed_modules": [], "assessments": []})
    detail = {
        "opp": opp,
        **service.summary_of(opp),
        "claimed": False,
        "learn": learn,
        "can_claim": False,
        "delivery": None,
        "deliveries": [],
        "payments": [],
    }
    monkeypatch.setattr(service, "opportunity_detail", lambda s, oid: detail)
    html = aiki.get(reverse("connect_web:opportunity", args=[OPP])).content.decode()
    assert 'data-testid="ak-offer"' in html and 'data-testid="cw-start-learning"' in html
    assert reverse("connect_web:start_learning", args=[OPP]) in html and 'name="open_player" value="1"' in html
    assert 'class="ak-nav"' not in html  # one step, one action: no bottom navigation

    done = service.learn_status(
        opp,
        {
            "completed_modules": [{"module": 1}, {"module": 2}],
            "assessments": [{"date": "2026-12-01", "score": 90, "passing_score": 70, "passed": True}],
        },
    )
    monkeypatch.setattr(service, "opportunity_detail", lambda s, oid: {**detail, "learn": done, "can_claim": True})
    html = aiki.get(reverse("connect_web:opportunity", args=[OPP]) + "?tab=claim").content.decode()
    assert 'data-testid="ak-certificate"' in html and 'data-testid="cw-claim"' in html
    assert reverse("connect_web:claim", args=[OPP]) in html


# -- the assistant's quick questions ---------------------------------------------------------


def test_quick_asks_come_from_the_next_family_a_payment_and_a_visit_to_fix():
    detail = _claimed_detail(
        payments=[{"id": 5, "payment_id": "p-new", "amount": "3000.00", "date_paid": "2026-12-03", "confirmed": False}]
    )
    assert worker_day.quick_asks([], detail, TODAY) == [
        "What should I check on Aminu's visit 3?",  # waiting longest; visits 1 and 2 done
        "How is Aminu doing?",
        "When will my NGN 3,000 arrive?",
        "Why does Yusuf's visit 1 need fixing?",
    ]


def test_quick_asks_say_what_is_owed_when_nothing_waits_to_be_confirmed():
    asks = worker_day.quick_asks([], _claimed_detail(), TODAY)
    assert "When will I get the NGN 6,000 I'm owed?" in asks


def test_quick_asks_for_a_recruit_are_about_learning():
    new = fakes.opportunity(
        short_description="KMC visits", learn_progress={"total_modules": 4, "completed_modules": 0}
    )
    started = fakes.opportunity(short_description="Nets", learn_progress={"total_modules": 4, "completed_modules": 2})
    assert worker_day.quick_asks([{"opp": new, **service.summary_of(new)}]) == [
        "How do I start the KMC visits learning?"
    ]
    assert worker_day.quick_asks([{"opp": started, **service.summary_of(started)}]) == [
        "What is left to learn for Nets?"
    ]
    assert worker_day.quick_asks([]) == []


def test_focus_item_is_the_job_today_is_about_else_the_newest_claim():
    def item(oid, claimed):
        o = fakes.opportunity(opportunity_id=oid, claim={"date_claimed": claimed} if claimed else None)
        return {"opp": o, **service.summary_of(o)}

    a, b, offer = item("a", "2026-11-01"), item("b", "2026-11-20"), item("c", None)
    assert worker_day.focus_item([a, b, offer]) is b
    assert worker_day.focus_item([a, b, offer], "a") is a
    assert worker_day.focus_item([offer]) is None


@pytest.mark.django_db
def test_the_asks_api_reads_the_job_in_focus(aiki):
    response = aiki.get(reverse("connect_web:api_aiki_asks"))
    assert response.status_code == 200, response.content
    asks = response.json()["asks"]
    assert asks and all(isinstance(q, str) for q in asks)
    assert any("House" in q for q in asks)  # the fake opportunity's families


@pytest.mark.django_db
def test_the_asks_api_is_empty_when_connect_fails(aiki, monkeypatch):
    def boom(session):
        raise service.ConnectWebError("down")

    monkeypatch.setattr(service, "list_opportunities", boom)
    assert aiki.get(reverse("connect_web:api_aiki_asks")).json() == {"asks": []}


@pytest.mark.django_db
def test_aiki_start_visit_names_the_family(aiki):
    html = aiki.get(reverse("connect_web:opportunities")).content.decode()
    base = reverse("connect_web:form_entry", args=[OPP, "deliver"])
    assert f'href="{base}?family=' in html and "&amp;name=House" in html
    html = aiki.get(reverse("connect_web:opportunities") + "?view=visits").content.decode()
    assert 'data-testid="ak-start-visit"' in html
