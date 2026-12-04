"""The effectiveness pages' scripts live in static files, and the data-driven ones never parse model text as HTML."""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "static" / "effectiveness"
TEMPLATES = ROOT / "templates" / "effectiveness"

#: Template -> the scripts it loads, in order. ``ui.js`` (the DOM builder and number formats) comes first where used.
PAGES = {
    "models.html": ["ui.js", "choices.js", "models.js"],
    "market.html": [
        "ui.js",
        "scenario.js",
        "dials.js",
        "api.js",
        "scenarios.js",
        "delivery.js",
        "bycountry.js",
        "marketview.js",
        "choices.js",
        "provenance.js",
        "rail.js",
        "market.js",
        "agent.js",
    ],
    "workspace.html": [
        "ui.js",
        "scenario.js",
        "dials.js",
        "api.js",
        "scenarios.js",
        "delivery.js",
        "bycountry.js",
        "marketview.js",
        "choices.js",
        "provenance.js",
        "rail.js",
        "areamap.js",
        "workspace.js",
        "agent.js",
    ],
    "group.html": ["ui.js", "api.js", "bycountry.js", "columns.js", "group.js", "agent.js"],
    "implementation.html": [
        "ui.js",
        "scenario.js",
        "dials.js",
        "api.js",
        "scenarios.js",
        "choices.js",
        "rail.js",
        "bycountry.js",
        "implview.js",
        "implementation.js",
    ],
}


@pytest.mark.parametrize("page, scripts", PAGES.items())
def test_each_page_loads_its_scripts_from_static_files(page, scripts):
    html = (TEMPLATES / page).read_text(encoding="utf-8")
    loaded = re.findall(r"\{% static 'effectiveness/([a-z_]+\.js)' %\}", html)
    assert loaded == scripts
    assert all((STATIC / name).exists() for name in scripts)
    assert "{% load static %}" in html


class _InlineScripts(HTMLParser):
    """The text of every ``<script>`` that has no ``src`` (case-insensitive, whatever the markup around it)."""

    def __init__(self):
        super().__init__()
        self.found, self._open = [], False

    def handle_starttag(self, tag, attrs):
        if tag == "script" and "src" not in dict(attrs) and dict(attrs).get("type") is None:
            self._open = True
            self.found.append("")

    def handle_endtag(self, tag):
        if tag == "script":
            self._open = False

    def handle_data(self, data):
        if self._open:
            self.found[-1] += data


@pytest.mark.parametrize("page", PAGES)
def test_no_page_carries_inline_code(page):
    """Data goes in through ``json_script`` (typed JSON); the only inline script allowed besides is the map token."""
    parser = _InlineScripts()
    parser.feed((TEMPLATES / page).read_text(encoding="utf-8"))
    assert [b for b in parser.found if "MAPBOX_TOKEN" not in b] == []


@pytest.mark.parametrize(
    "name",
    [
        "ui.js",
        "models.js",
        "api.js",
        "scenario.js",
        "dials.js",
        "scenarios.js",
        "delivery.js",
        "bycountry.js",
        "marketview.js",
        "choices.js",
        "provenance.js",
        "rail.js",
        "areamap.js",
        "market.js",
        "workspace.js",
        "agent.js",
        "group.js",
    ],
)
def test_the_dom_builder_pages_never_parse_model_text_as_html(name):
    """Labels and sources come from the model specs; these scripts build nodes with textContent, so none is HTML."""
    assert "innerHTML" not in (STATIC / name).read_text(encoding="utf-8")


def test_the_two_scenario_pages_share_every_part_but_their_own_script():
    """Market size and the workspace are layouts of one scenario: what they load in common is the shared parts."""
    market, workspace = PAGES["market.html"], PAGES["workspace.html"]
    assert market[:-2] == workspace[: len(market) - 2] and market[-1] == workspace[-1] == "agent.js"
