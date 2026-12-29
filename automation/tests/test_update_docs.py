import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import update_docs  # noqa: E402


def test_no_feature_maps_to_a_developer_doc():
    """Developer docs are written by hand for engineers on other systems; the plain-English
    updater must never be pointed at one."""
    assert not [f for f in update_docs.FEATURE_TO_DOC_FILE.values() if update_docs.is_developer_doc(f)]


def test_every_mapped_help_page_exists_and_is_reached_by_some_path():
    root = Path(__file__).parents[2]
    assert [f for f in update_docs.FEATURE_TO_DOC_FILE.values() if not (root / f).is_file()] == []
    assert set(update_docs.FEATURE_TO_DOC_FILE) <= set(update_docs.PREFIX_TO_FEATURE.values())


@pytest.mark.parametrize(
    "path",
    [
        "connect_labs/labsdata/kept.py",
        "connect_labs/static/labsdata/data.js",
        "connect_labs/templates/labsdata/index.html",
    ],
)
def test_a_data_page_change_updates_the_data_spaces_page(path):
    assert (root := Path(__file__).parents[2] / path).is_file(), root
    assert {update_docs.FEATURE_TO_DOC_FILE[f] for f in update_docs.affected_features([path])} == {
        "user_docs/data-spaces.md"
    }


def test_a_developer_doc_is_never_rewritten(monkeypatch):
    monkeypatch.setitem(update_docs.FEATURE_TO_DOC_FILE, "Embedding", "user_docs/developers/embedding.md")
    ask = MagicMock()
    monkeypatch.setattr(update_docs, "ask", ask)
    assert update_docs.update_markdown_file("Embedding", "title", "description") is False
    ask.assert_not_called()


PAGE = """# Audit

Intro.

## Notes

Write notes here. They are saved as you work, and they stay with the audit after it is finished. Anyone who can open
the audit can read them, and a report can list them for a whole programme.

```text
## not a heading
```

---

## Results

The result is shown at the end.
"""


@pytest.fixture
def page(tmp_path, monkeypatch):
    """A help page, `.answers` what Claude says to one ask about it, and `.update()` runs the updater on it."""
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "user_docs" / "audit.md"
    path.parent.mkdir()
    path.write_text(PAGE)
    said = []

    def ask(prompt, instructions, whole=False):
        assert whole, "a page is only ever changed from an answer that finished"
        answer = said.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(update_docs, "ask", ask)

    class Page:
        text = property(lambda self: path.read_text())

        def answers(self, answer):
            said.append(json.dumps({"edits": answer}) if isinstance(answer, list) else answer)
            return self

        def update(self):
            return update_docs.update_markdown_file("Audit & QA Review", "title", "description")

    return Page()


def test_only_the_edited_section_changes(page):
    new = "## Results\n\nThe result is shown at the end, with the pass rate."
    assert page.answers([{"heading": "## Results", "text": new}]).update()
    assert page.text == PAGE.replace("at the end.", "at the end, with the pass rate.")


def test_a_new_section_goes_after_the_one_named_and_before_the_rule(page):
    assert page.answers([{"after": "## Notes", "text": "### Sharing\n\nShare it."}]).update()
    assert page.text == PAGE.replace("```\n\n---", "```\n\n### Sharing\n\nShare it.\n\n---")


@pytest.mark.parametrize("end", ["```mermaid\nA-->B\n```", "- one item", "| a | b |", "!!! tip\n    Do **this**."])
def test_a_section_may_end_with_a_diagram_a_list_or_a_table(page, end):
    assert page.answers([{"after": "## Results", "text": f"## More\n\n{end}"}]).update()
    assert page.text == f"{PAGE}\n## More\n\n{end}\n"


def test_nothing_to_change(page):
    assert not page.answers([]).update()
    assert page.text == PAGE


@pytest.mark.parametrize(
    "answer",
    [
        update_docs.Unfinished("cut off"),
        "# Audit\n\nThe whole page, as Claude used to send it, cut off in the",
        '{"edits": [{"heading": "## Results", "text": "## Results\\n\\nThe res',
        '{"edits": "none"}',
        [{"heading": "## Results", "text": "## Results\n\nThe result is shown at the"}],
        [{"heading": "## Results", "text": "## Results\n\nRun this:\n\n```text\nx"}],
        [{"heading": "## Results", "text": "## Results"}],
        [{"heading": "## Results", "text": "The result is shown at the end."}],
        [{"heading": "## Notes", "text": "## Notes\n\nWrite notes here."}],
        [{"heading": "## Nowhere", "text": "## Nowhere\n\nText."}],
        [{"after": "## Notes", "text": "## Results\n\nA second one."}],
        [{"text": "## Results\n\nNowhere named."}],
    ],
    ids=[
        "cut off",
        "a whole page",
        "cut-off JSON",
        "not a list",
        "ends mid-sentence",
        "ends inside a code block",
        "a heading alone",
        "heading lost",
        "shrank",
        "unknown section",
        "heading twice",
        "no section named",
    ],
)
def test_an_edit_that_would_damage_the_page_is_refused_and_the_page_kept(page, answer):
    with pytest.raises((update_docs.Refused, update_docs.Unfinished)):
        page.answers(answer).update()
    assert page.text == PAGE


def test_a_refused_page_fails_the_job_and_the_other_pages_are_still_updated(page, monkeypatch, tmp_path, capsys):
    pr = {"number": 7, "title": "t", "body": "## Product Description\nNew."}
    for name, text in {
        "PR_DATA_FILE": json.dumps(pr),
        "CHANGED_FILES_FILE": "connect_labs/audit/x.py\nconnect_labs/tasks/x.py",
        "DIFF_FILE": "",
    }.items():
        (tmp_path / name).write_text(text)
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr(update_docs, "ConfluenceClient", MagicMock())
    monkeypatch.setattr(update_docs, "has_user_visible_changes", lambda *args: True)
    summarised = []
    monkeypatch.setattr(update_docs, "update_confluence_summary", lambda c, feature, d: summarised.append(feature))
    page.answers(update_docs.Unfinished("cut off")).answers([])
    (tmp_path / "user_docs" / "task-management.md").write_text(PAGE)
    with pytest.raises(SystemExit) as stopped:
        update_docs.main()
    assert stopped.value.code == 1 and summarised == ["Task Management"]
    assert "::error::Audit & QA Review" in capsys.readouterr().out


def test_no_help_page_ends_mid_sentence():
    pages = sorted((Path(__file__).parents[2] / "user_docs").glob("*.md"))
    assert pages and [p.name for p in pages if update_docs.unfinished(p.read_text())] == []
