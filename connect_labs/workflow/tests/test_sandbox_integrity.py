"""Every library a render runs with is pinned to an exact version AND to its bytes (SRI).

The frame (sandbox_frame.html) and the unsandboxed run page (_runner_scripts.html, run.html,
page.html) load Babel, Chart.js, Leaflet and Mapbox GL from public CDNs. Without
``integrity`` a compromised or mistaken CDN response would run as the frame's code (or, on
the run page, as labs). These tests keep every such tag carrying the hash
``sandbox.INTEGRITY`` holds for its exact URL; ``tools/sri_hashes.py`` recomputes them.
"""

import re
from pathlib import Path

import pytest

from connect_labs.workflow import sandbox

ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = ROOT / "connect_labs" / "templates" / "workflow"

# A script or stylesheet tag loading from another origin.
_TAG_RE = re.compile(r"<(?:script|link)\b[^>]*?(?:src|href)=\"(https://[^\"]+)\"[^>]*>", re.S)


def _external_tags(html: str) -> list[tuple[str, str]]:
    return [(m.group(1), m.group(0)) for m in _TAG_RE.finditer(html)]


def _attr(tag: str, name: str) -> str | None:
    m = re.search(rf"\b{name}=\"([^\"]*)\"", tag)
    return m.group(1) if m else None


def _check(tags):
    for url, tag in tags:
        if url.startswith(sandbox.GOOGLE_FONTS_CSS):
            continue  # generated per browser: no fixed bytes to pin (sandbox.INTEGRITY)
        assert url in sandbox.INTEGRITY, f"{url} loads with no pinned integrity hash"
        assert _attr(tag, "integrity") == sandbox.INTEGRITY[url], url
        assert _attr(tag, "crossorigin") == "anonymous", url


def test_every_pinned_url_is_an_exact_version():
    for url in sandbox.INTEGRITY:
        assert re.search(r"@\d+\.\d+\.\d+/|/v\d+\.\d+\.\d+/", url), url
    for value in sandbox.INTEGRITY.values():
        assert re.fullmatch(r"sha384-[A-Za-z0-9+/]{64}", value), value


def test_the_frame_document_loads_every_library_with_its_hash():
    html = sandbox.shell_html("https://labs.example.org")
    tags = _external_tags(html)
    assert {u for u, _ in tags} >= {
        sandbox.BABEL_URL,
        sandbox.CHART_JS_URL,
        sandbox.CHART_ADAPTER_URL,
        sandbox.LEAFLET_JS_URL,
        sandbox.LEAFLET_CSS_URL,
        sandbox.MAPBOX_GL_JS_URL,
        sandbox.MAPBOX_GL_CSS_URL,
    }
    _check(tags)


@pytest.mark.parametrize("name", ["_runner_scripts.html", "run.html", "page.html"])
def test_the_run_page_loads_every_cdn_file_with_its_hash(name):
    tags = _external_tags((TEMPLATES / name).read_text())
    assert tags, f"{name} loads nothing from a CDN any more: drop it from this test"
    _check(tags)


def test_the_run_pages_babel_loader_carries_the_same_hash():
    source = (ROOT / "components" / "workflow" / "renderCode.tsx").read_text()
    url = re.search(r"BABEL_URL =\s*'([^']+)'", source).group(1)
    integrity = re.search(r"BABEL_INTEGRITY =\s*'([^']+)'", source).group(1)
    assert url == sandbox.BABEL_URL
    assert integrity == sandbox.INTEGRITY[sandbox.BABEL_URL]
    assert "script.integrity = BABEL_INTEGRITY" in source and "script.crossOrigin = 'anonymous'" in source
