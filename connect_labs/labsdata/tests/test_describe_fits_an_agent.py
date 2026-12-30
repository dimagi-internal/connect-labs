"""data_describe within what an agent can receive (``fields.fit_for_agent``, the tool's ``_fit_for_agent``)."""

import json

from connect_labs.labsdata import fields
from connect_labs.mcp.tools.labsdata import _fit_for_agent

ROOM = fields.AGENT_FIELDS_CHARS


def _field(n, **extra):
    path = f"form.section_{n % 30}.question_{n}"
    return {"path": path, "sql": f"form_json #>> '{{{path}}}'", "type": "text", "filled_pct": n / 10, **extra}


#: A programme's forms: about 1,000 fields, each with the values people gave.
MANY = [_field(n, values=[{"value": f"answer {v}", "count": 9} for v in range(10)]) for n in range(1_000)]


def _chars(value):
    return len(json.dumps(value))


def test_a_long_index_becomes_the_paths_most_often_filled_and_says_how_to_find_the_rest():
    kept, note = fields.fit_for_agent(MANY, searched=False)
    assert _chars(MANY) > 400_000 and _chars(kept) <= ROOM
    assert set(kept[0]) == {"path", "filled_pct"} and kept[0]["filled_pct"] == 99.9
    assert f"{len(kept)} of 1000" in note and "field_search" in note


def test_a_search_keeps_whole_entries_and_counts_what_it_left_out():
    kept, note = fields.fit_for_agent(MANY, searched=True)
    assert kept == sorted(MANY, key=lambda f: -f["filled_pct"])[: len(kept)] and _chars(kept) <= ROOM
    assert f"{len(kept)} of the 1000" in note


def test_a_short_index_is_untouched():
    assert fields.fit_for_agent(MANY[:5], searched=False) == (MANY[:5], None)


def test_with_no_fill_rates_the_note_claims_none():
    """Structure only, on production data the agent is not cleared for."""
    bare = [{k: f[k] for k in ("path", "sql", "type")} for f in MANY]
    kept, note = fields.fit_for_agent(bare, searched=False)
    assert set(kept[0]) == {"path"} and "filled" not in note.split("For a field")[0]


def test_one_search_finds_any_of_several_words():
    described = {"fields": [_field(1, path="form.weight"), _field(2, path="form.dob"), _field(3, path="form.village")]}
    found = fields.search_fields(described, "weight, DOB,")["fields"]
    assert [f["path"] for f in found] == ["form.weight", "form.dob"]
    assert fields.search_fields(described, " , ") == described


def test_the_programmes_indicators_come_before_its_form_fields():
    indicators = [
        {"indicator": "lost", "plain": "Not seen again.", "definition": "The number of babies where (not seen)."},
        {"indicator": "odd", "definition": "Only worked out."},
    ]
    out = _fit_for_agent(
        {"semantic": {"relations": {"sem_x": {}}, "indicators": indicators}, "fields": MANY}, searched=False
    )
    assert out["semantic"]["indicators"] == [{"indicator": "lost", "plain": "Not seen again."}, indicators[1]]
    assert _chars(out["fields"]) <= 2_000 and "field_search" in out["fields_note"]
    # A search is for form fields, so it gets the room.
    searched = _fit_for_agent({"semantic": {"relations": {"sem_x": {}}}, "fields": MANY}, searched=True)
    assert _chars(searched["fields"]) > 2_000
