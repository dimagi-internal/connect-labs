"""Changes and feedback: the Feedback log read live, only its shown columns, and said plainly when it cannot be read.
All rows invented."""

import pytest
from django.urls import reverse

from connect_labs.effectiveness import feedback_log

HEAD = "ID|Model|Category|Type of change|From|Tab and cell|Feedback|Current wording|Proposed change|Approved?|Done?"
ROW = "FB-901|CHC|Clarity|Minor (wording)|A reviewer, 1 Jan|Inputs E1|Say what the share is.|old words|a working note"
CELLS = [
    HEAD.split("|") + ["Planned for version"],
    ROW.split("|") + ["Yes", "Released", "1.1"],
    ["", "", "", "", "", "", "a stray line with no ID"],
    ["FB-902", "KC", "Correction"],
]


def test_only_the_shown_columns_leave_the_sheet():
    rows = feedback_log.rows_from(CELLS)
    assert [r["id"] for r in rows] == ["FB-901", "FB-902"]
    assert set(rows[0]) == set(feedback_log.SHOWN.values())
    flat = " ".join(v for r in rows for v in r.values())
    assert "A reviewer" not in flat and "working note" not in flat and "old words" not in flat
    assert rows[0]["done"] == "Released" and rows[1]["feedback"] == ""


def test_a_moved_column_still_reads():
    moved = [[h for h in CELLS[0] if h != "Category"] + ["Category"]]
    moved.append([v for i, v in enumerate(CELLS[1]) if i != 2] + ["Clarity"])
    assert feedback_log.rows_from(moved)[0]["category"] == "Clarity"


def test_not_connected_and_unreadable_are_said(settings):
    settings.CEA_FEEDBACK_LOG_SHEET = ""
    assert "not connected" in feedback_log.read()["error"]
    settings.CEA_FEEDBACK_LOG_SHEET = "sheet-id"

    def fails(_sid):
        raise RuntimeError("403")

    got = feedback_log.read(fails)
    assert "could not read" in got["error"] and got["url"].endswith("/sheet-id/edit")
    assert feedback_log.read(lambda _sid: CELLS)["rows"][0]["id"] == "FB-901"


@pytest.mark.django_db
def test_the_page_renders_versions_and_the_log(client, django_user_model, settings, monkeypatch):
    settings.CEA_FEEDBACK_LOG_SHEET = "sheet-id"
    monkeypatch.setattr(feedback_log, "_read_tab", lambda _sid: CELLS)
    client.force_login(django_user_model.objects.create_user(username="fb", password="x"))
    body = client.get(reverse("cea:changes"), {"model": "CHC"}).content.decode()
    assert 'data-testid="versions-table"' in body and "Changes and feedback" in body
    assert body.count('data-testid="feedback-row"') == 1 and "Say what the share is." in body
    assert "A reviewer" not in body
