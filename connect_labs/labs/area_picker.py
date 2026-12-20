"""Labs' one area picker, server side: the endpoints and words every page hands it.

The picker itself is `static/labs/area_picker.js` (window.AreaPicker), drawn by
`templates/labs/_area_picker.html`. Every labs page that names admin areas uses it:
an organisation's service areas, a call's area limits, the no-login geography and
targeting links, a response's areas, the round pages, the directory, the
cost-effectiveness pages, and microplans' "add wards from map". So an improvement to
the picker lands everywhere; a page that needs a picker builds its config here, not
its own.
"""

from __future__ import annotations

from django.urls import reverse

#: The boundary endpoints the picker reads, by the name it knows each by.
URL_NAMES = {
    "viewport": "microplans:boundary_viewport",
    "levels": "microplans:boundary_levels",
    "areas": "microplans:boundary_areas",
    "geometry": "microplans:boundary_geometry",
    "places": "microplans:boundary_places",
    "tree": "microplans:boundary_tree",
    "match": "microplans:boundary_match",
}


def boundary_urls() -> dict:
    """The signed-in boundary endpoints (a geography link passes token-scoped ones instead)."""
    return {name: reverse(route) for name, route in URL_NAMES.items()}


def area_picker_config(*, level: int = 0, min_level: int = 0, countries=None) -> dict:
    """What a page outside `solicitations.views._area_picker` hands the picker: urls, levels, words."""
    from connect_labs.microplans.core import iso
    from connect_labs.solicitations import service_areas

    return {
        "urls": boundary_urls(),
        "level": level,
        "min_level": min_level,
        "countries": countries if countries is not None else iso.all_countries(),
        "level_labels": service_areas.level_labels(),
    }
