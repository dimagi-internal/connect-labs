"""Labs has ONE area picker (static/labs/area_picker.js), used by every page that names areas.

Owner, 2026-12-20: "the geographic selection UI must be one shared component used
everywhere labs picks areas", so every improvement lands everywhere. This pins it:

* no page or script but the picker registers the admin-boundaries layer for picking
  itself, except the plan editor, which hosts the same layer with study arms and the
  surrounding-ward finder the picker does not have (allowlisted below, with why);
* the pages that pick areas load the picker;
* the server builds its endpoints in one place (`labs.area_picker.boundary_urls`).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # connect_labs/
REGISTER = re.compile(r"MicroplansAdminBoundaries\.register\(")

#: Hosts of the boundary layer that are not the picker, and why each may be.
ALLOWED_HOSTS = {
    "static/labs/area_picker.js": "the picker itself",
    # The plan editor's boundaries carry study arms, populations and the surrounding-ward
    # finder, which the picker has no form of. It shares the layer, not a copy of it.
    "static/microplans/review.js": "plan editor: arms + surrounding-ward finder",
}

#: Pages that pick areas, each through the picker.
PICKING_PAGES = [
    "templates/solicitations/geography_link.html",
    "templates/solicitations/org_areas.html",
    "templates/solicitations/solicitation_form.html",
    "templates/solicitations/respond.html",
    "templates/solicitations/round_response.html",
    "templates/microplans/add_from_map.html",
]

#: Pages that SHOW areas read-only, each on the picker (no map of their own).
SHOWING_PAGES = [
    "templates/solicitations/targeting_map.html",
    # A saved map view: its layers drawn on the picker's read-only map (AreaPicker layers).
    "templates/map_views/map_view.html",
    # Every organisation's answer to a call, shaded by who could work there or by need.
    "templates/solicitations/area_answers.html",
]


def _sources():
    for path in list(ROOT.glob("static/**/*.js")) + list(ROOT.glob("templates/**/*.html")):
        if ".test." in path.name or "node_modules" in path.parts:
            continue
        yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8", errors="ignore")


def test_only_the_picker_hosts_the_boundary_layer_for_picking():
    hosts = {rel for rel, text in _sources() if REGISTER.search(text) and "admin_boundaries_layer" not in rel}
    assert hosts <= set(ALLOWED_HOSTS), (
        f"{sorted(hosts - set(ALLOWED_HOSTS))} pick areas with their own copy of the boundary layer: "
        "use AreaPicker (static/labs/area_picker.js; with `map`/`panel` it draws on a page's own map)"
    )


def test_every_picking_page_loads_the_picker():
    for rel in PICKING_PAGES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "area_picker" in text, f"{rel} picks areas without labs/area_picker.js"


def test_the_boundary_endpoints_are_named_once():
    offenders = []
    for path in ROOT.glob("**/*.py"):
        if "tests" in path.parts or path.name == "area_picker.py" or "migrations" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if 'reverse("microplans:boundary_places")' in text or 'reverse("microplans:boundary_match")' in text:
            offenders.append(path.relative_to(ROOT).as_posix())
    assert not offenders, f"{offenders} build the picker's endpoints themselves: use labs.area_picker.boundary_urls()"


def test_every_showing_page_draws_on_the_picker_and_makes_no_map_of_its_own():
    own_map = re.compile(r"new\s+mapboxgl\.Map\(")
    for rel in SHOWING_PAGES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "labs/_area_picker.html" in text and "_area_picker_scripts.html" in text, rel
        assert not own_map.search(text), f"{rel} makes a map of its own: draw layers on AreaPicker"
    # The map view's own script only toggles the picker's layers.
    script = (ROOT / "static/labs/map_view.js").read_text(encoding="utf-8")
    assert not own_map.search(script) and "setLayerVisible" in script
