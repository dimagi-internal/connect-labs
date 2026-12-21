"""The headless API (headless.py, api.CasesView / FillFormView) and the Sprouts pages on top of it.

The app here is shaped like the Sprouts newborn-screening app: a "Babies" module showing its forms
first ("Register baby", "Update screens"), whose follow-up form leads to a paged case list keyed
by property-id headers, and a form whose questions are bound to those properties.
"""

import json

import pytest
from django.test import Client
from django.urls import reverse

from connect_labs.connect_web import headless, service
from connect_labs.connect_web.models import FormSession

from . import fakes

pytestmark = pytest.mark.django_db

OPP = fakes.OPP_UUID
FORM_SESSION = "5b1e7c2a-0f3d-4d6e-8a90-1c2d3e4f5a6b"
BABIES = [f"b0000000-0000-4000-8000-{i:012d}" for i in range(1, 24)]  # 23 babies: three pages of 10


def _menu(*labels, title="Sprouts"):
    return {
        "type": "commands",
        "title": title,
        "selections": [],
        "commands": [{"index": i, "displayText": label} for i, label in enumerate(labels)],
    }


def _case_page(body):
    per = body.get("cases_per_page") or 10
    offset = body.get("offset") or 0
    ids = BABIES[offset : offset + per]
    return {
        "type": "entities",
        "title": "Babies",
        "selections": body["selections"],
        "headers": ["child_name", "heel_status", "", "followup"],
        "entities": [
            {"id": case_id, "data": [f"Baby {n}", "open" if n == 1 else "none", "hidden", "Hearing: Pending"]}
            for n, case_id in enumerate(ids, start=1 + offset)
        ],
        "actions": [],
        "pageCount": -(-len(BABIES) // per),
        "currentPage": offset // per,
    }


def _question(ix, qid, answer, datatype="str", choices=None):
    return {
        "type": "question",
        "ix": ix,
        "datatype": datatype,
        "control": 1,
        "caption": qid,
        "required": 0,
        "relevant": 0,
        "answer": answer,
        "style": None,
        "binding": f"/data/screens/{qid}",
        "question_id": qid,
        "choices": choices,
    }


def _update_screens():
    return {
        "session_id": FORM_SESSION,
        "title": "Update screens",
        "selections": ["0", "1", BABIES[0]],
        "tree": [
            {
                "type": "sub-group",
                "ix": "0",
                "caption": "Screens",
                "children": [
                    _question("0,0", "heel_result", 1, "select", ["Not updated yet", "No change", "Screened, passed"]),
                    _question("0,1", "heel_status", "open"),
                    _question("0,2", "heel_note", "In NICU, not yet screened"),
                ],
            },
            _question("1", "last_updated", "2026-11-10", "date"),
        ],
    }


@pytest.fixture
def sprouts(client, staff, pool_worker, servers):
    servers.opportunities = [fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"})]
    fp = servers.formplayer
    fp.responses["navigate_menu_start"] = _menu("Babies", "Facility reports")
    fp.navigation = {
        ("0",): _menu("Register baby", "Update screens", title="Babies"),
        ("1",): _menu("Start monthly report", "Update monthly report", title="Facility reports"),
        ("0", "1"): _case_page,
        ("0", "1", BABIES[0]): _update_screens(),
    }
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    return client


def post(client, name, body, opp=OPP):
    return client.post(
        reverse(f"connect_web:api_{name}", args=[opp, "deliver"]),
        data=json.dumps(body),
        content_type="application/json",
    )


# -- listing a module's cases ---------------------------------------------------------------


def test_cases_are_listed_by_header_across_every_page(sprouts, servers):
    response = post(sprouts, "cases", {"module": "Babies", "form": "Update screens"})
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["columns"] == ["child_name", "heel_status", "followup"]  # the hidden column is left out
    assert [c["case_id"] for c in data["cases"]] == BABIES
    assert data["cases"][0] == {
        "case_id": BABIES[0],
        "child_name": "Baby 1",
        "heel_status": "open",
        "followup": "Hearing: Pending",
    }
    # Read again at the largest page size: 23 cases are one page of 100.
    paged = [b for b in servers.formplayer.body_for("navigate_menu") if b.get("cases_per_page")]
    assert [(b["offset"], b["cases_per_page"]) for b in paged] == [(0, 100)]
    # As the worker, on the released build: the server chose who and which app.
    body = servers.formplayer.body_for("navigate_menu")[-1]
    assert body["domain"] == "nets-deliver" and body["app_id"] == fakes.BUILD_IDS["deliverapp456"]


def test_a_module_that_shows_forms_first_needs_the_follow_up_form_named(sprouts):
    response = post(sprouts, "cases", {"module": "Babies"})
    assert response.status_code == 400
    assert "Update screens" in response.json()["error"]["message"]


def test_an_unknown_menu_or_form_is_a_404(sprouts):
    response = post(sprouts, "cases", {"module": "Mothers", "form": "Update screens"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == headless.MODULE_NOT_FOUND
    assert "Babies" in response.json()["error"]["message"]
    response = post(sprouts, "cases", {"module": "babies", "form": "Close baby"})
    assert response.status_code == 404 and response.json()["error"]["code"] == headless.FORM_NOT_FOUND


def test_labels_match_without_case_or_extra_spaces(sprouts):
    assert post(sprouts, "cases", {"module": " babies ", "form": "update  SCREENS"}).status_code == 200


# -- filling in a form ----------------------------------------------------------------------


def test_a_form_is_opened_on_the_case_answered_by_question_id_and_submitted(sprouts, servers):
    response = post(
        sprouts,
        "fill_form",
        {
            "module": "Babies",
            "form": "Update screens",
            "case_id": BABIES[0],
            "answers": {"heel_result": "Screened, passed", "heel_status": "complete", "last_updated": "2026-11-10"},
        },
    )
    assert response.status_code == 200, response.content
    assert response.json()["submitted"] is True
    fp = servers.formplayer
    assert fp.body_for("navigate_menu")[-1]["selections"] == ["0", "1", BABIES[0]]
    # Only what changes is answered (the select by its label → its 1-based number); the
    # unchanged date is left alone.
    assert [(b["ix"], b["answer"]) for b in fp.body_for("answer")] == [("0,0", 3), ("0,1", "complete")]
    # Submitted with every answer the form holds, the defaults included.
    submitted = fp.body_for("submit-all")[-1]
    assert submitted["answers"] == {
        "0,0": 3,
        "0,1": "complete",
        "0,2": "In NICU, not yet screened",
        "1": "2026-11-10",
    }
    assert submitted["prevalidated"] is True
    # Closed: the form session is forgotten, and what a submit changes was dropped.
    assert not FormSession.objects.filter(session_id=FORM_SESSION).exists()


def test_a_submit_drops_what_it_changes(sprouts, monkeypatch):
    calls = []
    monkeypatch.setattr(service, "form_submitted", lambda ws, opp, kind: calls.append((str(opp), kind)))
    post(
        sprouts,
        "fill_form",
        {"module": "Babies", "form": "Update screens", "case_id": BABIES[0], "answers": {"heel_note": ""}},
    )
    assert calls == [(OPP, "deliver")]


def test_an_unknown_question_id_is_refused_before_anything_is_answered(sprouts, servers):
    response = post(
        sprouts,
        "fill_form",
        {"module": "Babies", "form": "Update screens", "case_id": BABIES[0], "answers": {"mother_name": "X"}},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == headless.QUESTION_NOT_FOUND
    assert servers.formplayer.body_for("answer") == [] and servers.formplayer.body_for("submit-all") == []


@pytest.mark.parametrize("hidden_answer, submitted", [("complete", False), ("", True)])
def test_an_answer_that_hides_a_later_question_is_reported_not_a_500(
    sprouts, servers, monkeypatch, hidden_answer, submitted
):
    # Answering heel_result makes heel_status non-relevant: Formplayer's next tree leaves it out.
    tree = _update_screens()["tree"]
    tree[0]["children"] = [q for q in tree[0]["children"] if q["question_id"] != "heel_status"]
    monkeypatch.setattr(headless.engine, "answer", lambda ws, sid, ix, value: ({"status": "accepted"}, tree))
    response = post(
        sprouts,
        "fill_form",
        {
            "module": "Babies",
            "form": "Update screens",
            "case_id": BABIES[0],
            "answers": {"heel_result": "Screened, passed", "heel_status": hidden_answer},
        },
    )
    assert response.status_code == 200, response.content
    assert response.json()["submitted"] is submitted
    if not submitted:
        assert "heel_status" in response.json()["errors"]
        assert servers.formplayer.body_for("submit-all") == []


def test_hq_refusing_the_form_is_reported_not_raised(sprouts, servers):
    servers.formplayer.responses["submit-all"] = "submit_error"
    response = post(
        sprouts,
        "fill_form",
        {"module": "Babies", "form": "Update screens", "case_id": BABIES[0], "answers": {}},
    )
    assert response.status_code == 200
    assert response.json()["submitted"] is False and response.json()["message"]


@pytest.mark.parametrize(
    "body",
    [
        {"module": "", "form": "Update screens"},
        {"module": "Babies\n", "form": "Update screens"},
        {"module": "Babies", "form": "Update screens", "case_id": "../etc", "answers": {}},
        {"module": "Babies", "form": "Update screens", "case_id": "action 0", "answers": {}},
        {"module": "Babies", "form": "Update screens", "case_id": BABIES[0], "answers": {"bad id": 1}},
        {"module": "Babies", "form": "Update screens", "case_id": BABIES[0], "answers": ["heel_result"]},
        {"module": "Babies", "form": "Update screens", "case_id": BABIES[0], "answers": {"heel_note": "x" * 20_001}},
    ],
)
def test_bad_input_is_a_400_and_nothing_is_answered(sprouts, servers, body):
    name = "fill_form" if "answers" in body else "cases"
    assert post(sprouts, name, body).status_code == 400
    assert servers.formplayer.body_for("answer") == [] and servers.formplayer.body_for("submit-all") == []


def test_the_headless_api_keeps_the_players_scoping(sprouts, staff):
    # Another opportunity than the worker's: refused before the engine is called.
    response = post(sprouts, "cases", {"module": "Babies", "form": "Update screens"}, opp="other-opp")
    assert response.status_code == 403
    # Without a CSRF token: refused.
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(staff)
    response = strict.post(
        reverse("connect_web:api_cases", args=[OPP, "deliver"]),
        data=json.dumps({"module": "Babies", "form": "Update screens"}),
        content_type="application/json",
    )
    assert response.status_code == 403 and response.json()["error"]["code"] == "CSRF_FAILED"


def test_a_deliver_app_needs_a_claim(sprouts, servers):
    servers.opportunities = [fakes.opportunity()]
    response = post(sprouts, "cases", {"module": "Babies", "form": "Update screens"})
    assert response.status_code == 409 and response.json()["error"]["code"] == "NOT_CLAIMED"


def test_an_oversized_body_is_refused_unread(sprouts):
    response = sprouts.post(
        reverse("connect_web:api_fill_form", args=[OPP, "deliver"]),
        data="{}",
        content_type="application/json",
        HTTP_CONTENT_LENGTH=str(3 * 1024 * 1024),
    )
    assert response.status_code == 413


def test_question_ids_come_from_the_binding():
    assert headless.question_id({"binding": "/data/screens/heel_result"}) == "heel_result"
    assert headless.question_id({"question_id": "q"}) == "q"
    tree = _update_screens()["tree"]
    assert set(headless.ix_by_question_id(tree)) == {"heel_result", "heel_status", "heel_note", "last_updated"}


# -- the pages --------------------------------------------------------------------------------


def test_the_pages_need_a_checked_out_worker(client, staff):
    client.force_login(staff)
    response = client.get(reverse("connect_web:sprouts"))
    assert response.status_code == 200
    assert b'data-testid="sp-pick-worker"' in response.content and b"sp-config" not in response.content


def test_the_home_tries_claimed_opportunities_sprouts_first(sprouts, servers):
    other = fakes.opportunity(
        id=78, opportunity_id="0c0c0c0c-0000-4000-8000-000000000078", name="Another", claim={"max_payments": 1}
    )
    unclaimed = fakes.opportunity(id=79, opportunity_id="0c0c0c0c-0000-4000-8000-000000000079", name="Sprouts old")
    servers.opportunities = [
        other,
        unclaimed,
        fakes.opportunity(name="Sprouts Newborn Screening", claim={"max_payments": 20}),
    ]
    response = sprouts.get(reverse("connect_web:sprouts"))
    config = response.context["sprouts_config"]
    assert [c["id"] for c in config["candidates"]] == [OPP, other["opportunity_id"]]
    assert config["page"] == "home" and config["csrfToken"]
    assert b"connect-web-sprouts-bundle.js" in response.content
    # No token, HQ username or domain reaches the page.
    assert b"hq-1" not in response.content and b"nets-deliver" not in response.content


def test_the_report_page_carries_its_case_and_an_explicit_opportunity(sprouts):
    response = sprouts.get(reverse("connect_web:sprouts_report", args=["r1"]) + f"?opportunity={OPP}")
    config = response.context["sprouts_config"]
    assert config["page"] == "report" and config["caseId"] == "r1"
    assert config["explicit"] is True and [c["id"] for c in config["candidates"]] == [OPP]


#: Every Sprouts page: (url name, args, the path client.ts builds, the page name the bundle draws).
SPROUTS_PAGES = [
    ("sprouts_child", ["c1"], "/connect-web/x/sprouts/child/c1/"),
    ("sprouts_followup", ["f1"], "/connect-web/x/sprouts/followup/f1/"),
    ("sprouts_list", ["hearing"], "/connect-web/x/sprouts/list/hearing/"),
    ("sprouts_records", [], "/connect-web/x/sprouts/records/"),
    ("sprouts_reports", [], "/connect-web/x/sprouts/reports/"),
    ("sprouts_partners", [], "/connect-web/x/sprouts/partners/"),
    (
        "sprouts_partner",
        ["parkview-regional-medical-center"],
        "/connect-web/x/sprouts/partners/parkview-regional-medical-center/",
    ),
    ("sprouts_settings", [], "/connect-web/x/sprouts/settings/"),
    ("sprouts_help", [], "/connect-web/x/sprouts/help/"),
]


@pytest.mark.parametrize(
    "name, args, page, case_id, key",
    [
        ("sprouts_child", ["c1"], "child", "c1", ""),
        ("sprouts_followup", ["f1"], "followup", "f1", ""),
        *[("sprouts_list", [k], "list", "", k) for k in ("hearing", "assignments", "early", "guides", "transfers")],
        ("sprouts_records", [], "records", "", ""),
        ("sprouts_reports", [], "reports", "", ""),
        ("sprouts_partners", [], "partners", "", ""),
        ("sprouts_partner", ["sidney-lois-eskenazi-hospital"], "partner", "", "sidney-lois-eskenazi-hospital"),
        ("sprouts_settings", [], "settings", "", ""),
        ("sprouts_help", [], "help", "", ""),
    ],
)
def test_every_page_renders_the_bundle_with_its_page_name_and_keeps_the_opportunity(
    sprouts, pool_worker, name, args, page, case_id, key
):
    response = sprouts.get(reverse(f"connect_web:{name}", args=args) + f"?opportunity={OPP}&chip=x")
    assert response.status_code == 200
    config = response.context["sprouts_config"]
    assert (config["page"], config["caseId"], config["key"]) == (page, case_id, key)
    # Opened with an opportunity: every link the bundle builds keeps it (client.ts oppOf).
    assert config["explicit"] is True and [c["id"] for c in config["candidates"]] == [OPP]
    assert config["worker"] == {"name": pool_worker.display_name}
    assert b"connect-web-sprouts-bundle.js" in response.content
    # The server sends no case data: the bundle reads it through the headless API.
    assert set(config) == {"page", "caseId", "key", "worker", "candidates", "explicit", "csrfToken", "today"}


def test_without_an_opportunity_the_pages_try_every_claimed_one(sprouts):
    config = sprouts.get(reverse("connect_web:sprouts_records")).context["sprouts_config"]
    assert config["explicit"] is False and config["page"] == "records"


@pytest.mark.parametrize(
    "name, args", [("sprouts_list", ["nope"]), ("sprouts_partner", ["Bad Slug"]), ("sprouts_partner", ["-x"])]
)
def test_an_unknown_worklist_or_facility_is_a_404(sprouts, name, args):
    assert sprouts.get(reverse(f"connect_web:{name}", args=args)).status_code == 404


def test_the_new_pages_need_a_checked_out_worker_too(client, staff):
    client.force_login(staff)
    response = client.get(reverse("connect_web:sprouts_child", args=["c1"]))
    assert response.status_code == 200 and b'data-testid="sp-pick-worker"' in response.content
    assert b"/connect-web/workers/?next=/connect-web/x/sprouts/child/c1/" in response.content


def test_an_opportunity_the_worker_does_not_have_is_said_plainly(sprouts):
    response = sprouts.get(reverse("connect_web:sprouts") + "?opportunity=nope")
    assert "sprouts_config" not in response.context and response.context["error"]


def test_the_routes_the_sprouts_bundle_builds_match_the_urls():
    """static/connect_web/sprouts/client.ts builds these from fixed routes."""
    assert reverse("connect_web:api_cases", args=["X", "deliver"]) == "/connect-web/api/opportunities/X/deliver/cases/"
    assert (
        reverse("connect_web:api_fill_form", args=["X", "deliver"])
        == "/connect-web/api/opportunities/X/deliver/fill-form/"
    )
    for route in ("forms", "contract", "cases", "case", "submit"):
        assert (
            reverse(f"connect_web:api_direct_{route}", args=["X", "deliver"])
            == f"/connect-web/api/opportunities/X/deliver/direct/{route}/"
        )
    assert reverse("connect_web:sprouts") == "/connect-web/x/sprouts/"
    assert reverse("connect_web:sprouts_report", args=["C"]) == "/connect-web/x/sprouts/report/C/"
    for name, args, path in SPROUTS_PAGES:
        assert reverse(f"connect_web:{name}", args=args) == path
    assert reverse("connect_web:workers") == "/connect-web/workers/"


# -- getting to the pages -----------------------------------------------------------------------


def test_picking_a_worker_from_the_sprouts_notice_comes_back_to_sprouts(client, staff, pool_worker):
    client.force_login(staff)
    notice = client.get(reverse("connect_web:sprouts"))
    assert b"/connect-web/workers/?next=/connect-web/x/sprouts/" in notice.content
    picker = client.get(reverse("connect_web:workers"), {"next": reverse("connect_web:sprouts")})
    assert b'name="next" value="/connect-web/x/sprouts/"' in picker.content
    assert b'target="_top"' in picker.content  # out of present mode's phone frame
    response = client.post(
        reverse("connect_web:workers"), {"pool_worker": pool_worker.pk, "next": reverse("connect_web:sprouts")}
    )
    assert response.status_code == 302 and response["Location"] == reverse("connect_web:sprouts")


@pytest.mark.parametrize(
    "target", ["https://evil.example/", "//evil.example/connect-web/", "/labs/other/", "/connect-web/workers/"]
)
def test_the_picker_only_returns_to_connect_web_pages(client, staff, pool_worker, target):
    client.force_login(staff)
    response = client.post(reverse("connect_web:workers"), {"pool_worker": pool_worker.pk, "next": target})
    assert response["Location"] == reverse("connect_web:opportunities")


def test_my_opportunities_links_to_sprouts_for_a_claimed_sprouts_opportunity(client, staff, pool_worker, servers):
    servers.opportunities = [fakes.opportunity(name="Sprouts Newborn Screening", claim={"max_payments": 20})]
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    response = client.get(reverse("connect_web:opportunities"))
    assert b'data-testid="cw-custom-page"' in response.content
    assert b'href="/connect-web/x/sprouts/" target="_top"' in response.content


def test_my_opportunities_has_no_sprouts_link_otherwise(client, staff, pool_worker, servers):
    servers.opportunities = [fakes.opportunity(name="Malaria nets", claim={"max_payments": 20})]
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    assert b"cw-custom-page" not in client.get(reverse("connect_web:opportunities")).content
