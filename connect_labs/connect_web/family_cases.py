"""Which CommCare case a Connect family is: so Aiki's "Start visit" opens that family's visit form.

Connect knows a worker's visits by the delivery's ``entity_id`` / ``entity_name``, which the
deliver app's form *computes*; the player knows cases by their CommCare case id. They are not the
same id (worker_day's docstring: on the Kangaroo Care app the registration's entity is
``<child_name><mothers_phone_number>`` and a visit's ``<child_name><mothers_phone_number>-<n>-<uuid>``,
while the case ids are uuids). So labs reads the worker's **restore** (the cases their phone has,
`work_areas.fetch_restore`, with the worker's own HQ token, server-side) and looks for the case the
family key was computed from, most certain first:

1. a case property (or the case's name) that *is* the key (an app that stores the entity id on
   its case, or computes it as the name);
2. the key spelled as one of the case's values followed by another — the name, then a phone
   number or id (``Aminu`` + ``8031040130``): what an ``entity_id`` calculate of the form
   ``concat(<name>, <property>)`` produces;
3. the only case whose name is the family's name.

At each step more than one candidate is narrowed to those whose name is the family's name; still
more than one (or none) goes on to the next step, and no step answering is no answer (a visit must
never open the wrong family's form). Seen live on the Kangaroo Care demo (2026-12-05): a worker's
open ``visit`` cases carry ``child_name`` + ``mothers_phone_number`` too, and old ones from an
earlier registration spell a Connect key whose baby case is gone; the only open case named as the
family is then the answer. The player then walks
the menus to the case exactly as a ``?case=`` link does (static/connect_web/state.ts `locateCase`).

A found case id is cached per worker and family (`FAMILY_CASE_TTL`); "not found" is not cached, so
a family registered a moment ago is found on the next tap.
"""

from __future__ import annotations

import hashlib

from . import cache as lcache
from . import formplayer, service, work_areas

FAMILY_CASE_TTL = 10 * 60
#: The longest family key / name accepted (Connect's entity ids are short).
MAX_KEY = 200


def _norm(value) -> str:
    return " ".join(str(value or "").split()).casefold()


def _values(case: dict) -> list[str]:
    return [v for v in (case.get("properties") or {}).values() if isinstance(v, str) and v.strip()]


def _is_key(case: dict, key: str) -> bool:
    return any(_norm(v) == key for v in [case.get("case_name"), *_values(case)])


def _spells_key(case: dict, key: str) -> bool:
    """``key`` is one of the case's values (its name first) directly followed by another of them."""
    props = _values(case)
    tails = {_norm(v) for v in props}
    for head in [case.get("case_name") or "", *props]:
        h = _norm(head)
        if h and key.startswith(h) and len(key) > len(h) and key[len(h) :] in tails:
            return True
    return False


def _named(case: dict, name: str) -> bool:
    return bool(name) and _norm(case.get("case_name")) == name


def _one(candidates: list[dict], name: str) -> str | None:
    if not candidates:
        return None
    if len(candidates) > 1:
        candidates = [c for c in candidates if _named(c, name)]
    return candidates[0]["case_id"] if len(candidates) == 1 else None


def match_case(cases: list[dict], key: str, name: str = "") -> str | None:
    """The case id of the family `key` (Connect's entity id up to its first ``-``) named `name`, or None."""
    key, name = _norm(key), _norm(name)
    for test in (
        (lambda c: _is_key(c, key)) if key else None,
        (lambda c: _spells_key(c, key)) if key else None,
        (lambda c: _named(c, name)) if name else None,
    ):
        if test is None:
            continue
        if case_id := _one([c for c in cases if test(c)], name):
            return case_id
    return None


def _cache_name(opportunity_uuid: str, key: str, name: str) -> str:
    digest = hashlib.sha256(f"{_norm(key)}\n{_norm(name)}".encode()).hexdigest()[:24]
    return f"fam:{opportunity_uuid}:{digest}"


def case_for_family(session, opportunity_id: str, key: str, name: str = "") -> str | None:
    """The CommCare case id of the worker's family in a claimed opportunity's deliver app, or None."""
    key, name = str(key or "")[:MAX_KEY], str(name or "")[:MAX_KEY]
    if not key.strip() and not name.strip():
        return None
    target = formplayer.target_for(session, opportunity_id, "deliver")
    cache_name = _cache_name(target.opportunity_id, key, name)
    if hit := lcache.lookup(session, cache_name):
        return hit
    token = service.hq_token(session, target.domain, target.hq_base)
    cases = work_areas.parse_cases(work_areas.fetch_restore(target.hq_base, target.domain, token), case_type=None)
    case_id = match_case(cases, key, name)
    if case_id:
        lcache.remember(session, cache_name, case_id, FAMILY_CASE_TTL)
    return case_id
