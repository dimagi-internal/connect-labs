"""Keeping a large caseload up to date without downloading all of it again.

CommCare HQ's restore API sends either everything the user holds or, given the token of an earlier
sync (``since``), only what changed. Merging changes is where a copy can drift: a case leaves a
caseload by being closed, given to someone else, unlinked, or because the *user* moved group, and
the last of these sends nothing at all. So a merged copy is never trusted on its own. `refresh`
asks HQ to confirm it: the ``state`` parameter carries a hash of the case ids held, and HQ answers
412 when they are not the ones it holds for that sync. Anything but a confirmed copy is dropped and
the whole restore read instead.

Below `SYNC_ABOVE` cases the whole restore is as quick as the two short requests, so it is always
read. The figures are in ``docs/CASE_READS.md``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable

from .cases import Restore, parse_restore

#: The caseload from which changes are asked for instead of everything.
SYNC_ABOVE = 1000


class SyncRefused(Exception):
    """HQ won't sync from this token or these cases (HTTP 412): read the whole restore."""


#: ``fetch(since, state)``: the restore API's answer; both empty for the whole restore.
Fetch = Callable[[str, str], bytes]


def state_hash(case_ids) -> str:
    """HQ's hash of a set of case ids (``casexml.apps.phone.checksum``): the XOR of their MD5s."""
    total, empty = 0, True
    for case_id in case_ids:
        total ^= int.from_bytes(hashlib.md5(case_id.encode(), usedforsecurity=False).digest(), "big")
        empty = False
    return "ccsh:" if empty else f"ccsh:{total:032x}"


def merge(held: Restore, changes: Restore) -> Restore:
    """`held` with `changes` applied. A case that was closed or changed owner is left out: whether
    it still belongs (a closed parent of an open case does) is HQ's to say, through `state_hash`."""
    cases = {c["case_id"]: c for c in held.cases}
    for new in changes.cases:
        old = cases.pop(new["case_id"], None)
        if new["closed"] or (old and new["owner_id"] and new["owner_id"] != old["owner_id"]):
            continue
        if old:
            new = {
                **new,
                "case_type": new["case_type"] or old["case_type"],
                "case_name": new["case_name"] or old["case_name"],
                "owner_id": new["owner_id"] or old["owner_id"],
                "properties": {**old["properties"], **new["properties"]},
                "index": {**old["index"], **new["index"]},
            }
        # An index sent without a case id has been removed.
        new["index"] = {k: v for k, v in new["index"].items() if v["case_id"]}
        cases[new["case_id"]] = new
    return Restore(held.user_id, held.username, list(cases.values()), changes.sync_token, changes.user_data)


def refresh(held: Restore | None, fetch: Fetch) -> Restore:
    """The user's cases as HQ has them now, from `held` and what changed since when that is quicker."""
    if held is not None and held.sync_token and len(held.cases) >= SYNC_ABOVE:
        try:
            changes = parse_restore(fetch(held.sync_token, state_hash(c["case_id"] for c in held.cases)))
            if changes.user_id == held.user_id and changes.sync_token:
                merged = merge(held, changes)
                # HQ's answer to this one only confirms (or refuses) the merged copy. A change made in
                # between is in it, and is picked up by the next refresh, from the older token kept here.
                fetch(merged.sync_token, state_hash(c["case_id"] for c in merged.cases))
                return merged
        except SyncRefused:
            pass
    return parse_restore(fetch("", ""))
