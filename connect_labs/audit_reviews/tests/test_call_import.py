"""Gemini notes on an LLO call: only the link is kept, an import drafts outcomes and stores nothing."""

from types import SimpleNamespace

import httpx
import pytest

from connect_labs.audit_reviews import call_import, calls, service
from connect_labs.audit_reviews.models import CallNoteItem

# Fixtures: the KC Pulse runs the cases read (autouse) and a source with every proposed review open.
from connect_labs.audit_reviews.tests.test_calls import _fake_snapshot_reads  # noqa: F401
from connect_labs.audit_reviews.tests.test_calls import _add, _call, _world, opened  # noqa: F401

pytestmark = pytest.mark.django_db

DOC = "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit"


def _llo(source):
    return calls.llos(_world(source))[0]["key"]


# --- The link ------------------------------------------------------------------------------------


def test_only_a_google_doc_link_is_kept():
    assert call_import.clean_doc_url(DOC) == DOC
    assert call_import.clean_doc_url("") == ""
    assert call_import.doc_id("https://docs.google.com/document/u/0/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123/view")
    for bad in (
        "https://evil.example.org/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz",
        "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz",
        42,
    ):
        with pytest.raises(service.Refused, match="Google Doc"):
            call_import.clean_doc_url(bad)


def test_a_call_keeps_its_notes_link(opened):  # noqa: F811
    note = _call(opened, _llo(opened), notes_doc_url=DOC)
    assert note.notes_doc_url == DOC
    assert calls.note_info(note)["notes_doc_url"] == DOC
    with pytest.raises(service.Refused):
        calls.save_note(opened, {"id": note.pk, "notes_doc_url": "https://example.org/x"}, user=None, by="S")


# --- Drafting -------------------------------------------------------------------------------------


def _fake(monkeypatch, answer, text="Notes by Gemini\nWe discussed the FLW on leave."):
    seen = {}

    def ask(agenda, name, body):
        seen.update(agenda=agenda, name=name, text=body)
        return answer

    monkeypatch.setattr(call_import, "read_doc", lambda url: ("PIPN call - Notes by Gemini", text))
    monkeypatch.setattr(call_import, "_ask_model", ask)
    return seen


def test_drafts_are_tied_to_the_calls_own_points_and_nothing_is_stored(opened, monkeypatch):  # noqa: F811
    note = _call(opened, _llo(opened), notes_doc_url=DOC)
    a = _add(opened, note, kind="point", point="FLW on leave")
    b = _add(opened, note, item_id="i2", kind="point", point="Supervisor visits")
    seen = _fake(
        monkeypatch,
        {
            "points": [
                {"id": a.pk, "status": "discussed", "outcome": "She was on leave for two weeks; back Monday."},
                {"id": b.pk, "status": "not_covered", "outcome": "should be dropped"},
                {"id": 999999, "status": "discussed", "outcome": "not on this call"},
                {"id": True, "status": "discussed", "outcome": "a bool is not an id"},
            ],
            "other_topics": ["Stock of weighing scales", " "],
        },
    )
    out = call_import.draft_outcomes(note)
    assert out["points"] == {
        a.pk: {"status": "discussed", "outcome": "She was on leave for two weeks; back Monday."},
        b.pk: {"status": "not_covered", "outcome": ""},
    }
    assert out["other_topics"] == ["Stock of weighing scales"]
    assert {x["id"] for x in seen["agenda"]} == {a.pk, b.pk}
    # Nothing is written: staff accept a draft into a point themselves.
    a.refresh_from_db()
    assert (a.status, a.outcome) == (CallNoteItem.TO_DISCUSS, "")


def test_an_unknown_status_is_read_as_not_covered(opened, monkeypatch):  # noqa: F811
    note = _call(opened, _llo(opened), notes_doc_url=DOC)
    a = _add(opened, note, kind="point", point="FLW on leave")
    _fake(monkeypatch, {"points": [{"id": a.pk, "status": "maybe", "outcome": "x"}], "other_topics": []})
    assert call_import.draft_outcomes(note)["points"][a.pk] == {"status": "not_covered", "outcome": ""}


def test_an_import_needs_a_link_points_and_a_planned_call(opened, monkeypatch):  # noqa: F811
    _fake(monkeypatch, {"points": [], "other_topics": []})
    note = _call(opened, _llo(opened))
    with pytest.raises(service.Refused, match="link to the call's Gemini notes"):
        call_import.draft_outcomes(note)
    calls.save_note(opened, {"id": note.pk, "notes_doc_url": DOC}, user=None, by="S")
    note.refresh_from_db()
    with pytest.raises(service.Refused, match="no points"):
        call_import.draft_outcomes(note)
    _add(opened, note, kind="point", point="FLW on leave")
    calls.mark_held(opened, note.pk, {}, user=None, by="S")
    note.refresh_from_db()
    with pytest.raises(service.Refused, match="marked held"):
        call_import.draft_outcomes(note)


def test_a_model_failure_asks_to_try_again(opened, monkeypatch):  # noqa: F811
    note = _call(opened, _llo(opened), notes_doc_url=DOC)
    _add(opened, note, kind="point", point="FLW on leave")
    monkeypatch.setattr(call_import, "read_doc", lambda url: ("Notes", "text"))

    def broken(*a):
        raise RuntimeError("overloaded")

    monkeypatch.setattr(call_import, "_ask_model", broken)
    with pytest.raises(service.Refused, match="Try again"):
        call_import.draft_outcomes(note)


# --- Reading the Doc ------------------------------------------------------------------------------


class _Drive:
    def __init__(self, credentials=None, timeout=None, status=None, mime=call_import.GOOGLE_DOC):
        self.status, self.mime = status, mime

    def _fail(self):
        from connect_labs.labs.synthetic.gdrive import DriveAPIError

        request = httpx.Request("GET", "https://www.googleapis.com/drive/v3/files/x")
        err = httpx.HTTPStatusError("no", request=request, response=httpx.Response(self.status, request=request))
        raise DriveAPIError("failed") from err

    def get_metadata(self, fid):
        if self.status:
            self._fail()
        return {"id": fid, "name": "PIPN - Notes by Gemini", "mimeType": self.mime}

    def export_file(self, fid, mime):
        return "﻿Summary\nWe discussed the FLW.".encode()


def _drive(monkeypatch, **kw):
    from connect_labs.labs.synthetic import gdrive

    monkeypatch.setattr(
        call_import,
        "_credentials",
        lambda: SimpleNamespace(service_account_email="reader@example.iam.gserviceaccount.com"),
    )
    monkeypatch.setattr(gdrive, "DriveClient", lambda credentials=None, timeout=None: _Drive(**kw))


def test_a_doc_is_read_as_text(monkeypatch):
    _drive(monkeypatch)
    assert call_import.read_doc(DOC) == ("PIPN - Notes by Gemini", "Summary\nWe discussed the FLW.")


def test_a_doc_labs_cannot_open_says_who_to_share_it_with(monkeypatch):
    _drive(monkeypatch, status=403)
    with pytest.raises(service.Refused, match="Share the Doc with reader@example.iam.gserviceaccount.com"):
        call_import.read_doc(DOC)


def test_only_a_google_doc_is_read(monkeypatch):
    _drive(monkeypatch, mime="application/vnd.google-apps.spreadsheet")
    with pytest.raises(service.Refused, match="not a Google Doc"):
        call_import.read_doc(DOC)


def test_without_a_drive_key_it_says_so(monkeypatch):
    monkeypatch.setattr(call_import, "_credentials", lambda: None)
    with pytest.raises(service.Refused, match="not set up"):
        call_import.read_doc(DOC)
    assert call_import.reader_email() is None
