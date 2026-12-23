"""The "Photo problem" dropdown on the bulk review screen.

The screen is shared by every audit workflow, so the list must reach only the programs
named in PHOTO_NOTE_REASONS_BY_PROGRAM. A choice is kept in the photo's ordinary note, so
no label may be the start of another: the note could then be read back as the wrong one.
"""

from django.template.loader import render_to_string

from connect_labs.audit.tests.test_ai_flagged_status_filter import _context, _StubSession
from connect_labs.audit.tests.test_bulk_assessment_template_html_integrity import _parse_x_data_attributes
from connect_labs.audit.views import PHOTO_NOTE_REASONS_BY_PROGRAM

MBW = 60


def _html(program):
    context = _context(program=program)
    return render_to_string("audit/bulk_assessment.html", {**context, "session": _StubSession()})


def test_the_mbw_program_gets_every_reason_in_order():
    labels = [r["label"] for r in _context(program=MBW)["photo_note_reasons"]]
    assert labels == [label for label, _ in PHOTO_NOTE_REASONS_BY_PROGRAM[MBW]]
    assert len(labels) == 8


def test_other_programs_keep_only_the_free_note():
    for program in (217, None):
        html = _html(program)
        assert "<select data-photo-note-reason" not in html
        assert "const photoNoteReasons = [];" in html
        assert 'placeholder="Add notes..."' in html


def test_the_dropdown_and_the_script_carry_the_same_labels():
    html = _html(MBW)
    assert html.count("<select data-photo-note-reason") == 1
    assert '<option value="Mother or baby&#x27;s photo"' in html
    assert "Mother or baby\\u0027s photo" in html
    assert 'placeholder="Add notes..."' in html


def test_the_photo_card_still_parses_as_one_piece():
    cards = [x for x in _parse_x_data_attributes(_html(MBW)) if "setNoteReason" in x]
    assert len(cards) == 1
    assert "retryAiReview" in cards[0]


def test_no_label_can_be_read_back_as_another():
    for reasons in PHOTO_NOTE_REASONS_BY_PROGRAM.values():
        labels = [label for label, _ in reasons]
        assert not [(a, b) for a in labels for b in labels if a != b and b.startswith(a)]
        assert not [label for label in labels if ": " in label]
