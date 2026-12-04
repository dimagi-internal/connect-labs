"""Frozen scenarios: the numbers as they were submitted to a funder, kept next to what the models give now.

A saved scenario keeps its link, never its numbers (``saved``), so it always reads with today's models. That is right
for working, and wrong for "the version of Liberia that shows why we submitted what we did": once a scenario has gone
to a funder, the figures it gave then are a record. Freezing keeps that record on the scenario, in its
``saved_against`` (which already says what models it was saved against), under ``frozen``:

* ``at``, ``note`` and ``link`` (the proposal, or wherever it went), and who froze it;
* the model version and commit, and each model's spec version, it was frozen against;
* the headline it gave then (``compare.headline``: deaths averted with its range, cost, cost per death, the multiple,
  people, places, countries) and the link it gave it for;
* the baseline method it ran under (``baseline``: method, sources, year and label) and every location input each place
  ran at (``inputs``: per model, per place, each input's value, source, release, method and how, from
  ``sizing_hooks.baseline_inputs``), so the numbers can be shown and reproduced even after the indicator database or a
  source file is reloaded (the methods review, section 4.8).

A frozen scenario's link cannot be replaced (``saved.save`` refuses it until it is unfrozen); its name, note, sharing
and group can still change. ``view`` shows the frozen numbers, and, when the models have moved since, today's next to
them with what moved.
"""

from __future__ import annotations

from django.utils import timezone

from connect_labs.effectiveness import compare, engine, explore, saved, sizing
from connect_labs.effectiveness.models import SavedScenario

MAX_LINK = 2000


def is_frozen(record: SavedScenario) -> bool:
    return bool((record.saved_against or {}).get("frozen"))


def freeze(user, pk: int, *, note: str = "", link: str = "") -> SavedScenario:
    """Freeze the owner's scenario at the live models: keep what it gives now, with a note and a link."""
    saved._need_user(user)
    record = saved.get(user, pk)
    if record.owner_id != user.pk:
        raise saved.SavedError("Only the person who saved a scenario can freeze it.", 403)
    if is_frozen(record):
        raise saved.SavedError("That scenario is already frozen: unfreeze it first to freeze it again.", 409)
    note, link = (note or "").strip(), (link or "").strip()
    if not note:
        raise saved.SavedError("Say what the scenario was submitted for (the funder, the proposal) in the note.")
    if link and not link.startswith(("https://", "http://")):
        raise saved.SavedError("The link is a web address starting https://.")
    if len(link) > MAX_LINK:
        raise saved.SavedError(f"A link is at most {MAX_LINK} characters.")
    with engine.using(engine.LIVE):
        try:
            scenario = saved.scenario_of(record)
            payload = sizing.market_of(scenario)
            headline = compare.headline(payload)
        except explore.ExploreError as exc:
            raise saved.SavedError(
                f"That scenario can no longer be run, so it cannot be frozen: {exc.message}"
            ) from None
        stamp = saved.stamp(scenario)
        model = engine.describe(engine.LIVE)
    record.saved_against = {
        **stamp,
        "frozen": {
            "at": timezone.now().isoformat(timespec="seconds"),
            "by": getattr(user, "name", "") or user.get_username(),
            "note": note,
            "link": link,
            "model_version": model["name"],
            "commit": model["commit"],
            "versions": stamp["versions"],
            "params": record.params,
            "headline": headline,
            "baseline": frozen_baseline(scenario),
            "inputs": frozen_inputs(payload),
        },
    }
    record.save(update_fields=["saved_against", "updated_at"])
    return record


def frozen_baseline(scenario) -> dict:
    from connect_labs.effectiveness import choices, sources

    b = choices.baseline(scenario.values())
    return {
        "method": sources.method(b),
        "sources": list(sources.sources_of(b)),
        "baseline_year": sources.year_of(b),
        "label": sources.label(b),
    }


#: The order of each frozen input's fields (``inputs`` keeps them as lists, so a large plan stays small).
INPUT_FIELDS = ("key", "value", "source", "release", "method", "how")


def frozen_inputs(payload: dict) -> dict:
    """``{model: {"fields": INPUT_FIELDS, "places": {place key: {"name", "iso3", "inputs": [[...], ...]}}}}``."""
    out = {}
    for m in payload["models"]:
        places = {}
        for r in m["rows"]:
            places[r["key"]] = {
                "name": r["name"],
                "iso3": r["iso3"],
                "inputs": [[i.get(f) for f in INPUT_FIELDS] for i in r.get("baseline_inputs") or []],
            }
        out[m["model"]] = {"fields": list(INPUT_FIELDS), "places": places}
    return out


def inputs_table(got: dict, limit: int = 40) -> list[dict]:
    """A frozen record's inputs as rows a page lists: ``{"model", "place", "key", "value", "source", "release",
    "method", "how"}``, the first ``limit`` places of each model."""
    rows = []
    for model, block in (got.get("inputs") or {}).items():
        fields = block.get("fields") or list(INPUT_FIELDS)
        for p in list((block.get("places") or {}).values())[:limit]:
            for vals in p["inputs"]:
                rows.append({"model": model, "place": p["name"], **dict(zip(fields, vals))})
    return rows


def unfreeze(user, pk: int) -> SavedScenario:
    """Take the frozen record off the owner's scenario; it reads with today's models again."""
    saved._need_user(user)
    record = saved.get(user, pk)
    if record.owner_id != user.pk:
        raise saved.SavedError("Only the person who saved a scenario can unfreeze it.", 403)
    if is_frozen(record):
        record.saved_against = {k: v for k, v in record.saved_against.items() if k != "frozen"}
        record.save(update_fields=["saved_against", "updated_at"])
    return record


def view(record: SavedScenario, *, current: bool = False) -> dict | None:
    """The frozen record for a page or a tool, or None. ``models_moved`` lists the programmes whose model has changed
    since it was frozen. With ``current`` (and a move), today's headline is computed and set next to the frozen one
    (``now``), with what moved (``moves``); without it, today's is shown only if it is already cached."""
    got = (record.saved_against or {}).get("frozen")
    if not got:
        return None
    out = {k: v for k, v in got.items() if k != "params"}
    out["inputs_table"] = inputs_table(got)
    out["inputs_kept"] = bool(got.get("inputs"))
    with engine.using(engine.LIVE):
        try:
            scenario = saved.scenario_of(record)
        except explore.ExploreError:
            out.update(models_moved=list(engine.MODELS), now=None, moves=[], now_error="It can no longer be run.")
            return out
        moved = saved.models_changed({"commit": got.get("commit"), "versions": got.get("versions") or {}}, scenario)
        out["models_moved"] = moved
        out["now"], out["moves"] = None, []
        if moved:
            from connect_labs.effectiveness import scenario_groups, versions

            if current:
                now = scenario_groups.headline_for(record)
            else:
                now, source = scenario_groups.peek(record)
                now = now if source == "today" else None
            if now:
                out["now"] = now
                out["moves"] = [
                    {**m, "frozen": m.pop("live"), "now": m.pop("draft")} for m in versions.moves(got["headline"], now)
                ]
    return out
