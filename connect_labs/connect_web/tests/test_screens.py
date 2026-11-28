"""Formplayer's screens rendered for an agent (`screens.py`), on the pinned Formplayer fixtures."""

from connect_labs.connect_web import engine, screens

from .fake_formplayer import fixture


def test_a_menu_lists_items_with_their_select_value():
    screen = screens.render_navigation(fixture("menu_start"), [])
    assert screen["screen"] == "menu"
    assert screen["path"] == []
    assert screen["title"] == "Nets Learn"
    assert screen["items"] == [
        {"select": "0", "label": "Module 1: Intro"},
        {"select": "1", "label": "Module 2: Using nets", "badge": "New"},
    ]


def test_a_case_list_shows_visible_columns_rows_and_actions():
    screen = screens.render_navigation(fixture("case_list"), ["0"])
    assert screen["screen"] == "case_list"
    assert screen["path"] == ["0"]
    assert screen["columns"] == ["Name", "Village", "Last visit"]  # the empty header is a hidden column
    assert screen["rows"][0] == {
        "select": "8c1a9f4e-1111-4b5e-9f00-000000000001",
        "values": {"Name": "Amina Yusuf", "Village": "Kano East", "Last visit": "2026-11-20"},
    }
    assert screen["actions"] == [{"select": "action 0", "label": "Register a household"}]
    assert (screen["page"], screen["page_count"]) == (0, 3)


def test_a_form_lists_questions_with_ix_type_choices_and_answers():
    form = fixture("form")
    screen = screens.render_navigation(form, [])
    assert screen["screen"] == "form"
    assert screen["session_id"] == form["session_id"]
    by_ix = {q["ix"]: q for q in screen["questions"]}
    assert by_ix["0"]["type"] == "label" and "answer" not in by_ix["0"]
    assert by_ix["1"] == {
        "ix": "1",
        "label": "Head of household name",
        "type": "text",
        "required": True,
        "answer": None,
        "answer_format": "text",
        "hint": "First and last name",
        "help": "As written on the ID card",
    }
    assert by_ix["9"]["choices"] == [
        {"value": 1, "label": "Yes"},
        {"value": 2, "label": "No"},
        {"value": 3, "label": "Not sure"},
    ]
    assert by_ix["5"]["type"] == "phone"
    assert by_ix["11"]["type"] == "combobox" and by_ix["12"]["type"] == "dropdown"
    assert by_ix["13,0"]["group"] == "Household"
    assert by_ix["15_0,0"]["group"] == "Member 1"
    assert by_ix["17"]["type"] == "signature" and by_ix["17"]["unsupported"] is True
    assert {"ix": "15_1", "action": "add", "label": "Add another member"} in screen["repeats"]
    assert {"ix": "15_0", "action": "delete", "label": "Member 1"} in screen["repeats"]
    assert "1" in screen["required_unanswered"] and "2" not in screen["required_unanswered"]


def test_a_case_search_is_unsupported():
    screen = screens.render_navigation({"type": "query", "title": "Find a household"}, ["0"])
    assert screen["screen"] == "unsupported"


def test_select_answers_may_be_labels():
    tree = fixture("form")["tree"]
    assert screens.coerce_answer(screens.find(tree, "9"), "no") == 2
    assert screens.coerce_answer(screens.find(tree, "9"), 3) == 3
    assert screens.coerce_answer(screens.find(tree, "9"), "1") == 1
    assert screens.coerce_answer(screens.find(tree, "10"), ["Adults", 1]) == [3, 1]
    assert screens.coerce_answer(screens.find(tree, "1"), "Amina") == "Amina"
    assert screens.coerce_answer(None, "anything") == "anything"


def test_answers_of_collects_every_answer_as_submit_all_takes_them():
    answers = engine.answers_of(fixture("form")["tree"])
    assert answers["0"] == "OK"  # a label
    assert answers["2"] == 4 and answers["1"] is None and answers["10"] == [1, 3]
    assert answers["15_0,0"] == "Ade"


def test_submit_results():
    assert screens.render_submit(fixture("submit_success"), None)["submitted"] is True
    tree = fixture("form")["tree"]
    refused = screens.render_submit(fixture("submit_validation_error"), tree)
    assert refused["submitted"] is False
    assert refused["errors"]["1"] == {"label": "Head of household name", "error": "An answer is required."}
    failed = screens.render_submit(fixture("submit_error"), tree)
    assert failed["submitted"] is False and "403 Forbidden" in failed["message"]
