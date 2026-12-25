"""Taking accents off: the same text as before, without paying for it per character or per option."""

import sys
import unicodedata

import pytest

from connect_labs.marketplace import accents, tool_choice

CELL = "It works offline, A donor réquired it, " + "we train every supervisor " * 20


def _one_character_at_a_time(text, form):
    """What the round page did before: the reference the fast version must match."""
    return "".join(c for c in unicodedata.normalize(form, text) if not unicodedata.combining(c))


@pytest.mark.parametrize("form", ["NFD", "NFKD"])
def test_every_character_folds_as_it_did(form):
    every = "".join(chr(c) for c in range(sys.maxunicode + 1) if not 0xD800 <= c <= 0xDFFF)
    # In pieces, so a difference names where it is; and each starts with a letter for a mark to follow.
    for start in range(0, len(every), 4096):
        piece = "e" + every[start : start + 4096]
        assert accents.strip_accents(piece, form) == _one_character_at_a_time(piece, form), hex(start)


def test_plain_ascii_is_never_decomposed(monkeypatch):
    """Most answers are plain English. Decomposing those too is what made a large round slow."""
    calls = []
    monkeypatch.setattr(accents.unicodedata, "normalize", lambda form, text: calls.append(text) or text)
    assert accents.strip_accents("We visit every household weekly") == "We visit every household weekly"
    assert calls == []
    accents.strip_accents("Nous visitons chaque ménage")
    assert calls == ["Nous visitons chaque ménage"]


def test_an_answer_is_folded_once_however_many_options_are_looked_for(monkeypatch):
    """The cost is the length of the answer, so folding it per option multiplied it by the options."""
    folded = []
    plain = tool_choice._plain
    monkeypatch.setattr(tool_choice, "_plain", lambda text: folded.append(text) or plain(text))

    class Followup:
        answers = {"why": CELL}

    options = [{"label": f"R{i}", "kind": "own", "answers": [f"Reason {i}"]} for i in range(12)]
    options.append({"label": "Donor", "kind": "outside", "answers": ["A donor required"]})
    row = tool_choice.row(
        {"question": "Q", "reasons": {"questions": ["why"], "options": options}},
        [({"name": "Alder"}, [Followup()])],
    )
    assert row["organisations"][0]["reasons"] == ["Donor"]
    assert folded.count(CELL.strip()) == 1
