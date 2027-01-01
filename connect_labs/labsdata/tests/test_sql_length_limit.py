"""One SQL length limit for every door: the server's ``limits.MAX_SQL_CHARS`` and the
page actions' ``MAX_SQL`` (``page_proposeSave``, ``page_showQuery``). When they differed,
the page refused a query the server would keep, and the agent saved a cut-down one.

THIS REPOSITORY IS PUBLIC. Every name and value here is invented.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from connect_labs.labsdata import limits

STATIC = Path(__file__).resolve().parents[2] / "static" / "labsdata"


@pytest.mark.parametrize("name", ["data_actions.js", "run_page_actions.js"])
def test_the_page_allows_exactly_what_the_server_keeps(name):
    found = re.findall(r"const MAX_SQL = (\d+);", (STATIC / name).read_text())
    assert found == [str(limits.MAX_SQL_CHARS)]


def test_the_limit_holds_a_multi_opportunity_comparison():
    assert limits.MAX_SQL_CHARS >= 100_000
