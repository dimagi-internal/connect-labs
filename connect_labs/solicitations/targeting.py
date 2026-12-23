"""Targeting submissions: the one place they are written, read and compared.

The model is in `targeting_models.py`. The rules this module keeps:

* **A submission is a whole statement.** It names every area it grades. With
  ``carry_forward`` the areas the current view graded and the new one does not
  mention are copied into it (marked ``carried``), so a follow-up can change two
  districts without restating twenty, and the new submission still reads alone.
* **Nothing is overwritten.** A new submission for an organisation and programme
  supersedes the current one; the old one stays, and `history` lists them all.
  Real and synthetic submissions keep separate chains, so a simulation never
  supersedes what an organisation really said.
* **Grades come from a vocabulary** (`vocabulary`): code defaults, which an
  organisation running calls may override in labs Settings
  (`targeting.vocabulary`, organisation layer). A grade outside it is refused.
* **Service areas are derived.** `OrgServiceAreas.areas` is rebuilt from the
  current real submissions of every programme: an area is in it when its grade
  ``works_here``. The plain "where do you work" writes (`geography.set_org_areas`,
  a response's answer, an org link) are themselves submissions, for no programme
  in particular, every area graded ``working``. So every existing reader of
  service areas keeps working, and every change is kept.

Who may do what: an organisation's members and platform support
(`access.can_manage_org`), and Dimagi staff (`geography.may_ask_many`), who enter
what an organisation said in an EOI, a form or a conversation, write and read its
submissions; anyone holding a usable targeting link for the organisation writes
through that link (`geography_views`).
"""

from __future__ import annotations

import copy
from datetime import datetime

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone

from connect_labs.scope_config.namespaces import Namespace, register_namespace
from connect_labs.solicitations import access, reach, service_areas
from connect_labs.solicitations.targeting_models import (
    ANY_PROGRAMME,
    SOURCE_SERVICE_AREAS,
    SOURCES,
    TargetingArea,
    TargetingSubmission,
)

VOCABULARY = "targeting.vocabulary"
MAX_NOTE = 2000
MAX_EVIDENCE_KEYS = 20

#: The grade every plain "where do you work" area gets.
WORKING = "working"

DEFAULT_VOCABULARY = {
    # Best first: `rank` orders them, so a change can be read as better or worse.
    "grades": [
        {
            "key": "working",
            "label": "Currently working here",
            "short": "Working",
            "works_here": True,
            "colour": "#15803d",
        },
        {
            "key": "confident",
            "label": "Confident we can deliver",
            "short": "Confident",
            "works_here": False,
            "colour": "#65a30d",
        },
        {
            "key": "could_expand",
            "label": "Could expand here",
            "short": "Could expand",
            "works_here": False,
            "colour": "#0284c7",
        },
        {
            "key": "not_confident",
            "label": "Willing, not confident",
            "short": "Willing, unsure",
            "works_here": False,
            "colour": "#d97706",
        },
        {"key": "no_access", "label": "No access", "works_here": False, "colour": "#6b7280"},
        {"key": "unsafe", "label": "Unsafe to work", "short": "Unsafe", "works_here": False, "colour": "#b91c1c"},
    ],
    "programmes": [
        {"key": "chc", "label": "CHC"},
        {"key": "mbw", "label": "MBW"},
        {"key": "kc", "label": "Kangaroo Care"},
    ],
}

_KEY = {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,39}$"}

VOCABULARY_NAMESPACE = register_namespace(
    Namespace(
        key=VOCABULARY,
        label="Targeting grades and programmes",
        description=(
            "The grades an organisation can give an area when it says where it could run a programme, and the "
            "programmes it can say it for. Replaces the defaults whole."
        ),
        schema={
            "type": "object",
            "properties": {
                "grades": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 12,
                    "items": {
                        "type": "object",
                        "properties": {
                            "key": _KEY,
                            "label": {"type": "string", "minLength": 1, "maxLength": 80},
                            # For a table cell; the label when not given.
                            "short": {"type": "string", "minLength": 1, "maxLength": 20},
                            "works_here": {"type": "boolean"},
                            "colour": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"},
                        },
                        "required": ["key", "label"],
                        "additionalProperties": False,
                    },
                },
                "programmes": {
                    "type": "array",
                    "maxItems": 40,
                    "items": {
                        "type": "object",
                        "properties": {"key": _KEY, "label": {"type": "string", "minLength": 1, "maxLength": 80}},
                        "required": ["key", "label"],
                        "additionalProperties": False,
                    },
                },
            },
            "additionalProperties": False,
        },
        defaults=copy.deepcopy(DEFAULT_VOCABULARY),
        layers=frozenset({"organization"}),
    )
)


# -- the vocabulary ----------------------------------------------------------------


def vocabulary(owner_org=None) -> dict:
    """The grades and programmes in effect: the defaults, under the asking organisation's own layer.

    ``owner_org`` is the organisation asking (a call's owner); None for the defaults.
    The ``working`` grade is always there: the plain service-area writes need it.
    """
    vocab = copy.deepcopy(DEFAULT_VOCABULARY)
    if owner_org is not None:
        from connect_labs.scope_config.models import ScopeConfig

        row = ScopeConfig.objects.filter(
            namespace=VOCABULARY, scope_type="organization", scope_key=str(owner_org.slug)
        ).first()
        if row and isinstance(row.data, dict):
            vocab.update({k: copy.deepcopy(v) for k, v in row.data.items() if k in ("grades", "programmes")})
    if not any(g["key"] == WORKING for g in vocab["grades"]):
        vocab["grades"].insert(0, copy.deepcopy(DEFAULT_VOCABULARY["grades"][0]))
    for rank, grade in enumerate(vocab["grades"]):
        grade["rank"] = rank
        grade.setdefault("works_here", grade["key"] == WORKING)
        grade.setdefault("colour", "#6b7280")
    return vocab


def _grades(vocab) -> dict[str, dict]:
    return {g["key"]: g for g in vocab["grades"]}


def programme_label(programme: str, vocab=None) -> str:
    if not programme:
        return "Any programme"
    for p in (vocab or vocabulary())["programmes"]:
        if p["key"] == programme:
            return p["label"]
    return programme.upper()


# -- permissions -------------------------------------------------------------------


def may_read(caller, org) -> bool:
    """Grades can be sensitive ("unsafe"): an organisation's members, support and Dimagi staff only."""
    from connect_labs.solicitations import geography

    return access.can_manage_org(caller, org) or geography.may_ask_many(caller)


def _require_write(caller, org) -> None:
    if not may_read(caller, org):
        raise PermissionDenied(f"Only members of {org.name}, platform support or Dimagi staff can say where it works.")


def require_read(caller, org) -> None:
    if not may_read(caller, org):
        raise PermissionDenied(f"Only members of {org.name}, platform support or Dimagi staff can read its targeting.")


# -- writing -----------------------------------------------------------------------


def _clean_text(value, field: str, limit: int = MAX_NOTE) -> str:
    text = str(value or "").strip()
    if len(text) > limit:
        raise ValidationError({field: f"at most {limit} characters"})
    return text


def _clean_evidence(value, i: int) -> dict:
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValidationError({"areas": f"area {i + 1}: evidence must be an object, e.g. {{'population': 52000}}"})
    if len(value) > MAX_EVIDENCE_KEYS:
        raise ValidationError({"areas": f"area {i + 1}: at most {MAX_EVIDENCE_KEYS} evidence entries"})
    out = {}
    for k, v in value.items():
        if not isinstance(v, (str, int, float, bool)) or (isinstance(v, str) and len(v) > 500):
            raise ValidationError({"areas": f"area {i + 1}: evidence {k!r} must be a short text, number or yes/no"})
        out[str(k)[:60]] = v
    return out


def _graded(raw, vocab) -> list[dict]:
    """[{area (stored), grade, note, evidence}] from a caller's list, areas resolved, grades checked.

    Unlike a plain service-area list, an area inside another graded area is kept:
    "the region, not confident; this district in it, confident" is a real answer.
    """
    if not isinstance(raw, list) or not raw:
        raise ValidationError({"areas": "grade at least one area"})
    if len(raw) > service_areas.MAX_AREAS:
        raise ValidationError({"areas": f"grade at most {service_areas.MAX_AREAS} areas"})
    grades = _grades(vocab)
    out, seen = [], set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValidationError({"areas": f"area {i + 1} must be an object"})
        grade = str(item.get("grade") or "")
        if grade not in grades:
            raise ValidationError(
                {"areas": f"area {i + 1}: grade {grade!r} is not one of {', '.join(sorted(grades))}"}
            )
        desc = {k: v for k, v in item.items() if k not in ("grade", "note", "evidence")}
        # One area at a time, so nesting is not dropped; `normalise` resolves and checks it.
        [area] = service_areas.normalise([desc], field="areas", country_only=True) or [None]
        if area is None:
            raise ValidationError({"areas": f"area {i + 1} could not be resolved"})
        if area["key"] in seen:
            raise ValidationError({"areas": f"{area['name']} is graded twice; give it one grade"})
        seen.add(area["key"])
        out.append(
            {
                "area": area,
                "grade": grade,
                "note": _clean_text(item.get("note"), "areas", 500),
                "evidence": _clean_evidence(item.get("evidence"), i),
            }
        )
    return out


def current(org, programme: str = ANY_PROGRAMME, *, synthetic: bool = False) -> TargetingSubmission | None:
    """The organisation's current view for a programme: its newest submission nothing supersedes."""
    return (
        TargetingSubmission.objects.filter(org=org, programme=programme or "", synthetic=synthetic)
        .filter(superseded_by__isnull=True)
        .order_by("-submitted_at", "-id")
        .first()
    )


@transaction.atomic
def submit(
    caller,
    org,
    *,
    programme: str,
    source: str,
    areas,
    solicitation=None,
    response=None,
    link=None,
    submitted_by_name: str = "",
    submitted_at: datetime | None = None,
    note: str = "",
    carry_forward: bool = False,
    synthetic: bool = False,
    user=None,
    _checked: bool = False,
) -> TargetingSubmission:
    """Record one submission and make it the current view for (org, programme).

    ``_checked`` is for callers that have already decided who may write (a link,
    the plain service-area writes in `geography`).
    """
    if not _checked:
        _require_write(caller, org)
    owner = solicitation.owner_org if solicitation is not None else None
    vocab = vocabulary(owner)
    programme = (programme or "").strip().lower()
    if programme and programme not in {p["key"] for p in vocab["programmes"]}:
        known = ", ".join(p["key"] for p in vocab["programmes"])
        raise ValidationError({"programme": f"{programme!r} is not a programme here; one of: {known}"})
    if source not in dict(SOURCES):
        raise ValidationError({"source": f"one of: {', '.join(dict(SOURCES))}"})
    if response is not None:
        if response.llo_entity_id != org.pk:
            raise ValidationError({"response": "that response is not this organisation's"})
        solicitation = solicitation or response.solicitation
        synthetic = synthetic or bool(response.synthetic)
    now = timezone.now()
    when = submitted_at or now
    if when > now:
        raise ValidationError({"submitted_at": "cannot be in the future"})
    graded = _graded(areas, vocab)

    # Lock the chain so two saves at once cannot both supersede the same submission.
    list(
        TargetingSubmission.objects.select_for_update()
        .filter(org=org, programme=programme, synthetic=synthetic)
        .values_list("pk", flat=True)
    )
    previous = current(org, programme, synthetic=synthetic)
    if previous is not None and when < previous.submitted_at:
        raise ValidationError(
            {"submitted_at": f"is earlier than the current submission ({previous.submitted_at:%Y-%m-%d %H:%M})"}
        )
    submission = TargetingSubmission.objects.create(
        org=org,
        programme=programme,
        source=source,
        solicitation=solicitation,
        response=response,
        link=link,
        submitted_by_name=_clean_text(submitted_by_name, "submitted_by_name", 200),
        entered_by=user,
        submitted_at=when,
        created_at=now,
        supersedes=previous,
        note=_clean_text(note, "note"),
        synthetic=synthetic,
    )
    rows = [
        TargetingArea(
            submission=submission,
            area=g["area"],
            key=g["area"]["key"],
            name=g["area"]["name"],
            level=g["area"]["level"],
            country=g["area"]["country"],
            grade=g["grade"],
            note=g["note"],
            evidence=g["evidence"],
        )
        for g in graded
    ]
    if carry_forward and previous is not None:
        said = {g["area"]["key"] for g in graded}
        rows += [
            TargetingArea(
                submission=submission,
                area=old.area,
                key=old.key,
                name=old.name,
                level=old.level,
                country=old.country,
                grade=old.grade,
                note=old.note,
                evidence=old.evidence,
                carried=True,
            )
            for old in previous.areas.all()
            if old.key not in said
        ]
    TargetingArea.objects.bulk_create(rows)
    if programme == ANY_PROGRAMME and previous is not None and previous.reach:
        # This asks nothing about reach: keep what the organisation said for the places still named.
        submission.reach = reach.carried(previous.reach, [row.area for row in rows])
        submission.save(update_fields=["reach"])
    if not synthetic:
        refresh_service_areas(org, link=link, user=user)
    return submission


#: The first key of the advisory lock `refresh_service_areas` takes per organisation.
_REFRESH_LOCK = 74_310


def refresh_service_areas(org, *, link=None, user=None):
    """Rebuild the organisation's service areas from its current real submissions (every programme)."""
    from connect_labs.solicitations.geography_models import OrgServiceAreas

    # One rebuild per organisation at a time: submissions lock per programme, but this record is the
    # organisation's, so a rebuild must read only after any other one has committed (else an older
    # snapshot can be written over a newer one). Released when the transaction ends.
    if connection.in_atomic_block:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [_REFRESH_LOCK, org.pk])
    areas, seen = [], set()
    currents = list(
        TargetingSubmission.objects.filter(org=org, synthetic=False, superseded_by__isnull=True)
        .select_related("solicitation__owner_org")
        .order_by("programme", "-submitted_at")
        .prefetch_related("areas")
    )
    works: dict[int, set[str]] = {}
    for sub in currents:
        owner = sub.solicitation.owner_org if sub.solicitation_id else None
        works[sub.pk] = {g["key"] for g in vocabulary(owner)["grades"] if g["works_here"]}
    # The plain list first, so an area keeps the outline it was first given there.
    for sub in sorted(currents, key=lambda s: s.programme != ANY_PROGRAMME):
        for row in sub.areas.all():
            if row.grade in works[sub.pk] and row.key not in seen:
                seen.add(row.key)
                areas.append(row.area)
    # A country only named stays only named while a place in it is named elsewhere: as `normalise` does.
    said = {a["country"] for a in areas if not a.get("no_detail")}
    areas = [a for a in areas if not (a.get("no_detail") and a["country"] in said)]
    # How easy each place is to reach is said with the plain list, so it is that list's.
    plain = next((s for s in currents if s.programme == ANY_PROGRAMME), None)
    reach = list(plain.reach or []) if plain is not None else []
    record, _ = OrgServiceAreas.objects.update_or_create(
        org=org,
        defaults={
            "areas": areas,
            "reach": reach,
            "updated_at": timezone.now(),
            "updated_by": user,
            "updated_via": link,
        },
    )
    return record


def record_service_areas(org, areas: list[dict], *, link=None, user=None, response=None, source=None, reach=None):
    """The plain "where do you work" list, as a submission for no programme (every area ``working``).

    ``areas`` are already resolved (`service_areas.normalise`); ``reach`` already
    checked against them (`reach.clean`); the caller has already decided who may
    write. Returns the rebuilt `OrgServiceAreas`.
    """
    from connect_labs.solicitations import targeting_models as tm

    if source is None:
        source = (
            tm.SOURCE_LINK if link is not None else tm.SOURCE_CALL if response is not None else SOURCE_SERVICE_AREAS
        )
    with transaction.atomic():
        list(
            TargetingSubmission.objects.select_for_update()
            .filter(org=org, programme=ANY_PROGRAMME, synthetic=False)
            .values_list("pk", flat=True)
        )
        previous = current(org, ANY_PROGRAMME)
        submission = TargetingSubmission.objects.create(
            org=org,
            programme=ANY_PROGRAMME,
            source=source,
            response=response,
            solicitation=response.solicitation if response is not None else None,
            link=link,
            entered_by=user,
            submitted_at=max(timezone.now(), previous.submitted_at) if previous else timezone.now(),
            supersedes=previous,
            reach=list(reach or []),
        )
        TargetingArea.objects.bulk_create(
            TargetingArea(
                submission=submission,
                area=area,
                key=area["key"],
                name=area["name"],
                level=area["level"],
                country=area["country"],
                grade=WORKING,
            )
            for area in areas
        )
        return refresh_service_areas(org, link=link, user=user)


# -- reading -----------------------------------------------------------------------


def history(org, programme: str | None = None, *, synthetic: bool | None = False):
    """Every submission for the organisation (one programme, or all), newest first."""
    qs = TargetingSubmission.objects.filter(org=org).select_related("solicitation", "response", "supersedes")
    if programme is not None:
        qs = qs.filter(programme=programme)
    if synthetic is not None:
        qs = qs.filter(synthetic=synthetic)
    return qs.prefetch_related("areas").order_by("programme", "-submitted_at", "-id")


def serialize_area(row: TargetingArea, vocab=None, *, geometry: bool = False) -> dict:
    grade = _grades(vocab or vocabulary()).get(row.grade, {})
    area = row.area if geometry else {k: v for k, v in row.area.items() if k != "geometry"}
    return {
        **area,
        "grade": row.grade,
        "grade_label": grade.get("label", row.grade),
        "works_here": bool(grade.get("works_here")),
        "note": row.note,
        "evidence": row.evidence,
        "carried": row.carried,
    }


def serialize(sub: TargetingSubmission, *, areas: bool = True, geometry: bool = False) -> dict:
    vocab = vocabulary(sub.solicitation.owner_org if sub.solicitation_id else None)
    rows = list(sub.areas.all())
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.grade] = counts.get(row.grade, 0) + 1
    out = {
        "id": sub.pk,
        "org": sub.org.slug,
        "org_name": sub.org.name,
        "programme": sub.programme,
        "programme_label": programme_label(sub.programme, vocab),
        "source": sub.source,
        "source_label": dict(SOURCES).get(sub.source, sub.source),
        "solicitation_id": sub.solicitation.public_id if sub.solicitation_id else None,
        "solicitation_title": sub.solicitation.title if sub.solicitation_id else None,
        "response_id": sub.response_id,
        "link_id": sub.link_id,
        "submitted_by_name": sub.submitted_by_name,
        "entered_by": getattr(sub.entered_by, "email", "") or "",
        "submitted_at": sub.submitted_at.isoformat(),
        "created_at": sub.created_at.isoformat(),
        "supersedes_id": sub.supersedes_id,
        "is_current": sub.is_current,
        "synthetic": sub.synthetic,
        "note": sub.note,
        "area_count": len(rows),
        "grade_counts": counts,
    }
    if areas:
        out["areas"] = [serialize_area(row, vocab, geometry=geometry) for row in rows]
    return out


def compare(older: TargetingSubmission | None, newer: TargetingSubmission) -> dict:
    """What changed between two submissions of one organisation and programme, area by area.

    ``{"added": [...], "removed": [...], "changed": [{name, key, from, to, direction}], "same": n}``;
    ``direction`` is ``better`` or ``worse`` by the vocabulary's order (best first).
    """
    if older is not None and (older.org_id != newer.org_id or older.programme != newer.programme):
        raise ValidationError({"compare": "compare two submissions of the same organisation and programme"})
    vocab = vocabulary(newer.solicitation.owner_org if newer.solicitation_id else None)
    rank = {g["key"]: g["rank"] for g in vocab["grades"]}
    label = {g["key"]: g["label"] for g in vocab["grades"]}
    before = {row.key: row for row in older.areas.all()} if older is not None else {}
    after = {row.key: row for row in newer.areas.all()}
    added = [
        {"key": k, "name": r.name, "level": r.level, "grade": r.grade, "grade_label": label.get(r.grade, r.grade)}
        for k, r in after.items()
        if k not in before
    ]
    removed = [
        {"key": k, "name": r.name, "level": r.level, "grade": r.grade, "grade_label": label.get(r.grade, r.grade)}
        for k, r in before.items()
        if k not in after
    ]
    changed, same = [], 0
    for k, r in after.items():
        if k not in before:
            continue
        old = before[k].grade
        if old == r.grade:
            same += 1
            continue
        changed.append(
            {
                "key": k,
                "name": r.name,
                "level": r.level,
                "from": old,
                "from_label": label.get(old, old),
                "to": r.grade,
                "to_label": label.get(r.grade, r.grade),
                "direction": "better" if rank.get(r.grade, 99) < rank.get(old, 99) else "worse",
            }
        )
    return {
        "older_id": older.pk if older is not None else None,
        "newer_id": newer.pk,
        "added": added,
        "removed": removed,
        "changed": changed,
        "same": same,
    }


def current_views(*, orgs=None, programme: str | None = None, solicitation=None, synthetic: bool = False):
    """The current submissions, one per (organisation, programme), for some organisations or a call's respondents."""
    qs = TargetingSubmission.objects.filter(superseded_by__isnull=True, synthetic=synthetic).select_related(
        "org", "solicitation"
    )
    if programme is not None:
        qs = qs.filter(programme=programme)
    if orgs is not None:
        qs = qs.filter(org__in=list(orgs))
    if solicitation is not None:
        org_ids = solicitation.responses.exclude(llo_entity=None).values_list("llo_entity_id", flat=True)
        qs = qs.filter(org_id__in=list(org_ids))
    return qs.prefetch_related("areas").order_by("org__name", "programme")


def for_call(
    solicitation, *, programme: str | None = None, synthetic: bool | None = None
) -> list[TargetingSubmission]:
    """What each organisation answered THIS call: its newest submission made for it, per programme.

    Not the organisation's current view: an answer given to a later call does not change this one's.
    """
    qs = TargetingSubmission.objects.filter(solicitation=solicitation).select_related("org", "supersedes")
    if programme is not None:
        qs = qs.filter(programme=programme)
    if synthetic is not None:
        qs = qs.filter(synthetic=synthetic)
    newest = {}
    for sub in qs.prefetch_related("areas").order_by("-submitted_at", "-id"):
        newest.setdefault((sub.org_id, sub.programme, sub.synthetic), sub)
    return sorted(newest.values(), key=lambda s: (s.org.name, s.programme))


def set_need_map(caller, solicitation, ref: str) -> None:
    """The map of need a call's area pages show (``"<map slug>:<layer id>"``; blank for none)."""
    from connect_labs.map_views.service import need_layer

    if not access.can_manage(caller, solicitation):
        raise PermissionDenied("Only whoever manages this call can set its map of need.")
    ref = (ref or "").strip()
    if ref and need_layer(ref) is None:
        raise ValidationError(
            {
                "need_map": f"{ref!r} is not a shaded layer of admin areas on a shared map "
                "('<map slug>:<layer id>'; not internal, and not on a private map)"
            }
        )
    solicitation.need_map = ref
    solicitation.save(update_fields=["need_map"])


def call_answers_url(solicitation) -> str:
    """The signed-in page of a call's area answers (geography_views.AreaAnswersView)."""
    from django.urls import reverse

    base = (getattr(settings, "LABS_PUBLIC_URL", "") or "").rstrip("/")
    return f"{base}{reverse('solicitations:area_answers', args=[solicitation.public_id])}"


def need_for(by_key: dict, key: str) -> dict | None:
    """A place's row on a need map: its own, else that of the area it lies in (`hdx-SOM.012.010` in `hdx-SOM.012`).

    A source often gives one figure for a whole city or region, and the places inside it are still picked.
    """
    while key:
        if key in by_key:
            return by_key[key]
        key = key.rpartition(".")[0]
    return None


#: Grades that say an organisation could not work there. Every other grade is a yes: an organisation that is
#: willing but not confident still counts.
CANNOT_WORK = ("no_access", "unsafe")


def answers_table(subs, need: dict | None = None, vocab=None) -> dict:
    """A call's answers as one table: a row per place, a column per organisation, a grade in each cell.

    Rows are in order of need when the call has a need map (places it does not rank come last),
    and each says how many organisations could work there: every grade but `CANNOT_WORK`. Places where none
    could are kept apart, in ``nobody``, so a page never has to show a 0.
    """
    grades = _grades(vocab or vocabulary())
    by_key = (need or {}).get("by_key") or {}
    places: dict[str, dict] = {}
    for i, sub in enumerate(subs):
        for row in sub.areas.all():
            place = places.setdefault(
                row.key,
                {
                    "key": row.key,
                    "name": row.name,
                    "parent_name": row.area.get("parent_name", ""),
                    "level": row.level,
                    "geometry": row.area.get("geometry"),
                    "need": need_for(by_key, row.key),
                    "cells": [None] * len(subs),
                    "could_work": 0,
                },
            )
            place["cells"][i] = {"grade": grades.get(row.grade, {"label": row.grade}), "note": row.note}
            place["could_work"] += row.grade not in CANNOT_WORK
    rows = sorted(
        places.values(),
        key=lambda p: (p["need"]["rank"] if p["need"] else 10**6, -p["could_work"], p["parent_name"], p["name"]),
    )
    return {
        "orgs": [s.org for s in subs],
        "rows": [r for r in rows if r["could_work"]],
        "nobody": [r for r in rows if not r["could_work"]],
    }


def map_url(orgs, programme: str | None = None, *, synthetic: bool = False, solicitation=None) -> str:
    """The signed-in map of these organisations' current graded areas (geography_views.TargetingMapView)."""
    from urllib.parse import urlencode

    from django.urls import reverse

    query = {}
    if solicitation is not None:
        query["solicitation"] = solicitation.pk
    else:
        query["orgs"] = ",".join(o.slug for o in orgs)
    if programme is not None:
        query["programme"] = programme or "any"
    if synthetic:
        query["synthetic"] = "1"
    base = (getattr(settings, "LABS_PUBLIC_URL", "") or "").rstrip("/")
    return f"{base}{reverse('solicitations:targeting_map')}?{urlencode(query)}"
