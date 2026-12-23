"""Every webpack bundle a page loads is one webpack builds."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_every_bundle_a_template_loads_is_a_webpack_entry():
    config = (ROOT / "webpack/base.config.js").read_text()
    entries = set(re.findall(r"^    '?([\w-]+)'?: path\.resolve\(", config, re.M))
    loaded = {
        name: str(page.relative_to(ROOT))
        for page in (ROOT / "connect_labs").rglob("*.html")
        for name in re.findall(r"bundles/js/([\w-]+)-bundle\.js", page.read_text())
    }

    assert loaded, "no template loads a bundle: the pattern above is out of date"
    assert {name: page for name, page in loaded.items() if name not in entries} == {}
