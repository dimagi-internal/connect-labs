"""Screen bindings (design doc §4b): how a stored surface's fields and actions are tied to form
questions. A surface's definition (models.WorkspaceSurfaceVersion.definition, source in
``surface_src/<surface>/definition.json``) carries one binding per screen:

* ``case_type``: the case the screen is about, which must equal each bound form's session datum;
* ``forms``: short names for the forms it saves (by xmlns);
* ``sections``: the questions each part of the screen shows, per form, and which of them take
  their defaults from the case (``defaults_from_case``);
* ``actions``: what a button sets, for example "Book the evaluation" sets
  ``next_action=book_evaluation`` and ``next_owner=audiologist``.

`check` returns every problem found; an empty list means the binding holds:

* every field is a question in its form's contract;
* every value an action sets is one of that field's options (for a select);
* every question the form can require is bound on screen, or has a default;
* ``defaults_from_case`` fields are case properties the form itself updates;
* each form opens on the screen's case type.

In the HQ fork it runs in CI against the repo's copy of the forms (tests/test_bindings.py), and
again when a version is published, against the app's live released forms
(surfaces.check_bindings_live). A version whose bindings fail can't be published.

THE CANONICAL COPY (connect-labs ``connect_labs/workspace_core/``, VENDORING.md). First written in
the HQ fork; here the only change is that `load` takes the definition's path, because where a
host keeps its surfaces' sources is the host's business (HQ: ``surface_src/<surface>/``).
Standard library only.
"""

from __future__ import annotations

import json
from pathlib import Path


def load(definition: Path | str, screen: str) -> dict:
    """One screen's binding from a surface's ``definition.json``."""
    return json.loads(Path(definition).read_text())["bindings"][screen]


def check(binding: dict, forms: dict[str, tuple[dict, str | None]]) -> list[str]:
    """`forms`: ``{xmlns: (contract description, case type from the suite)}``."""
    problems = []
    aliases = binding.get("forms") or {}
    bound: dict[str, set[str]] = {}
    defaulted: dict[str, set[str]] = {}

    def form_of(alias, where):
        xmlns = aliases.get(alias)
        if xmlns is None:
            problems.append(f"{where}: no form named '{alias}' in forms:")
            return None, None
        if xmlns not in forms:
            problems.append(f"{where}: form '{alias}' ({xmlns}) isn't in the app's build")
            return None, None
        return xmlns, forms[xmlns][0]

    for alias, xmlns in aliases.items():
        if xmlns in forms and forms[xmlns][1] != binding.get("case_type"):
            problems.append(f"form '{alias}' opens on {forms[xmlns][1]!r}, the screen on {binding.get('case_type')!r}")

    for section in binding.get("sections") or []:
        where = f"section '{section.get('id')}'"
        xmlns, desc = form_of(section.get("form"), where)
        if desc is None:
            continue
        questions = {q["id"]: q for q in desc["questions"]}
        updates = {
            p
            for op in desc.get("case_operations", [])
            if op.get("path") == "/data/case"
            for p in op.get("updates", [])
        }
        for f in section.get("fields") or []:
            if f not in questions:
                problems.append(f"{where}: '{f}' isn't a question in the form")
                continue
            bound.setdefault(xmlns, set()).add(f)
            if section.get("defaults_from_case"):
                if f not in updates:
                    problems.append(
                        f"{where}: '{f}' defaults from the case, but the form doesn't update that property"
                    )
                else:
                    defaulted.setdefault(xmlns, set()).add(f)

    for action in binding.get("actions") or []:
        where = f"action '{action.get('label')}'"
        xmlns, desc = form_of(action.get("form"), where)
        if desc is None:
            continue
        questions = {q["id"]: q for q in desc["questions"]}
        for field, value in (action.get("sets") or {}).items():
            q = questions.get(field)
            if q is None:
                problems.append(f"{where}: sets '{field}', which isn't a question in the form")
            elif q.get("options") is not None and value not in [o["value"] for o in q["options"]]:
                problems.append(f"{where}: sets {field}={value!r}, which isn't one of its options")

    for alias, xmlns in aliases.items():
        if xmlns not in forms:
            continue
        on_screen = bound.get(xmlns, set()) | defaulted.get(xmlns, set())
        for q in forms[xmlns][0]["questions"]:
            if q.get("required") not in (False, None) and q["id"] not in on_screen:
                problems.append(f"form '{alias}': '{q['id']}' can be required but isn't on the screen")
    return problems
