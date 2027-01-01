"""What labs teaches every agent about its data names no one program.

The same text goes to an agent on any program's data. An example taken from one program reads as
a fact about the program at hand: an agent queries a table or an indicator that is not there.
What a program calls things comes from its own registry (``semantic`` in ``data_describe``).
"""

import json
import re
from pathlib import Path

import pytest

from connect_labs.labsdata import guidance
from connect_labs.labsdata.semantic_relations import INDICATOR_COLUMNS
from connect_labs.mcp.tool_registry import list_tools
from connect_labs.semantic.runtime import load_registry

ROOT = Path(__file__).resolve().parents[3]
#: The registries labs ships on disk. Their own words are the ones that leak.
SHIPPED = ("kmc", "visit_quality")
PROGRAMS = {"kmc", "kangaroo", "mbw", "chc", "baby", "babies", "mother", "mothers", "household", "households"}


def _program_words() -> set[str]:
    words = set(PROGRAMS)
    for name in SHIPPED:
        _props, indicators = load_registry(name)
        words |= {w.lower() for w in re.findall(r"\b[A-Z]{1,2}\d{2}\b", json.dumps(indicators, default=str))}
    return words


def _texts() -> dict[str, str]:
    texts = {n: v for n, v in vars(guidance).items() if n.isupper() and isinstance(v, str)}
    texts["sem_indicators columns"] = json.dumps(INDICATOR_COLUMNS)
    texts["docs/labs-data.md"] = (ROOT / "docs" / "labs-data.md").read_text()
    for tool in list_tools():
        if tool["name"].startswith("data_") or tool["name"] == "semantic_registry_explain":
            texts[tool["name"]] = json.dumps(tool, default=str)
    return texts


def _named(text: str, words: set[str]) -> set[str]:
    # An underscore counts as a break, so sem_baby and t_households are caught.
    return set(re.split(r"[^a-z0-9]+", text.lower())) & words


def test_the_check_sees_a_program_when_one_is_named():
    words = _program_words()
    assert _named("SELECT x FROM sem_baby WHERE indicator = 'C09'", words) == {"baby", "c09"}


def test_every_text_is_looked_at():
    assert {"ANSWERING_RULES", "AGENT_RULES", "SQL_NOTES", "data_query", "data_describe"} <= set(_texts())


@pytest.mark.parametrize("name", sorted(_texts()))
def test_nothing_taught_to_every_agent_names_one_program(name):
    assert _named(_texts()[name], _program_words()) == set()
