"""``.canopy/product-areas.yaml`` cannot rot: every area points at code, routes and tools that exist.

canopy reads the file to know labs' product areas, and ``ops/area_usage.py`` maps every request
and tool call with it. A glob that matches nothing, a route labs no longer serves, or a tool
pattern that matches no tool would each make an area silently read as unused.
"""

import glob
import re
from pathlib import Path

import pytest
import yaml
from django.conf import settings
from django.urls import URLResolver, get_resolver

import connect_labs.mcp.tools  # noqa: F401 -- registers every tool
from connect_labs.mcp.tool_registry import _REGISTRY
from connect_labs.ops import area_usage

ROOT = Path(settings.BASE_DIR)
MANIFEST = yaml.safe_load((ROOT / ".canopy" / "product-areas.yaml").read_text())
AREAS = MANIFEST["areas"]
KEY = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")


def _ids(field):
    return [(a["key"], item) for a in AREAS for item in a.get(field) or ()]


def _served_literals() -> list[str]:
    """The literal start of every URL labs routes, e.g. ``/labs/targeting/`` for a regex route."""
    out = []

    def walk(patterns, prefix):
        for p in patterns:
            text = str(p.pattern).lstrip("^")
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + text)
            else:
                full = prefix + text
                out.append("/" + re.split(r"[<(\[.*?$\\]", full, maxsplit=1)[0])

    walk(get_resolver().url_patterns, "")
    return out


def test_the_manifest_names_the_product_and_its_areas():
    assert MANIFEST["product"] == "connect-labs"
    assert MANIFEST["name"]
    keys = [a["key"] for a in AREAS]
    assert len(keys) == len(set(keys)), "an area key is used twice"
    for area in AREAS:
        assert KEY.match(area["key"]), f"{area['key']!r} is not kebab-case"
        assert area["name"] and area["description"], area["key"]
        assert area.get("code"), f"{area['key']}: an area nobody can point at in code is not an area"
        assert area.get("routes") or area.get("mcp_tools"), f"{area['key']}: nothing maps usage to it"


@pytest.mark.parametrize(("area", "pattern"), _ids("code"))
def test_every_code_glob_matches_a_file(area, pattern):
    matches = [m for m in glob.glob(str(ROOT / pattern), recursive=True) if Path(m).is_file()]
    assert matches, f"{area}: code glob {pattern!r} matches no file"


@pytest.mark.parametrize(("area", "doc"), _ids("docs"))
def test_every_doc_exists(area, doc):
    assert (ROOT / doc).is_file(), f"{area}: doc {doc!r} does not exist"


@pytest.mark.parametrize(("area", "prefix"), _ids("routes"))
def test_every_route_prefix_is_served(area, prefix):
    assert prefix.startswith("/") and prefix.endswith("/"), f"{area}: {prefix!r} must start and end with /"
    assert any(
        literal.startswith(prefix) for literal in _served_literals()
    ), f"{area}: labs serves nothing under {prefix}"


def test_no_route_prefix_is_claimed_twice():
    prefixes = [prefix for _, prefix in _ids("routes")]
    assert len(prefixes) == len(set(prefixes))


@pytest.mark.parametrize(("area", "pattern"), _ids("mcp_tools"))
def test_every_tool_pattern_matches_a_registered_tool(area, pattern):
    import fnmatch

    assert any(fnmatch.fnmatchcase(name, pattern) for name in _REGISTRY), f"{area}: {pattern!r} matches no MCP tool"


def test_no_tool_belongs_to_two_areas():
    import fnmatch

    for name in _REGISTRY:
        owners = [a["key"] for a in AREAS if any(fnmatch.fnmatchcase(name, p) for p in a.get("mcp_tools") or ())]
        assert len(owners) <= 1, f"{name} is claimed by {owners}"


def test_the_endpoint_reads_this_file():
    """One source of truth: what area_usage maps with is the manifest, area for area."""
    manifest = area_usage.load_manifest()
    assert manifest.product == MANIFEST["product"]
    assert [a.key for a in manifest.areas] == [a["key"] for a in AREAS]
    assert manifest.area_for_path("/labs/workflow/12/run/") == "workflows"
    assert manifest.area_for_tool("supply_chain_item_list") == "supply-chain"
