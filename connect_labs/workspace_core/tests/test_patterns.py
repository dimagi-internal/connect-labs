"""Regular expressions against Java's own (`oracle/gen_patterns.py` writes what Java gave)."""

import json
from pathlib import Path

import pytest

from .. import xpath_lib as lib

JAVA = json.loads((Path(__file__).parent / "fixtures/patterns_java.json").read_text())
#: What only Java can run. These are refused with a reason; all else must match in the same places.
ONLY_JAVA = {r"\X", r"\b{g}", "(?<=ba+)c", "(?<=(?:a+))b"}


def _java_places(text, m):
    """Java counts in UTF-16."""
    return "-".join(str(len(text[:i].encode("utf-16-le")) // 2) for i in m.span())


@pytest.mark.parametrize("pattern,expected", JAVA["patterns"].items())
def test_a_pattern_matches_where_java_matches_it(pattern, expected):
    if pattern in ONLY_JAVA:
        with pytest.raises(lib.UnsupportedPattern):
            lib.java_regex(pattern)
    elif expected == "E":
        with pytest.raises(lib.FunctionError):
            lib.java_regex(pattern)
    else:
        ours = [
            " ".join(_java_places(t, m) for m in lib.java_regex(pattern).finditer(t)) or "none" for t in JAVA["texts"]
        ]
        assert ours == expected
