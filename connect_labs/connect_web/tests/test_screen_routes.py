"""A custom screen's requests, held on the server to what the screen's own code names."""

import base64
import json
from urllib.parse import parse_qs

import pytest
from django.core.cache import cache
from django.urls import reverse

from connect_labs.workflow import declared_reads

from . import fakes
from .test_direct import FOLLOW_UP, GOOD, LOG_CONTACT, USER, _searches, acting  # noqa: F401

pytestmark = pytest.mark.django_db
OPP = 77  # the number the sandbox binds, not the uuid
USES = {
    "forms": {"log": LOG_CONTACT},
    "case_types": ["hearing_followup"],
    "reads": ["restore", "search"],
    "queries": [{"name": "due", "endpoint_id": 12, "case_type": "baby", "user_param": "worker", "params": ["town"]}],
}


@pytest.fixture
def screen(acting, monkeypatch):  # noqa: F811
    """Posts as the sandbox's host page does for definition 5, whose code names `USES`."""
    cache.clear()
    kept = {"code": f"/* labs-screen\n{json.dumps(USES)}\n*/ function WorkflowUI() {{}}", "read_for": []}

    def code(request):
        kept["read_for"].append(declared_reads.reader(request))
        return kept["code"]

    monkeypatch.setattr(declared_reads, "reader_render_code", code)

    def post(route, sandbox_for="5", **body):
        return acting.post(
            reverse(f"connect_web:api_direct_{route}", args=[OPP, "deliver"]),
            body,
            content_type="application/json",
            headers={declared_reads.HEADER: sandbox_for} if sandbox_for else {},
        )

    post.kept = kept
    return post


def code_of(response) -> str:
    assert response.status_code == 400, response.content
    return response.json()["error"]["code"]


def test_a_screen_reads_and_saves_what_it_names(screen, servers):
    assert {c["case_type"] for c in screen("cases").json()["cases"]} == {"hearing_followup"}
    assert screen("contract", form=LOG_CONTACT).json()["eligible"] is True
    given = {"form": LOG_CONTACT, "case_id": FOLLOW_UP, "answers": GOOD}
    checked = screen("check", **given).json()
    assert checked["errors"] == {} and checked["questions"]["direction"]["asked"] is True
    assert servers.submissions == []
    assert screen("submit", **given).json()["submitted"] is True
    assert len(servers.submissions) == 1
    assert set(screen.kept["read_for"]) == {5}


def test_a_screen_is_refused_what_it_does_not_name(screen, servers):
    other = "http://openrosa.org/formdesigner/155A9BDF-98DC-4723-B64A-E406248A0A98"
    assert code_of(screen("cases", case_types=["baby"])) == "NOT_DECLARED"
    assert code_of(screen("search", case_type="baby")) == "NOT_DECLARED"
    for route in ("contract", "check", "submit"):
        assert code_of(screen(route, form=other, case_id=FOLLOW_UP, answers={})) == "NOT_DECLARED"
    assert code_of(screen("form_search", form=other, step="x")) == "NOT_DECLARED"
    assert code_of(screen("query", query="everyone")) == "QUERY_NOT_ALLOWED"
    assert servers.submissions == [] and _searches(servers) == []


def test_a_saved_query_is_run_as_the_worker_whatever_the_screen_sends(screen, servers):
    servers.search_answer = (200, "<results><case><n>3</n></case></results>")
    assert screen("query", query="due", values={"town": "Abc"}).json() == {"rows": [{"n": "3"}], "more": False}
    (call,) = _searches(servers)
    asked = parse_qs(call.content.decode())
    assert asked == {"case_type": ["baby"], "x_commcare_endpoint_id": ["12"], "worker": [USER], "town": ["Abc"]}
    for name in ("worker", "x_commcare_endpoint_id", "owner_id"):
        assert screen("query", query="due", values={name: "someone"}).status_code == 400
    assert len(_searches(servers)) == 1


def test_code_that_names_nothing_or_can_not_be_read_gets_nothing(screen, servers):
    for kept in ("function WorkflowUI() {}", None, '/* labs-screen {"user": "x"} */'):
        cache.clear()
        screen.kept["code"] = kept
        for route in ("project", "forms", "cases", "search", "query", "check", "submit"):
            assert code_of(screen(route)) == "NOT_DECLARED"
    screen.kept["code"] = f"/* labs-screen {json.dumps(USES)} */"
    assert screen("cases").status_code == 200
    cache.clear()
    screen.kept["code"] = None
    assert code_of(screen("cases", sandbox_for="none")) == "NOT_DECLARED"  # the host names no definition


def test_labs_own_pages_are_not_screens(screen):
    assert screen("cases", sandbox_for=None).status_code == 200
    assert code_of(screen("query", sandbox_for=None, query="due")) == "NOT_DECLARED"
    assert screen.kept["read_for"] == []


def test_the_project_check_says_what_is_missing(screen, servers):
    servers.search_answer = (404, "Not found")
    got = screen("project").json()
    assert got["ready"] is False and got["forms"]["log"]["ok"] and got["reads"]["restore"]["ok"]
    assert "case search" in got["reads"]["search"]["problem"] and "case search" in got["queries"]["due"]["problem"]


def test_a_saved_query_hq_fails_on_is_not_called_missing_search(screen, servers):
    servers.search_answer = (404, "\n<!DOCTYPE html><title>404 Not Found</title>")
    got = screen("query", query="due")
    assert code_of(got) == "SEARCH_REFUSED" and "case_id" in got.json()["error"]["message"]
    assert code_of(screen("search", case_type="hearing_followup")) == "SEARCH_NOT_AVAILABLE"


def test_files_are_read_from_the_request_and_bad_ones_refused(screen, servers):
    given = {"form": LOG_CONTACT, "case_id": FOLLOW_UP, "answers": GOOD}
    for files in ({"a.png": "not base64!"}, {"a.png": 5}, ["a.png"], {"": "aGk="}):
        assert screen("submit", files=files, **given).status_code == 400
    assert servers.submissions == []
    # A file no answer names isn't sent on: the form is refused.
    got = screen("submit", files={"a.png": base64.b64encode(b"x").decode()}, **given).json()
    assert got["submitted"] is False and servers.submissions == []


def test_the_uuid_and_the_number_name_the_same_opportunity(acting, servers):  # noqa: F811
    url = reverse("connect_web:api_direct_cases", args=[fakes.OPP_UUID, "deliver"])
    assert acting.post(url, {}, content_type="application/json").status_code == 200
