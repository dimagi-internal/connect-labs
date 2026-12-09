"""The scenario bar: one line above every model page that says the page is not showing the published model.

A link that changes any input, dial or chosen input (``describe.changes``, the Plan's limits left out: they choose
what to plan, not what a figure is) opens a scenario. Every page that runs the models then shows the person's numbers,
so the bar says so on every one of them, counts the changes by area, lists them, and links back to the published model
at the same programmes and places (owner, 2026-12-09). A saved scenario does not turn the bar on: it opens in its own
view, labelled with who made it and when (``scenario_header.html``), and carries ``NOTE`` there instead.

Pure apart from the scenario's own reading of the link: no database.
"""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlencode

from connect_labs.effectiveness import describe, explore
from connect_labs.effectiveness.scenario import Scenario

#: Said wherever a scenario's figures are shown: the bar, a saved scenario's header, a scenario group.
NOTE = (
    "A scenario is for exploring only. It is not the published model, and its figures should be validated before "
    "they are shared."
)

#: The link keys that say what runs and where, kept by "Back to published": they are not changes to a model.
KEEP = {"model_version"}

#: The pages that run the models, by the tab's name, and how ``describe`` reads each.
PAGES = {
    "models": describe.MARKET,
    "market": describe.MARKET,
    "workspace": describe.MARKET,
    "implementation": describe.IMPLEMENTATION,
}


def _kept(key: str) -> bool:
    return key in KEEP or describe.SECTION_OF.get(key) in (describe.PROGRAMMES, describe.PLACES)


def published_params(params: Mapping[str, str]) -> dict[str, str]:
    """The link at the published model: the same programmes, places and model version, nothing changed."""
    return {k: v for k, v in params.items() if _kept(k)}


def bar(params: Mapping[str, str], page: str) -> dict:
    """What the bar says for a page's link: ``{"on": False}`` at the published model (and on a page that does not run
    the models), ``{"on": False, "saved": True, "note"}`` for a saved scenario, else ``{"on": True, "changed",
    "areas": [{"title", "count"}], "items": [words], "published": query, "note"}``."""
    if page not in PAGES:
        return {"on": False}
    if params.get("scenario"):
        return {"on": False, "saved": True, "note": NOTE}
    try:
        desc = describe.describe(Scenario.from_params(params), page=PAGES[page])
    except explore.ExploreError:
        return {"on": False}
    changed = [i for a in desc["areas"] for i in a["changes"]]
    if not changed:
        return {"on": False}
    return {
        "on": True,
        "changed": len(changed),
        "areas": [{"title": a["title"], "count": a["changed"]} for a in desc["areas"] if a["changed"]],
        "items": [describe.change_text(i) for i in changed],
        "published": urlencode(published_params(params)),
        "note": NOTE,
    }
