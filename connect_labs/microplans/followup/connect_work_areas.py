"""A follow-up study's work areas in Connect: uploaded and assigned through Connect's export API,
as the person acting (their Connect OAuth token, the same one labs reads ``/export/...`` with).

Checked against ``dimagi/commcare-connect`` (``data_export/urls.py``,
``data_export/views/microplanning.py``, ``data_export/serializer.py``), all under
``/export/opportunity/<opportunity id>/``:

* ``GET work_areas/`` (``Accept: application/json; version=2.0``, scope ``export``; paginated like
  every v2 export): ``{id, slug, ward, status, building_count, expected_visit_count, case_id,
  case_properties, work_area_group, work_area_group_name, username, centroid, boundary}``.
* ``POST work_areas/bulk_create/`` (scope ``write``, an admin of the opportunity): a JSON list of at
  most 500 ``{slug, ward, centroid, boundary, building_count, expected_visit_count,
  target_population, lga, state, work_area_group_name, implementation_area_name}``. Connect turns
  each item into a row of its CSV importer, so the values follow ``CONNECT_IMPORT_CONTRACT.md``.
  201 = the importer's result; 400 = ``{"errors": [...]}`` (or ``{"error"}``); 404 = not an
  admin, or Microplanning is not turned on for the opportunity.
* ``PATCH work_areas/bulk_update/`` (scope ``write``): a JSON list of at most 100
  ``{"id": <work area id>, "opportunity_access": <OpportunityAccess id or null>,
  "work_area_group": <group id>}``; assigns and syncs the HQ work-area cases. A group change alone
  needs no program-manager organisation, and reaches the app of an area already assigned. Assigning
  answers 404 unless the caller is an ADMIN of a managing organisation OTHER than the holding one
  (the program's organisation, a supervising one or the funder; ``user_is_opportunity_pm``). 400 =
  work areas that cannot be assigned (excluded or inaccessible); 502 = CommCare HQ sync failed and
  nothing was kept.
* ``GET work_area_groups/`` (``{id, name, ward, ...}``) and ``POST work_area_groups/write/`` (scope
  ``write``, an admin): one ``{name, ward}`` makes a group. Its answer has no id, so ids are read back.
  There is no delete: a day nobody is planned on any more stays as an empty group.
* ``GET audit_report_entries/`` carries ``username`` + ``opportunity_access``, but only for
  workers with an audit entry. The full username -> access id list is only on Connect's
  session-authenticated microplanning page, which a token cannot read: ACE reads it there
  (ace-connect ``connect_list_microplanning_assignees``) and passes it in (``access_ids``).
"""

from __future__ import annotations

import logging

import httpx
from django.conf import settings

from connect_labs.labs.integrations.connect.export_client import ExportAPIClient, ExportAPIError

logger = logging.getLogger(__name__)

CREATE_MAX = 500  # Connect's CSV_IMPORT_MAX_ROWS
UPDATE_MAX = 100  # Connect's BULK_MAX_ITEMS
TIMEOUT = 120.0

PM_ORG_404 = (
    "Connect answered 404 to the assignment of opportunity {opp}: assigning work areas needs an ADMIN of "
    "the program-manager organisation (the program's organisation, a supervising organisation or the "
    "funder), not only of the organisation holding the opportunity. Sign in to Labs as such an admin, or "
    "assign in Connect."
)


ADMIN_404 = (
    "Connect answered 404 to the upload to opportunity {opp}: the signed-in person "
    "must be an admin of an organisation that manages it (or it does not exist)."
)


# Connect's token views check the `microplanning` flag against the opportunity and its program only
# (commcare-connect flags/models.py Flag.is_active: request.org is unset outside the web middleware),
# so a flag switched on for the ORGANIZATION lets the web pages work but 404s every API write.
FLAG_HINT = (
    "Connect's API honours the flag only when it is on for the opportunity or its program, not for the "
    "organization; ask a Connect admin to add this opportunity (or its program) to the microplanning flag."
)


class ConnectWorkAreaError(Exception):
    """Connect refused or failed a work-area call. ``str()`` is safe to show."""

    def __init__(self, message: str, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message)


def _client(access_token: str) -> ExportAPIClient:
    return ExportAPIClient(base_url=settings.CONNECT_PRODUCTION_URL, access_token=access_token, timeout=TIMEOUT)


def _path(opportunity_id, tail: str) -> str:
    return f"/export/opportunity/{int(opportunity_id)}/{tail}"


def _chunks(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _read(access_token: str, opportunity_id, tail: str, what: str) -> list[dict]:
    with _client(access_token) as client:
        try:
            return client.fetch_all(_path(opportunity_id, tail))
        except ExportAPIError as e:
            cause = e.__cause__
            status = cause.response.status_code if isinstance(cause, httpx.HTTPStatusError) else None
            if status == 404:
                message = (
                    f"Connect would not list opportunity {opportunity_id}'s {what} (HTTP 404): the signed-in "
                    "person is not a member of its organisation or program, or it does not exist."
                )
            elif status in (401, 403):
                message = (
                    f"Connect refused to list opportunity {opportunity_id}'s {what} (HTTP {status}): "
                    "sign in to Labs again."
                )
            elif status:
                message = f"Connect would not list opportunity {opportunity_id}'s {what} (HTTP {status})."
            else:
                message = f"Connect could not be reached to list opportunity {opportunity_id}'s {what}."
            raise ConnectWorkAreaError(message, status) from e


def list_work_areas(access_token: str, opportunity_id) -> list[dict]:
    """Every work area of the opportunity, read from Connect now (every page)."""
    return _read(access_token, opportunity_id, "work_areas/", "work areas")


def access_ids_from_audit(access_token: str, opportunity_id) -> dict[str, int]:
    """``{username: OpportunityAccess id}`` for the workers with an audit entry on the opportunity."""
    out: dict[str, int] = {}
    for row in _read(access_token, opportunity_id, "audit_report_entries/", "audit entries"):
        username, access = row.get("username"), row.get("opportunity_access")
        if username and access not in (None, ""):
            try:
                out[str(username)] = int(access)
            except (TypeError, ValueError):
                continue
    return out


def _refusal(response: httpx.Response) -> str:
    """Connect's own reason, flattened to one line."""
    try:
        body = response.json()
    except ValueError:
        return (response.text or "")[:300]
    if isinstance(body, dict):
        if isinstance(body.get("errors"), list):
            return "; ".join(str(e) for e in body["errors"])[:600]
        for key in ("error", "detail"):
            if isinstance(body.get(key), str):
                return body[key]
        return "; ".join(f"{k}: {v}" for k, v in body.items())[:600]
    if isinstance(body, list):
        return "; ".join(str(e) for e in body if e)[:600]
    return str(body)[:300]


def _write(access_token: str, method: str, opportunity_id, tail: str, body: list[dict] | dict) -> httpx.Response:
    with _client(access_token) as client:
        try:
            return client.http_client.request(
                method,
                f"{client.base_url}{_path(opportunity_id, tail)}",
                json=body,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )
        except httpx.HTTPError as e:
            raise ConnectWorkAreaError(f"Connect could not be reached; nothing was written ({e}).") from e


def _scope_refusal(status: int) -> str:
    return (
        f"Connect refused the write (HTTP {status}): the Labs sign-in does not carry Connect's write scope. "
        "Sign out of Labs and sign in again, then retry."
    )


def bulk_create(access_token: str, opportunity_id, items: list[dict]) -> list[dict]:
    """Create work areas in Connect, in chunks of at most 500. Returns Connect's result per chunk."""
    results, done = [], 0
    for chunk in _chunks(list(items), CREATE_MAX):
        response = _write(access_token, "POST", opportunity_id, "work_areas/bulk_create/", chunk)
        status = response.status_code
        if status in (200, 201):
            try:
                results.append(response.json())
            except ValueError:
                results.append({})
            done += len(chunk)
            continue
        reason = _refusal(response)
        if status in (401, 403):
            message = _scope_refusal(status)
        elif status == 404 and "flag" in reason.lower():
            message = (
                f"Microplanning is not turned on for opportunity {opportunity_id} in Connect's API ({reason}). "
                f"{FLAG_HINT}"
            )
        elif status == 404:
            message = ADMIN_404.format(opp=opportunity_id)
        else:
            message = f"Connect refused the work areas (HTTP {status})" + (f": {reason}" if reason else ".")
        if done:
            message += f" The first {done} work area(s) were created before this."
        logger.warning("Connect work-area create %s for opp %s: %s", status, opportunity_id, reason[:300])
        raise ConnectWorkAreaError(message, status)
    return results


def bulk_update(access_token: str, opportunity_id, items: list[dict], *, moving: bool = False) -> list:
    """Assign (``{"id", "opportunity_access"}``) work areas in Connect, or, ``moving``, change their
    group (``{"id", "work_area_group"}``), in chunks of at most 100."""
    what, did = ("change of visit day", "moved") if moving else ("assignment", "assigned")
    results, done = [], 0
    for chunk in _chunks(list(items), UPDATE_MAX):
        response = _write(access_token, "PATCH", opportunity_id, "work_areas/bulk_update/", chunk)
        status = response.status_code
        if status == 200:
            try:
                results.append(response.json())
            except ValueError:
                results.append(None)
            done += len(chunk)
            continue
        reason = _refusal(response)
        if status in (401, 403):
            message = _scope_refusal(status)
        elif status == 404 and "flag" in reason.lower():
            message = (
                f"Microplanning is not turned on for opportunity {opportunity_id} in Connect's API ({reason}). "
                f"{FLAG_HINT}"
            )
        elif status == 404:
            message = ADMIN_404.format(opp=opportunity_id) if moving else PM_ORG_404.format(opp=opportunity_id)
        elif status == 502:
            message = f"Connect could not sync the {what} to CommCare HQ, so it kept none of this chunk: {reason}"
        else:
            message = f"Connect refused the {what} (HTTP {status})" + (f": {reason}" if reason else ".")
        if done:
            message += f" The first {done} work area(s) were {did} before this."
        logger.warning("Connect work-area assign %s for opp %s: %s", status, opportunity_id, reason[:300])
        raise ConnectWorkAreaError(message, status)
    return results


# --- what the actions do with them --------------------------------------------------------------


def _area_summary(row: dict) -> dict:
    return {
        "slug": row.get("slug"),
        "id": row.get("id"),
        "status": row.get("status"),
        "username": row.get("username") or None,
    }


def _point(value) -> tuple[float, float] | None:
    """``(lon, lat)`` from a centroid as Connect returns it (GeoJSON ``{"coordinates": [lon, lat]}``)
    or as the work-area items carry it (``"lon lat"``)."""
    try:
        if isinstance(value, dict):
            lon, lat = value.get("coordinates")[:2]
        elif isinstance(value, str):
            lon, lat = value.replace("POINT", "").strip(" ()").split()[:2]
        else:
            return None
        return float(lon), float(lat)
    except (TypeError, ValueError, IndexError, AttributeError):
        return None


SAME_PLACE_DEG = 2e-5  # ~2 m: Connect stores the point it was sent, so ours read back within rounding


def foreign_slugs(expected: dict[str, str], connect_rows) -> list[str]:
    """Slugs Connect already holds whose centroid is NOT the household ``expected`` gives for it.

    Household ids are numbered per study (``HH-0001`` …), so a second study pointed at the same
    opportunity reuses the first one's slugs. A slug match alone would then treat another study's
    household as ours: skip its upload and assign the wrong place to a worker."""
    out = []
    for row in connect_rows:
        slug = str(row.get("slug"))
        if slug not in expected:
            continue
        ours, theirs = _point(expected[slug]), _point(row.get("centroid"))
        if ours is None or theirs is None:
            continue
        if abs(ours[0] - theirs[0]) > SAME_PLACE_DEG or abs(ours[1] - theirs[1]) > SAME_PLACE_DEG:
            out.append(slug)
    return sorted(out)


def collision_message(opportunity_id, slugs: list[str]) -> str:
    shown = ", ".join(slugs[:10]) + (f" and {len(slugs) - 10} more" if len(slugs) > 10 else "")
    return (
        f"Opportunity {opportunity_id} already has work areas {shown} at other places: another study (or an "
        "earlier upload) on this opportunity uses the same household ids. Nothing was sent; give this study "
        "its own Connect opportunity."
    )


#: A work area in one of these is finished with: its visit day is history and is left alone.
DONE_STATUSES = {"VISITED", "EXPECTED_VISIT_REACHED", "EXCLUDED", "INACCESSIBLE"}


def day_changes(items: list[dict], connect_rows) -> dict[int, dict]:
    """Work areas Connect holds under another group (visit day) than ``items`` give them:
    ``{work area id: item}``."""
    by_slug = {str(w.get("slug")): w for w in connect_rows}
    out = {}
    for item in items:
        row = by_slug.get(str(item["slug"]))
        group = item.get("work_area_group_name") or ""
        if row is None or not group or group == item.get("ward"):
            continue  # no planned day: the group is only the ward, and Connect's own grouping stands
        if str(row.get("status") or "").upper() in DONE_STATUSES:
            continue
        if (row.get("work_area_group_name") or "") != group:
            out[row["id"]] = item
    return out


def move_days(access_token: str, opportunity_id, changes: dict[int, dict]) -> int:
    """Put each work area (``day_changes``) in its item's group, making the groups Connect lacks.
    An area already assigned shows its new day in the enumerator's app at the next sync."""
    if not changes:
        return 0

    def groups() -> dict[str, int]:
        rows = _read(access_token, opportunity_id, "work_area_groups/", "work area groups")
        return {str(g.get("name")): g["id"] for g in rows}

    wanted = {i["work_area_group_name"]: i["ward"] for i in changes.values()}
    have = groups()
    missing = [n for n in wanted if n not in have]
    for name in missing:
        response = _write(
            access_token,
            "POST",
            opportunity_id,
            "work_area_groups/write/",
            {"name": name, "ward": wanted[name]},
        )
        if response.status_code not in (200, 201):
            status, reason = response.status_code, _refusal(response)
            message = _scope_refusal(status) if status in (401, 403) else f"HTTP {status}: {reason}"
            raise ConnectWorkAreaError(f"Connect would not make the visit day {name!r}: {message}", status)
    if missing:
        have = groups()
    items = [{"id": wa, "work_area_group": have[i["work_area_group_name"]]} for wa, i in changes.items()]
    bulk_update(access_token, opportunity_id, items, moving=True)
    return len(items)


def leftovers(expected: dict[str, str], connect_rows) -> list[dict]:
    """The study's own work areas (``expected``: slug -> its centroid) an enumerator still holds and
    never visited. Another study's area under the same slug (``foreign_slugs``) is not ours."""
    foreign = set(foreign_slugs(expected, connect_rows))
    return [
        w
        for w in connect_rows
        if str(w.get("slug")) in expected
        and str(w.get("slug")) not in foreign
        and w.get("username")
        and str(w.get("status") or "").upper() == "NOT_VISITED"
    ]


def take_back(access_token: str, opportunity_id, expected: dict[str, str]) -> int:
    """Unassign the study's unvisited work areas, which takes them off the enumerators' phones.

    Connect puts every opportunity's work areas in the worker's one CommCare case list, untagged, so
    whatever a finished study leaves assigned turns up in the list of the next one."""
    left = leftovers(expected, list_work_areas(access_token, opportunity_id))
    if left:
        bulk_update(access_token, opportunity_id, [{"id": w["id"], "opportunity_access": None} for w in left])
    return len(left)


def upload(access_token: str, opportunity_id, items: list[dict]) -> dict:
    """Send the work areas Connect does not have yet, move the ones it holds under another visit day
    (their group) to the day ``items`` give, then read back what it holds for them.

    Reads ``work_areas/`` first and sends only the slugs that are missing, so a repeat never
    double-uploads. Returns ``{opportunity_id, sent, already_in_connect, days_moved, result,
    work_areas}``, with ``days_error`` when the upload worked and moving the days did not;
    raises ``ConnectWorkAreaError``."""
    wanted = [str(i["slug"]) for i in items]
    existing = list_work_areas(access_token, opportunity_id)
    clash = foreign_slugs({str(i["slug"]): i.get("centroid") for i in items}, existing)
    if clash:
        raise ConnectWorkAreaError(collision_message(opportunity_id, clash))
    have = {str(w.get("slug")) for w in existing}
    to_send = [i for i in items if str(i["slug"]) not in have]
    result = bulk_create(access_token, opportunity_id, to_send) if to_send else []
    moved, days_error = 0, None
    try:
        moved = move_days(access_token, opportunity_id, day_changes(items, existing))
    except ConnectWorkAreaError as e:
        days_error = str(e)
    after = {str(w.get("slug")): w for w in list_work_areas(access_token, opportunity_id)}
    return {
        "opportunity_id": int(opportunity_id),
        "sent": len(to_send),
        "already_in_connect": len(items) - len(to_send),
        "days_moved": moved,
        **({"days_error": days_error} if days_error else {}),
        "result": result,
        "work_areas": [_area_summary(after[s]) for s in wanted if s in after],
        "not_in_connect": [s for s in wanted if s not in after],
    }


def plan_assignment(
    access_token: str, opportunity_id, rows: list[dict], supplied: dict[str, int], expected: dict | None = None
) -> dict:
    """Resolve an assignment (``[{work_area, username}]``) to Connect ids, reading only.

    Usernames resolve from Connect's audit entries first, then ``supplied`` (the caller's
    mapping, and the one kept on the study); slugs from ``work_areas/``. Returns ``{items,
    missing_usernames, missing_slugs, sources, audit_error}``: ``items`` is the bulk update when
    nothing is missing. ``expected`` (slug -> the centroid this study uploaded) refuses a slug that
    Connect holds at another place (``foreign_slugs``), so a reused id never assigns the wrong place."""
    audit_error = None
    try:
        audit = access_ids_from_audit(access_token, opportunity_id)
    except ConnectWorkAreaError as e:
        audit, audit_error = {}, str(e)
    folded_audit = {k.casefold(): v for k, v in audit.items()}
    folded_supplied = {str(k).casefold(): int(v) for k, v in (supplied or {}).items()}
    ids, sources, missing_users = {}, {"audit_entries": 0, "supplied": 0}, []
    for username in sorted({str(r["username"]) for r in rows}):
        key = username.casefold()
        if key in folded_audit:
            ids[username] = folded_audit[key]
            sources["audit_entries"] += 1
        elif key in folded_supplied:
            ids[username] = folded_supplied[key]
            sources["supplied"] += 1
        else:
            missing_users.append(username)
    existing = list_work_areas(access_token, opportunity_id)
    if expected:
        clash = foreign_slugs(
            expected, [w for w in existing if str(w.get("slug")) in {str(r["work_area"]) for r in rows}]
        )
        if clash:
            raise ConnectWorkAreaError(collision_message(opportunity_id, clash))
    by_slug = {str(w.get("slug")): w for w in existing}
    missing_slugs = sorted({str(r["work_area"]) for r in rows if str(r["work_area"]) not in by_slug})
    items = []
    if not missing_users and not missing_slugs:
        items = [
            {"id": by_slug[str(r["work_area"])]["id"], "opportunity_access": ids[str(r["username"])]} for r in rows
        ]
    return {
        "items": items,
        "missing_usernames": missing_users,
        "missing_slugs": missing_slugs,
        "sources": sources,
        "audit_error": audit_error,
    }


def assign(access_token: str, opportunity_id, rows: list[dict], items: list[dict]) -> dict:
    """PATCH the assignment, then read ``work_areas/`` back and confirm each slug's username."""
    bulk_update(access_token, opportunity_id, items)
    after = {str(w.get("slug")): w for w in list_work_areas(access_token, opportunity_id)}
    areas, wrong = [], []
    for r in rows:
        row = after.get(str(r["work_area"])) or {}
        got = row.get("username") or None
        areas.append({"slug": str(r["work_area"]), "username": got})
        if str(got or "").casefold() != str(r["username"]).casefold():
            wrong.append({"slug": str(r["work_area"]), "expected": r["username"], "in_connect": got})
    out = {
        "assigned_in_connect": not wrong,
        "opportunity_id": int(opportunity_id),
        "assigned": len(rows) - len(wrong),
        "work_areas": areas,
    }
    if wrong:
        out["not_confirmed"] = wrong
        out["reason"] = (
            f"Connect accepted the assignment but {len(wrong)} work area(s) read back with another username "
            "(or none); check them in Connect."
        )
    return out
