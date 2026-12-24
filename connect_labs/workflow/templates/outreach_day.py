"""Outreach day: the example of a custom screen over a CommCare project.

A worker sees the outreach days they recorded and records a new one: the clinic, the day, and each person
met with their vaccines and a photo. One save is one CommCare form, which opens a case for the day and one
for each person. Nothing here is a copy of the project's data or of the form's rules: the days are read from
CommCare HQ, and the form itself says which answers it takes.

The render starts with the `labs-screen` block that names what it uses (`workspace_core/screen.py`), and
calls labs' routes for screens (`connect_web/README.md`). The opportunity's deliver app must hold the form.
"""

from pathlib import Path

DEFINITION = {
    "name": "Outreach day",
    "description": "Record a day of outreach and the people met, as one CommCare form, and see the days recorded.",
    "version": 1,
    "kind": "page",
    "page": {"slug": "outreach-day"},
    "templateType": "outreach_day",
    "statuses": [],
    "config": {
        "templateType": "outreach_day",
        "showFilters": False,
        "showSummaryCards": False,
        "renderWhileLoading": True,
        "noPipelineStream": True,
    },
    "pipeline_sources": [],
}

TEMPLATE = {
    "key": "outreach_day",
    "name": "Outreach day",
    "description": DEFINITION["description"],
    "icon": "fa-syringe",
    "color": "green",
    "kind": "page",
    "multi_opp": False,
    "supports_saved_runs": False,
    "definition": DEFINITION,
    "render_code": (Path(__file__).parent / "outreach_day_render.js").read_text(),
    "pipeline_schema": None,
}
