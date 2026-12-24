"""Read a follow-up study's visits from its real Connect opportunities.

The survey and back-check Deliver apps submit their answers as top-level form fields. This module
turns Connect visit rows (as ``AnalysisPipeline.backend.fetch_raw_visits`` returns them: ``username``,
``visit_date``, ``form_json``, …) into the shape ``survey`` and ``recurring`` read:
``{household_id, enumerator, visited_at, answers}``, with answers under the instrument's own ids.

Survey form: ``form.household_id``, ``form.reached``, ``form.child_under5``, ``form.child_screened``,
``form.children_under5``, ``form.referred``, ``form.received_rutf``, ``form.recovered``, ``form.satisfaction``.
Back-check form: ``form.household_id``, ``form.bc_reached``, ``form.bc_child_under5``,
``form.bc_child_screened``, ``form.bc_received_rutf``, and on forms that ask them ``form.bc_interviewed``
(whether anybody from the survey came) and ``form.bc_children_under5``.

The household id is ``form.household_id``; a visit without one falls back to its work area's slug
when the row carries one. The visit's ``username`` is the enumerator.
"""

from __future__ import annotations

SURVEY_FIELDS = {
    "reached": "reached",
    "not_reached": "not_reached",
    "child_under5": "child_under5",
    "children_under5": "children_under5",
    "child_screened": "screened",
    "referred": "referred",
    "received_rutf": "received_rutf",
    "recovered": "recovered",
    "satisfaction": "satisfaction",
}

BACKCHECK_FIELDS = {
    "bc_reached": "reached",
    "bc_interviewed": "interviewed",
    "bc_children_under5": "children_under5",
    "bc_child_under5": "child_under5",
    "bc_child_screened": "screened",
    "bc_received_rutf": "received_rutf",
}

_ALIASES = {"don't_know": "dont_know", "dont know": "dont_know", "don't know": "dont_know", "dk": "dont_know"}


def _clean(value) -> str:
    text = str(value if value is not None else "").strip().lower()
    return _ALIASES.get(text, text)


def _form(visit: dict) -> dict:
    form_json = visit.get("form_json") or {}
    form = form_json.get("form") if isinstance(form_json, dict) else None
    return form if isinstance(form, dict) else {}


def _work_area_slug(visit: dict) -> str:
    for key in ("work_area_slug", "work_area"):
        value = visit.get(key)
        if isinstance(value, dict):
            value = value.get("slug")
        if value:
            return str(value).strip()
    return ""


def _location(visit: dict, meta: dict) -> tuple:
    """The visit's GPS point (lat, lon) from Connect's ``location`` or the form's meta, if any."""
    raw = visit.get("location") or meta.get("location") or ""
    if isinstance(raw, dict):
        raw = raw.get("#text") or ""
    parts = str(raw).split()
    try:
        return float(parts[0]), float(parts[1])
    except (IndexError, ValueError):
        return None, None


def normalise(visits: list[dict], fields: dict) -> list[dict]:
    """Connect visit rows as ``{household_id, enumerator, visited_at, answers}``; rows with no
    household id (neither the form field nor a work area) are left out."""
    out = []
    for visit in visits or []:
        form = _form(visit)
        hid = str(form.get("household_id") or "").strip() or _work_area_slug(visit)
        if not hid:
            continue
        answers = {}
        for source, target in fields.items():
            value = _clean(form.get(source))
            if value:
                answers[target] = value
        if "satisfaction" in answers:
            try:
                answers["satisfaction"] = str(int(float(answers["satisfaction"])))
            except ValueError:
                answers.pop("satisfaction")
        if "children_under5" in answers:
            count = answers.pop("children_under5").rstrip("+")
            if count.isdigit() and int(count) > 0:
                answers["children_under5"] = count.lstrip("0") if int(count) < 4 else "4+"
        meta = form.get("meta") if isinstance(form.get("meta"), dict) else {}
        out.append(
            {
                "household_id": hid.upper(),
                "enumerator": str(visit.get("username") or ""),
                # When the form was finished. Connect's visit_date is the form's timeStart, not its end
                # (commcare-connect form_receiver/processor.py), so it is only the fallback: with it,
                # interview length (visited_at - started_at) is always zero.
                "visited_at": str(meta.get("timeEnd") or visit.get("visit_date") or ""),
                "started_at": str(meta.get("timeStart") or "") or None,
                "lat": _location(visit, meta)[0],
                "lon": _location(visit, meta)[1],
                "answers": answers,
            }
        )
    return out


def survey_visits(visits: list[dict]) -> list[dict]:
    return normalise(visits, SURVEY_FIELDS)


def backcheck_visits(visits: list[dict]) -> list[dict]:
    return normalise(visits, BACKCHECK_FIELDS)
