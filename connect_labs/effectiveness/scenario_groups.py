"""Scenario groups: the rules for keeping scenarios together under one question, and for comparing them.

A group (``models.ScenarioGroup``) is what is being thought about; its scenarios are the answers tried, in order. This
module is the one place the rules live, for the pages and for an agent, as ``saved`` is for single scenarios:

* A group is private until its owner shares it; only the owner changes it or the order of its scenarios. A shared group
  shows the viewer only the scenarios in it they may see.
* ``compare_group`` runs every scenario through the same sizing the pages use, sets the headlines side by side
  (``compare``), and says what moved since each scenario's snapshot. Computed headlines are cached by data version and
  release, so a re-compare after a deploy or a data load recomputes and the same page twice does not.
"""

from __future__ import annotations

import hashlib
import json

from django.core.cache import cache
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from connect_labs.effectiveness import compare, engine, explore, people, saved, sizing
from connect_labs.effectiveness.models import SavedScenario, ScenarioGroup
from connect_labs.effectiveness.saved import SavedError, signed_in

MAX_NAME = 200
HEADLINE_TTL = 6 * 60 * 60


def _visible(user):
    if not signed_in(user):
        return ScenarioGroup.objects.filter(shared=True)
    return ScenarioGroup.objects.filter(Q(owner=user) | Q(shared=True))


def get(user, pk: int) -> ScenarioGroup:
    group = _visible(user).select_related("owner").filter(pk=pk).first()
    if group is None:
        raise SavedError("That group is not available to you.", 404)
    return group


def _owned(user, pk: int) -> ScenarioGroup:
    group = get(user, pk)
    if group.owner_id != user.pk:
        raise SavedError("Only the person who made a group can change it.", 403)
    return group


def members(user, group: ScenarioGroup) -> list[SavedScenario]:
    """The group's scenarios the viewer may see, in order."""
    return list(saved._visible(user).filter(group=group).select_related("owner").order_by("position", "pk"))


def as_dict(group: ScenarioGroup, viewer, *, with_scenarios: bool = True, headlines: bool = False) -> dict:
    out = {
        "id": group.pk,
        "name": group.name,
        "question": group.question,
        "summary": group.summary,
        "shared": group.shared,
        "mine": signed_in(viewer) and group.owner_id == viewer.pk,
        "owner": getattr(group.owner, "name", "") or group.owner.get_username(),
        "path": reverse("cea:group", args=[group.pk]),
        "created_at": group.created_at.isoformat(),
        "updated_at": group.updated_at.isoformat(),
    }
    if with_scenarios:
        out["scenarios"] = [
            {
                "id": s.pk,
                "name": s.name,
                "note": s.note,
                "position": s.position,
                "derived_from": s.derived_from_id,
                "open_path": f"{reverse('cea:workspace')}?scenario={s.pk}",
                "models": _models_of(s),
                "description": _description_of(s),
                "created_at": s.created_at.isoformat(),
                "updated_at": s.updated_at.isoformat(),
                "baselined_at": (s.snapshot or {}).get("at"),
                # what it gave (today's if cached, else its baseline's): nothing is computed to list a group
                **({"headline": peek(s)[0]} if headlines else {}),
            }
            for s in members(viewer, group)
        ]
    return out


def _models_of(record: SavedScenario) -> list[str]:
    """The programmes a saved scenario runs, read from its link without running it."""
    try:
        return list(saved.scenario_of(record).models)
    except explore.ExploreError:
        return []


def _description_of(record: SavedScenario) -> dict | None:
    """A saved scenario in the CEA's own terms (``describe``), read from its link without running it."""
    from connect_labs.effectiveness import describe

    try:
        return describe.describe(saved.scenario_of(record))
    except explore.ExploreError:
        return None


def listing(user, *, headlines: bool = False) -> list[dict]:
    """The groups the viewer may see, the most recently changed first, each with a count, its scenario names and
    their programmes (and, with ``headlines``, what each gave, without computing anything)."""
    rows = list(_visible(user).select_related("owner"))
    ordered = sorted(rows, key=lambda g: g.updated_at, reverse=True)
    out = []
    for g in ordered:
        d = as_dict(g, user, headlines=headlines)
        d["models"] = list(dict.fromkeys(m for sc in d["scenarios"] for m in sc["models"]))
        d["programmes"] = [compare.programme(m) for m in d["models"]]
        out.append(d)
    return out


def save(
    user,
    name: str,
    *,
    question: str | None = None,
    summary: str | None = None,
    shared: bool | None = None,
    overwrite: bool = False,
    scenario_ids: list[int] | None = None,
) -> tuple[ScenarioGroup, bool]:
    """Make a group, or (with ``overwrite``) change the one of that name. ``scenario_ids`` puts the user's own
    scenarios in it in that order (a scenario in no group before, or another of the user's, moves here). Returns
    ``(group, created)``."""
    if not signed_in(user):
        raise SavedError("Sign in to make a group.", 403)
    name = (name or "").strip()
    if not name:
        raise SavedError("Give the group a name.")
    if len(name) > MAX_NAME:
        raise SavedError(f"A name is at most {MAX_NAME} characters.")
    group = ScenarioGroup.objects.filter(owner=user, name=name).first()
    created = group is None
    if group and not overwrite:
        raise SavedError(f"You already have a group called {name!r}.", 409, id=group.pk)
    if created:
        group = ScenarioGroup(owner=user, name=name)
    for field, value in (("question", question), ("summary", summary)):
        if value is not None:
            setattr(group, field, value.strip())
    if shared is not None:
        group.shared = bool(shared)
    group.save()
    if scenario_ids is not None:
        arrange(user, group, scenario_ids)
    return group, created


def update(user, pk: int, *, name=None, question=None, summary=None, shared=None, scenario_ids=None) -> ScenarioGroup:
    group = _owned(user, pk)
    if name is not None:
        name = name.strip()
        if not name:
            raise SavedError("Give the group a name.")
        clash = ScenarioGroup.objects.filter(owner=user, name=name).exclude(pk=group.pk).first()
        if clash:
            raise SavedError(f"You already have a group called {name!r}.", 409, id=clash.pk)
        group.name = name
    for field, value in (("question", question), ("summary", summary)):
        if value is not None:
            setattr(group, field, value.strip())
    if shared is not None:
        group.shared = bool(shared)
    group.save()
    if scenario_ids is not None:
        arrange(user, group, scenario_ids)
    return group


def delete(user, pk: int) -> None:
    """Delete a group. Its scenarios are kept, ungrouped."""
    _owned(user, pk).delete()


def arrange(user, group: ScenarioGroup, scenario_ids: list[int]) -> None:
    """Put these of the user's own scenarios in ``group`` in this order, and take out of it any not listed."""
    ids = [int(i) for i in scenario_ids]
    if len(set(ids)) != len(ids):
        raise SavedError("A scenario can be in the order once.")
    mine = {s.pk: s for s in SavedScenario.objects.filter(owner=user, pk__in=ids)}
    missing = [i for i in ids if i not in mine]
    if missing:
        raise SavedError(f"Scenarios {missing} are not yours, so they cannot be put in your group.", 403)
    SavedScenario.objects.filter(group=group).exclude(pk__in=ids).update(group=None)
    for position, pk in enumerate(ids):
        SavedScenario.objects.filter(pk=pk).update(group=group, position=position)


# ------------------------------------------------------------------------------------------------------ comparing


def _release() -> str:
    from django.conf import settings

    return getattr(settings, "APP_RELEASE", None) or ""


def _headline_key(record: SavedScenario, kind: str = "headline") -> str:
    # The model version and its commit are part of the key: a draft's headline is never served as live's.
    models_at = f"{engine.version()}@{engine.source().get('commit')}"
    return (
        f"cea:{kind}:"
        + hashlib.sha1(
            f"{people.data_version()}|{models_at}|{json.dumps(record.params, sort_keys=True)}".encode()
        ).hexdigest()
    )


def peek(record: SavedScenario) -> tuple[dict | None, str | None]:
    """The scenario's headline without computing anything: today's if it is cached, else what it gave when it was
    baselined, else nothing. Returns ``(headline, "today" | "baseline" | None)``. This is what a page shows at once."""
    got = cache.get(_headline_key(record))
    if got is not None:
        return got, "today"
    base = (record.snapshot or {}).get("headline")
    return (base, "baseline") if base else (None, None)


def headline_for(record: SavedScenario) -> dict:
    """The scenario's headline now, from the sizing the pages use; cached under the data version and release.
    Raises ``explore.ExploreError`` for a scenario that can no longer be run."""
    key = _headline_key(record)
    got = cache.get(key)
    if got is None:
        got = _size(record)[0]
    return got


def _size(record: SavedScenario) -> tuple[dict, dict]:
    """Size a saved scenario once and cache both what the comparison reads (its headline) and what the by-country
    table reads (``bycountry.compact``), so a group's two views never size a scenario twice."""
    from connect_labs.effectiveness import bycountry

    payload = sizing.market_of(saved.scenario_of(record))
    head, small = compare.headline(payload), bycountry.compact(payload)
    cache.set(_headline_key(record), head, HEADLINE_TTL)
    cache.set(_headline_key(record, f"bycountry{bycountry.SHAPE}"), small, HEADLINE_TTL)
    return head, small


def sized_for_table(record: SavedScenario) -> dict:
    """A saved scenario's answer as the by-country table reads it (``bycountry.compact``), cached as the headline is.
    Raises ``explore.ExploreError`` for a scenario that can no longer be run."""
    from connect_labs.effectiveness import bycountry

    got = cache.get(_headline_key(record, f"bycountry{bycountry.SHAPE}"))
    return got if got is not None else _size(record)[1]


def selection(raw, order: list[int]) -> list[int]:
    """The scenarios a person ticked to compare (``?sel=22,23,24``, or a list of ids), as ids of this group in the
    group's order. An id not in the group is ignored; nothing ticked (or nothing that is here) is ``[]``: compare all.
    """
    if raw is None or raw == "":
        return []
    words = raw.split(",") if isinstance(raw, str) else list(raw)
    picked = set()
    for w in words:
        try:
            picked.add(int(str(w).strip()))
        except ValueError:
            raise SavedError(f"{str(w).strip()!r} is not a scenario id.") from None
    return [i for i in order if i in picked]


def reference_of(selected: list[int], reference: int | None, order: list[int]) -> int | None:
    """The scenario the others are measured from: the one asked for when it is among those compared, else the first
    of them (the first ticked, or the group's first when nothing is ticked)."""
    pool = selected or order
    if reference in pool:
        return reference
    return pool[0] if pool else None


def by_country(user, group: ScenarioGroup, selected=None) -> dict:
    """The group's visible scenarios one row per country, a column group per scenario and programme, with footnotes
    (``bycountry.of_group``). A scenario that cannot be run keeps its column, empty, with a note saying why.
    ``selected`` (ids, or ``"22,23"``) keeps to the scenarios ticked for comparison; none is all of them."""
    from connect_labs.effectiveness import bycountry

    records = members(user, group)
    sel = selection(selected, [r.pk for r in records])
    if sel:
        records = [r for r in records if r.pk in sel]
    short = compare.shortened([r.name for r in records], [r.pk for r in records])
    items = []
    for record in records:
        base = {"id": record.pk, "name": record.name, "short": short[record.pk]}
        try:
            items.append({**base, "payload": sized_for_table(record)})
        except explore.ExploreError as exc:
            items.append({**base, "models": _models_of(record), "error": exc.message})
    table = bycountry.of_group(items)
    return {
        "group": as_dict(group, user, with_scenarios=False),
        "model_version": engine.describe(),
        "selected": sel,
        **table,
    }


def compare_group(
    user,
    group: ScenarioGroup,
    *,
    reference: int | None = None,
    rebaseline: bool = False,
    live: bool = True,
    selected=None,
    everyone: bool = False,
) -> dict:
    """The group's visible scenarios side by side. With ``rebaseline`` (owner only) each scenario's snapshot becomes
    what it gives now. ``live=False`` computes nothing: each scenario shows today's headline if it is cached, else its
    baseline (``source`` says which), so a page can open at once and offer to check against today.

    ``selected`` (ids, or ``"22,23"``) is the scenarios ticked for comparison: ``scenarios`` is only those, measured
    from the reference among them (``reference_of``); none ticked is all of them. ``everyone`` adds every scenario of
    the group measured from that same reference (``everyone``), for the page's list of all of them. A re-baseline
    stores every scenario's figures whatever is ticked."""
    if rebaseline and engine.version() != engine.LIVE:
        raise SavedError("Re-baseline against the live models only: a draft's numbers are not a baseline.", 400)
    # Under a draft, a cached or baselined headline is live's: compute rather than show it as the draft's.
    live = live or rebaseline or engine.version() != engine.LIVE
    if rebaseline and group.owner_id != getattr(user, "pk", None):
        raise SavedError("Only the person who made a group can re-baseline it.", 403)
    records = members(user, group)
    order = [r.pk for r in records]
    sel = selection(selected, order)
    ref = reference_of(sel, reference, order)
    if sel and not (everyone or rebaseline):
        records = [r for r in records if r.pk in sel]  # an agent asking for two scenarios sizes only those two
    items = []
    for record in records:
        item = {
            "id": record.pk,
            "name": record.name,
            "note": record.note,
            "position": record.position,
            "derived_from": record.derived_from_id,
            "open_path": f"{reverse('cea:workspace')}?scenario={record.pk}",
            "snapshot": record.snapshot.get("headline") if record.snapshot else None,
            "baselined_at": (record.snapshot or {}).get("at"),
            "owner": saved._owner_label(record),
            "created_at": record.created_at.isoformat(),
            "updated_at": record.updated_at.isoformat(),
            "models_changed": [],
        }
        try:
            item["scenario"] = saved.scenario_of(record)
            if live:
                item["headline"], item["source"] = headline_for(record), "today"
            else:
                got, item["source"] = peek(record)
                item["headline"] = got or {}
            item["models_changed"] = saved.models_changed(record.saved_against, item["scenario"])
        except explore.ExploreError as exc:
            from connect_labs.effectiveness.scenario import Scenario

            item.update(scenario=Scenario(), headline={}, error=exc.message)
        if rebaseline and item["headline"]:
            record.snapshot = {"headline": item["headline"], "at": timezone.now().isoformat(), "release": _release()}
            record.save(update_fields=["snapshot", "updated_at"])
            item["snapshot"], item["baselined_at"] = item["headline"], record.snapshot["at"]
        items.append(item)
    baselines = [i["baselined_at"] for i in items if i.get("baselined_at")]
    shown = [i for i in items if not sel or i["id"] in sel]
    out = {
        "group": {**as_dict(group, user, with_scenarios=False), "last_baselined": max(baselines, default=None)},
        "model_version": engine.describe(),
        **compare.compare(shown, ref),
        "selected": sel,
    }
    if everyone:
        out["everyone"] = out["scenarios"] if not sel else compare.compare(items, ref)["scenarios"]
    return out
