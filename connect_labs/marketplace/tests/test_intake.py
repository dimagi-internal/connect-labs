"""A round whose answers stopped arriving says so, and why. All data invented."""

import datetime as dt

import httpx
import pytest
from django.urls import reverse
from django.utils import timezone

from connect_labs.marketplace import directory, eoi, form_structure, intake, queries
from connect_labs.marketplace.importer import run_import
from connect_labs.marketplace.tests.test_eoi import RESPONSES, ROUND_ROWS
from connect_labs.marketplace.tests.test_importer import _clean_lock, sheet  # noqa: F401
from connect_labs.solicitations.local_models import Solicitation
from connect_labs.solicitations.tests.factories import make_user

pytestmark = pytest.mark.django_db

SLUG = "demo-2026"
OPEN_FORM = {"title": "Demo", "items": []}


@pytest.fixture
def deadline():
    return timezone.localdate() + dt.timedelta(days=6)


@pytest.fixture
def open_call(sheet, deadline, monkeypatch):  # noqa: F811
    """The directory sheet says the call is published and its deadline is ahead; its form is open."""
    row = [*ROUND_ROWS[1]]
    row[3], row[5], row[11] = "Published", deadline.isoformat(), "https://forms.invalid/viewform"
    sheet["tabs"][directory.ROUNDS_TAB] = [ROUND_ROWS[0], row]
    monkeypatch.setattr(form_structure, "fetch", lambda url: OPEN_FORM)
    return sheet


def closed(url):
    raise form_structure.FormClosed("the form no longer takes answers")


def warnings():
    return [w["warning"] for w in run_import(eoi_rounds=True, open_only=False)["rounds"]["intake_warnings"]]


def test_an_open_call_whose_form_takes_answers_has_nothing_to_say(open_call):
    assert warnings() == []
    [form] = intake.report(Solicitation.objects.get(slug=SLUG))["forms"]
    assert (form["in_sheet"], form["in_labs"], form["accepting_answers"]) == (2, 2, True)
    assert form["newest_in_sheet"].startswith("2026-03-05")
    assert form["newest_in_labs"].startswith("2026-03-05")


def test_a_form_closed_before_the_deadline_is_said_everywhere(open_call, deadline, monkeypatch, client):
    monkeypatch.setattr(form_structure, "fetch", closed)
    said = (
        f"{SLUG}: its Google Form no longer takes answers, but the round is open until "
        f"{deadline:%-d %B %Y}. Newest answer: 5 March 2026."
    )
    assert warnings() == [said]

    url = reverse("marketplace:round", args=[SLUG])
    client.force_login(make_user("reader", email="d@dimagi.com"))
    assert said in client.get(url).content.decode()
    client.force_login(make_user("outsider"))
    assert "no longer takes answers" not in client.get(url).content.decode()


def test_a_form_closed_with_its_round_is_as_it_should_be(sheet, monkeypatch):  # noqa: F811
    monkeypatch.setattr(form_structure, "fetch", closed)
    assert warnings() == []


def test_a_page_that_cannot_be_read_is_not_called_closed(open_call, monkeypatch):
    def broken(url):
        raise form_structure.FormUnreadable("restricted")

    monkeypatch.setattr(form_structure, "fetch", broken)
    assert warnings() == []
    [form] = intake.report(Solicitation.objects.get(slug=SLUG))["forms"]
    assert form["accepting_answers"] is None


def test_answers_going_to_a_newer_tab_are_said(open_call, monkeypatch):
    monkeypatch.setattr(directory, "tab_titles", lambda sid: ["Form Responses 1", "Notes", "Form Responses 2"])
    [said] = warnings()
    assert "'Form Responses 2'" in said


def test_tab_names_that_cannot_be_read_do_not_stop_the_import(open_call, monkeypatch):
    def denied(sid):
        raise httpx.ConnectError("no")

    monkeypatch.setattr(directory, "tab_titles", denied)
    assert warnings() == []
    assert Solicitation.objects.get(slug=SLUG).responses.count() == 2


@pytest.mark.parametrize(
    "configured, titles, newer",
    [
        ("", ["Form Responses 1", "Form Responses 2"], ["Form Responses 2"]),
        ("Form Responses 2", ["Form Responses 1", "Form Responses 2"], []),
        ("Form responses 1", ["Form Responses 1"], []),
        ("Réponses au formulaire 1", ["Réponses au formulaire 3"], ["Réponses au formulaire 3"]),
        ("Answers", ["Form Responses 9"], []),
    ],
)
def test_which_tabs_are_newer(configured, titles, newer):
    assert intake.newer_response_tabs(configured, titles) == newer


def test_labs_and_the_sheet_disagreeing_is_said(open_call):
    run_import(eoi_rounds=True)
    round_ = Solicitation.objects.get(slug=SLUG)
    round_.responses.filter(source_row=3).delete()
    assert intake.report(round_)["warnings"] == [f"{SLUG}: its sheet held 2 answers when last read, labs has 1."]


def test_a_sheet_that_can_no_longer_be_read_is_said_and_its_last_reading_kept(open_call, monkeypatch):
    run_import(eoi_rounds=True)
    good = directory.read_tab

    def read_tab(sid, tab):
        if tab == "Form Responses 1":
            raise httpx.ConnectError("no")
        return good(sid, tab)

    monkeypatch.setattr(directory, "read_tab", read_tab)
    assert warnings() == [f"{SLUG}: its sheet could not be read at the last import."]
    [form] = intake.report(Solicitation.objects.get(slug=SLUG))["forms"]
    assert form["in_sheet"] == 2


def test_an_open_round_not_read_for_a_day_is_said(open_call):
    run_import(eoi_rounds=True)
    round_ = Solicitation.objects.get(slug=SLUG)
    read_at = timezone.now() - intake.STALE_AFTER - dt.timedelta(minutes=1)
    round_.forms[0]["intake"]["read_at"] = read_at.isoformat()
    round_.save(update_fields=["forms"])
    [said] = intake.report(round_)["warnings"]
    assert "was last read on" in said
    round_.status = "closed"
    round_.save(update_fields=["status"])
    queries.invalidate()
    assert intake.report(round_)["warnings"] == []


def test_a_form_moved_to_another_sheet_forgets_what_the_old_one_held(open_call):
    run_import(eoi_rounds=True)
    row = open_call["tabs"][directory.ROUNDS_TAB][1]
    row[13] = "Form Responses 2"
    rounds, _ = directory.parse_rounds(open_call["tabs"][directory.ROUNDS_TAB])
    eoi.upsert_rounds(rounds)
    assert "intake" not in Solicitation.objects.get(slug=SLUG).forms[0]


def test_google_sends_a_closed_form_to_closedform(monkeypatch):
    def answer(request):
        if request.url.path.endswith("/viewform"):
            return httpx.Response(302, headers={"location": str(request.url).replace("viewform", "closedform")})
        return httpx.Response(200, text="Ce formulaire n'accepte plus de réponses")

    monkeypatch.undo()  # the conftest's stand-in for the page fetch
    real = httpx.Client
    monkeypatch.setattr(httpx, "get", lambda url, **kw: real(transport=httpx.MockTransport(answer)).get(url, **kw))
    with pytest.raises(form_structure.FormClosed):
        form_structure.fetch("https://docs.google.com/forms/d/e/abc/viewform")


def test_the_responses_are_still_what_the_sheet_holds(open_call):
    run_import(eoi_rounds=True)
    assert Solicitation.objects.get(slug=SLUG).responses.count() == len(RESPONSES) - 1
