"""A form's own words -- question text, option labels, group titles -- for one visit's record.

The Data page draws a visit from its ``form_json``, whose keys are question ids. The words a
worker read are in the opportunity's Deliver app, which ``mcp/tools/apps.py::app_structure``
already reads for real and synthetic opportunities; this reduces that app to
``{json path: label}`` for the form a visit was submitted from.

A label is never a reason to fail: an app that cannot be read gives ``available: False`` and
the page keeps the names it had.
"""

from __future__ import annotations

import logging
import re

from django.core.cache import cache

from connect_labs.labs.synthetic.form_logic import _flat
from connect_labs.labs.synthetic.generator.fixtures.schema_loader import _xpath_to_json_path

logger = logging.getLogger(__name__)

#: The longest label shown; the rest is on hover (``full``).
MAX_LABEL = 120
#: How long an app's labels are kept, and how long an app that could not be read is left alone.
TTL_SECONDS = 60 * 60
RETRY_SECONDS = 60
#: The page waits on this, not a pipeline author: less than app_structure's own two minutes.
TIMEOUT_SECONDS = 45.0

_GROUPS = {"Group", "FieldList", "Repeat"}
#: On the form but answered by nobody: values the app works out, and text it only shows.
_UNASKED = {"DataBindOnly", "Trigger"}
#: What HQ puts where a label is missing: the question's path, or its itext id.
_NOT_A_LABEL = re.compile(r"^(#form/|/data/|jr:itext)")


def _label(node: dict) -> tuple[str, str]:
    """``(short, full)`` text of a question's, option's or group's label; blank when it has none."""
    from connect_labs.mcp.tools.apps import label_words

    raw = node.get("label")
    if isinstance(raw, str) and (_NOT_A_LABEL.match(raw.strip()) or raw == node.get("label_ref")):
        return "", ""
    if isinstance(raw, dict):
        raw = next((v for v in raw.values() if isinstance(v, str) and v.strip()), "")
    text = str(raw or "")
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)  # a markdown picture says nothing here
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"_{3,}", "…", text)  # HQ's own rendering of an <output/>
    full = label_words(text)
    if not re.search(r"\w", full):
        return "", ""
    if len(full) <= MAX_LABEL:
        return full, full
    return full[:MAX_LABEL].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…", full


def form_labels(form: dict) -> dict[str, dict]:
    """``{json path: {label, full?, group?, unasked?, multiple?, options?}}``, in form order."""
    out: dict[str, dict] = {}
    for q in _flat(form.get("questions") or []):
        value, qtype = str(q.get("value") or ""), q.get("type")
        path = _xpath_to_json_path(value)
        if not value.startswith("/data/") or path in out:
            continue
        label, full = _label(q)
        entry: dict = {"label": label}
        if full != label:
            entry["full"] = full
        if qtype in _GROUPS or q.get("is_group"):
            entry["group"] = True
        elif qtype in _UNASKED or q.get("tag") == "hidden":
            entry["unasked"] = True
        if qtype == "MSelect":
            entry["multiple"] = True
        options = {
            str(o["value"]): _label(o)[0] for o in q.get("options") or [] if isinstance(o, dict) and o.get("value")
        }
        options = {k: v for k, v in options.items() if v}
        if options:
            entry["options"] = options
        out[path] = entry
    return out


def app_labels(apps: dict) -> dict[str, dict]:
    """The Deliver app's labels by form ``xmlns``."""
    app = (apps or {}).get("deliver_app")
    out: dict[str, dict] = {}
    for module in (app.get("modules") or []) if isinstance(app, dict) else []:
        for form in (module.get("forms") or []) if isinstance(module, dict) else []:
            if isinstance(form, dict):
                out.setdefault(str(form.get("xmlns") or f"#{len(out)}"), form_labels(form))
    return out


def for_visit(by_form: dict[str, dict], xmlns: str) -> dict[str, dict]:
    """The labels of the form a visit names; for a form the app does not have (a synthetic
    visit may name none), what every form of the app that has the path says about it."""
    if xmlns in by_form:
        return by_form[xmlns]
    merged: dict[str, dict] = {}
    differ = set()
    for labels in by_form.values():
        for path, entry in labels.items():
            if merged.setdefault(path, entry) != entry:
                differ.add(path)
    return {path: entry for path, entry in merged.items() if path not in differ}


def read(user, opportunity_id: int, xmlns: str) -> dict:
    """``{available, questions}`` for one form of an opportunity ``user`` is already known to
    hold. Kept per person: Connect decides who may read an app, and decides it for each."""
    from connect_labs.mcp.tools.apps import app_structure

    key = f"labsdata:question_labels:1:{user.pk}:{opportunity_id}"
    by_form = cache.get(key)
    if by_form is None:
        try:
            by_form = app_labels(app_structure(user, opportunity_id, "deliver", timeout=TIMEOUT_SECONDS))
        except Exception as e:  # noqa: BLE001 -- the visit reads without them
            logger.info("opportunity %s: no question labels (%s)", opportunity_id, type(e).__name__)
            by_form = {}
        cache.set(key, by_form, TTL_SECONDS if by_form else RETRY_SECONDS)
    return {"available": bool(by_form), "questions": for_visit(by_form, xmlns)}
