"""Hand-edit chosen visits of a generated (synthetic) opportunity: named demo cases.

The generator makes a cohort; a demo needs a handful of children who each tell one
story, with the numbers on the form and the photo beside them agreeing (or, for the
story that is about a mismatch, disagreeing on purpose). Regenerating a whole
programme to get four such children is slow and moves every other visit, so this
edits only the visits named, in the opportunity's own ``user_visits.json``.

What a patch can change, per visit:

* ``fields``: form values, as dotted paths under ``form_json`` (``form.a.b``);
* ``photos``: synthetic stock photos (``synth-<corpus>-NNN``, served by
  :mod:`image_server`), each on a form question. The question gets the photo's file
  name and the visit's ``images`` gets the blob, which is the pairing every photo
  reader in labs (audit cards, case cards) follows to put a photo next to its question;
* ``entity_name``: the case's display name on this visit.

``entity_names`` renames a case on every one of its visits, so a child named for the
demo is not "Beneficiary 129" on the visits nobody patched.

Pure: no Drive, no Django. The MCP tool reads and writes the file around it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .generator.fixtures.fields import _set_nested


class VisitPatchError(ValueError):
    """A patch that cannot be applied as written; nothing is changed."""


def photo_filename(blob_id: str) -> str:
    return f"{blob_id}.jpg"


def apply_visit_patches(
    visits: list[dict[str, Any]],
    patches: list[dict[str, Any]],
    *,
    entity_names: dict[str, str] | None = None,
    is_photo: Callable[[str], bool],
) -> dict[str, Any]:
    """Apply ``patches`` to ``visits`` in place, all or nothing; return what changed.

    Every patch is checked before any visit is touched: an unknown visit id, a field
    path outside ``form_json``, or a photo that is not a synthetic stock blob refuses
    the whole call, so a typo never leaves the file half-edited.
    """
    by_id = {str(v.get("id")): v for v in visits}
    entity_names = {str(k): str(v) for k, v in (entity_names or {}).items()}

    missing = [str(p.get("visit_id")) for p in patches if str(p.get("visit_id")) not in by_id]
    if missing:
        raise VisitPatchError(f"no such visit(s) in this opportunity: {', '.join(missing[:10])}")
    for p in patches:
        for path in p.get("fields") or {}:
            if not str(path).startswith("form."):
                raise VisitPatchError(f"field path {path!r} must be a form path starting 'form.'")
        for ph in p.get("photos") or []:
            blob, question = str(ph.get("blob_id") or ""), str(ph.get("question") or "")
            if not is_photo(blob):
                raise VisitPatchError(f"{blob!r} is not a synthetic stock photo (synth-<corpus>-NNN)")
            if not question.startswith("form."):
                raise VisitPatchError(f"photo question {question!r} must be a form path starting 'form.'")
    known_entities = {str(v.get("entity_id")) for v in visits}
    unknown = [e for e in entity_names if e not in known_entities]
    if unknown:
        raise VisitPatchError(f"no such case(s) in this opportunity: {', '.join(unknown[:10])}")

    renamed = 0
    if entity_names:
        for v in visits:
            name = entity_names.get(str(v.get("entity_id")))
            if name is not None:
                v["entity_name"] = name
                renamed += 1

    fields_set = photos_set = 0
    for p in patches:
        v = by_id[str(p["visit_id"])]
        form_json = v.setdefault("form_json", {})
        for path, value in (p.get("fields") or {}).items():
            _set_into(form_json, path, value)
            fields_set += 1
        if p.get("entity_name"):
            v["entity_name"] = str(p["entity_name"])
        if p.get("photos") is not None:
            images = []
            for ph in p["photos"]:
                name = photo_filename(str(ph["blob_id"]))
                _set_into(form_json, str(ph["question"]), name)
                images.append({"blob_id": str(ph["blob_id"]), "name": name})
                photos_set += 1
            v["images"] = images
    return {
        "visits_patched": len(patches),
        "fields_set": fields_set,
        "photos_set": photos_set,
        "visits_renamed": renamed,
    }


def _set_into(form_json: dict, path: str, value: Any) -> None:
    """Set ``form.a.b`` inside a visit's ``form_json`` (whose top key is ``form``)."""
    _set_nested(form_json, path, value)
