"""Live and draft model versions: which one a request reads, what a draft changes, and what that does to the numbers.

*Live* is the specs vendored into ``data/`` (what Labs serves). A *draft* is the same files vendored from another
connect-cea-models ref (``effectiveness_vendor --draft <name> --from <checkout> --ref <ref>``) into
``data/drafts/<name>/``. A draft is for review: it is shown only when asked for by name (``?model_version=<name>`` on
a page, ``model_version`` on a cea_ tool), and is promoted by vendoring its ref as live, in a PR, never by a button.

* ``ModelVersionMixin`` puts a view inside ``engine.using`` the version its request names, refuses an unknown one in
  words, and leaves ``request.cea_model_version`` for the page to label which version it shows.
* ``spec_changes`` says, input by input, what a draft changes in each model (its defaults, inputs added or gone, rows
  whose formula moved), before anyone looks at a number.
* ``compare_scenarios`` re-runs saved scenarios under live and under a draft through the sizing the pages use, and
  says which headline numbers move and by how much: what a reviewer reads before promoting.
"""

from __future__ import annotations

from django.http import HttpResponseBadRequest, JsonResponse
from django.urls import reverse

from connect_labs.effectiveness import compare, engine, explore

#: A headline change smaller than this (relative) is not a move: the same threshold the group compare uses.
DRIFT = compare.DRIFT


class ModelVersionMixin:
    """Run the view at the model version ``?model_version=`` names (blank: live). Put it after the sign-in gate."""

    def dispatch(self, request, *args, **kwargs):
        name = request.GET.get("model_version") or ""
        try:
            with engine.using(name):
                request.cea_model_version = engine.describe()
                request.cea_model_versions = engine.versions()
                return super().dispatch(request, *args, **kwargs)
        except engine.UnknownVersion as exc:
            if "/api/" in request.path or request.GET.get("format") == "json":
                return JsonResponse({"error": exc.message}, status=400)
            return HttpResponseBadRequest(exc.message)


def listing() -> list[dict]:
    """Every version, live first, each described (name, commit, ref, label) with its path on the versions page."""
    return [
        {**engine.describe(v), "path": reverse("cea:versions") + ("" if v == engine.LIVE else f"?draft={v}")}
        for v in engine.versions()
    ]


def _spec_at(model: str, name: str) -> dict:
    with engine.using(name):
        return engine.spec(model)


def spec_changes(draft: str) -> dict[str, dict]:
    """What the draft changes in each model's spec against live: its version label, inputs whose default moved,
    inputs added or gone, and rows whose formula changed. Models the draft leaves alone are left out."""
    out = {}
    for m in engine.MODELS:
        a, b = _spec_at(m, engine.LIVE), _spec_at(m, draft)
        ia = {i["key"]: i for i in a["inputs"]}
        ib = {i["key"]: i for i in b["inputs"]}
        moved = [
            {"key": k, "label": ib[k].get("label", k), "live": ia[k]["value"], "draft": ib[k]["value"]}
            for k in ia
            if k in ib and ia[k]["value"] != ib[k]["value"]
        ]
        ra = {r["key"]: r.get("formula") for r in a["rows"] if not r.get("text")}
        rb = {r["key"]: r.get("formula") for r in b["rows"] if not r.get("text")}
        change = {
            "version": {"live": a.get("version"), "draft": b.get("version")},
            "inputs_moved": moved,
            "inputs_added": sorted(set(ib) - set(ia)),
            "inputs_gone": sorted(set(ia) - set(ib)),
            "rows_changed": sorted(k for k in ra.keys() & rb.keys() if ra[k] != rb[k]),
            "rows_added": sorted(set(rb) - set(ra)),
            "rows_gone": sorted(set(ra) - set(rb)),
        }
        if a.get("version") != b.get("version") or any(v for k, v in change.items() if k != "version"):
            out[m] = change
    return out


def _headline(record, name: str) -> tuple[dict | None, str | None]:
    """The saved scenario's headline under version ``name``, or why it cannot be run there."""
    from connect_labs.effectiveness import scenario_groups

    with engine.using(name):
        try:
            return scenario_groups.headline_for(record), None
        except explore.ExploreError as exc:
            return None, exc.message


def moves(live: dict | None, draft: dict | None) -> list[dict]:
    """The headline results that move by more than ``DRIFT`` from live to the draft, with the change in %."""
    out = []
    for r in compare.RESULTS:
        a, b = (live or {}).get(r.key), (draft or {}).get(r.key)
        if a is None or b is None or abs(b - a) <= DRIFT * max(abs(a), 1e-9):
            continue
        out.append(
            {
                "key": r.key,
                "label": r.label,
                "unit": r.unit,
                "better": r.better,
                "live": a,
                "draft": b,
                "change_pct": (b - a) / abs(a) * 100 if a else None,
            }
        )
    return out


def compare_scenarios(records, draft: str) -> dict:
    """Re-run each saved scenario under live and under ``draft``; say what the draft changes and what moves.

    ``records`` are ``SavedScenario`` rows the viewer may see. Raises ``engine.UnknownVersion`` for a draft that does
    not exist; comparing live with live is refused the same way, since there is nothing to review."""
    draft = engine.resolve(draft)
    if draft == engine.LIVE:
        raise engine.UnknownVersion(draft)
    rows = []
    for record in records:
        live, live_err = _headline(record, engine.LIVE)
        new, new_err = _headline(record, draft)
        moved = moves(live, new)
        rows.append(
            {
                "id": record.pk,
                "name": record.name,
                "open_path": f"{reverse('cea:workspace')}?scenario={record.pk}",
                "open_draft_path": f"{reverse('cea:workspace')}?scenario={record.pk}&model_version={draft}",
                "models": list((record.params or {}).get("models", "").split(",")),
                "live": live,
                "draft": new,
                "moves": moved,
                "error": live_err or (f"Cannot be run under the draft: {new_err}" if new_err else None),
            }
        )
    return {
        "live": engine.describe(engine.LIVE),
        "draft": engine.describe(draft),
        "spec_changes": spec_changes(draft),
        "attributes": [vars(r) for r in compare.RESULTS],
        "scenarios": rows,
        "moved": sum(1 for r in rows if r["moves"]),
        "count": len(rows),
    }
