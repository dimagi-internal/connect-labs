"""
Open Chat Studio participant data for one chatbot, read live as the person who
authorized the pipeline.

A bot that saves what it collects with OCS's ``update-user-data`` tool keeps it in
*participant data*, keyed by (participant, chatbot). ``GET /api/participants?chatbot=``
returns it for one bot in a few paged calls. Each row this source yields has the
shape of a row of OCS's Participants export, read from Drive (``gdrive_fetcher``):
``form_json.row`` = ``{"identifier": ..., "data.q1": ..., ...}`` and ``form_json.file``
naming the live read, so a report that reads the export reads this unchanged.
OCS keeps only each participant's LATEST data for a bot: a later round overwrites an
earlier one.

Whose access
------------
OCS checks who is asking, and a team's bots are visible only to its members. So the
source reads with ONE person's OCS login, stored server-side (``UserOCSToken``,
refreshed headless), and that person is named by a stamp the server signs when they
save the pipeline (``authorize_ocs_participants_source``), the way a Drive source is
stamped. The stamp is an HMAC, keyed by SECRET_KEY with its own prefix, over the
chatbot, the program, the person and the pipeline id, so it cannot be copied to
another pipeline, another program or another chatbot, and nobody can name someone
else's login: only the person saving is ever stamped. Saving needs a Dimagi staff
member with a connected OCS login.

Program scope only
------------------
A stamp names a PROGRAM (a bot's participants are the program's, not one
opportunity's). The source is read once for the program and cached under the
program's key (``gdrive_fetcher.program_cache_scope``), like a program-scoped Drive
source, and every read -- fresh or cached -- passes the same gate: a valid stamp for
this pipeline and program AND a reader who is a member of the organization that owns
the program (``gdrive_fetcher._caller_owns_program``). The rows are read with the
authorizer's login, so the gate is what limits who sees them.

If the authorizer leaves the OCS team or disconnects OCS in Labs, reads fail with a
message naming who must reconnect; anyone allowed can re-authorize by saving the
pipeline with their own connected login.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import UTC, datetime

from django.conf import settings

from connect_labs.labs.analysis.backends.sql.gdrive_fetcher import GDriveSourceError
from connect_labs.labs.analysis.config import DataSourceConfig

logger = logging.getLogger(__name__)

SOURCE_TYPE = "ocs_participants"
#: Pages of participants read at most (OCS pages hold 100): a bound, so a filter OCS
#: ignored cannot walk a whole team.
MAX_PAGES = 50
_CONNECT_PATH = "/labs/ocs/initiate/"


class OCSParticipantsSourceError(GDriveSourceError):
    """An ocs_participants source that cannot be read or saved: unauthorized, or its
    login is gone. A ``GDriveSourceError`` so every gate that turns a stamped source's
    refusal into a 403 handles it too; the message names Open Chat Studio."""

    PREFIX = "Open Chat Studio source: "


# --------------------------------------------------------------------------- the stamp


def _signature(experiment_id: str, program_id: int, authorized_by: str, user_id: int, pipeline_id) -> str:
    payload = json.dumps(
        {
            "experiment_id": experiment_id or "",
            "program_id": int(program_id),
            "authorized_by": authorized_by,
            "authorized_user_id": int(user_id),
            # Bound to ONE pipeline: a stamp copied into another (any member can read one)
            # does not verify there.
            "pipeline_id": int(pipeline_id) if pipeline_id is not None else None,
        },
        sort_keys=True,
    )
    key = hashlib.sha256(f"labs-ocs-participants-source:{settings.SECRET_KEY}".encode()).digest()
    return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()


def authorize_ocs_participants_source(source: dict, user, pipeline_id, *, program_id: int) -> dict:
    """Return ``source`` stamped to read as ``user`` for ``pipeline_id`` in ``program_id``.

    Refused unless ``user`` is Dimagi staff with a connected OCS login.
    """
    from connect_labs.labs.models import UserOCSToken
    from connect_labs.utils.dimagi_user import is_dimagi_user

    if program_id is None:
        raise OCSParticipantsSourceError(
            "an Open Chat Studio participants source belongs to a program: save it as a program-owned pipeline."
        )
    if not is_dimagi_user(user):
        raise OCSParticipantsSourceError(
            "only Dimagi staff can point a pipeline at Open Chat Studio participant data: it is read with "
            "the saver's own OCS login."
        )
    if not UserOCSToken.objects.filter(user=user).exists():
        raise OCSParticipantsSourceError(
            f"connect your Open Chat Studio login to Labs first ({_CONNECT_PATH}), then save again: "
            "the source reads with it."
        )
    by = getattr(user, "email", "") or getattr(user, "username", "")
    clean = {k: v for k, v in source.items() if k != "authorization"}
    clean["authorization"] = {
        "program_id": int(program_id),
        "authorized_by": by,
        "authorized_user_id": int(user.pk),
        "pipeline_id": pipeline_id,
        "signature": _signature(clean.get("experiment_id") or "", program_id, by, user.pk, pipeline_id),
    }
    return clean


def _stamp_is_valid(source: dict, pipeline_id, program_id) -> bool:
    try:
        verify_ocs_participants_authorization(
            DataSourceConfig(
                type=SOURCE_TYPE,
                experiment_id=source.get("experiment_id") or "",
                authorization=source.get("authorization") or {},
            ),
            pipeline_id,
            program_id=program_id,
        )
        return True
    except (GDriveSourceError, ValueError):
        return False


def authorize_schema_ocs_participants_source(
    schema: dict,
    opportunity_id,
    user,
    previous_schema: dict | None = None,
    force: bool = False,
    *,
    pipeline_id=None,
    program_id=None,
) -> dict:
    """Settle a schema's ocs_participants stamp before it is saved (the same rules as a
    Drive source's, ``authorize_schema_drive_source``):

    - a stamp that still verifies for this pipeline and program: kept;
    - the same chatbot as the stored schema: its stamp carried over when it verifies,
      otherwise not created -- re-saving to edit a field does not move the login;
    - a new or changed chatbot, or ``force``: stamped as the person saving.
    """
    source = schema.get("data_source") or {}
    DataSourceConfig(**{k: v for k, v in source.items() if k in DataSourceConfig.__dataclass_fields__})
    if opportunity_id is not None:
        raise OCSParticipantsSourceError(
            "an Open Chat Studio participants source belongs to a program: save it as a program-owned pipeline."
        )
    if program_id is None:
        raise OCSParticipantsSourceError("an Open Chat Studio participants source needs a program.")
    if not force and _stamp_is_valid(source, pipeline_id, program_id):
        return schema
    previous = (previous_schema or {}).get("data_source") if isinstance(previous_schema, dict) else None
    if (
        not force
        and isinstance(previous, dict)
        and previous.get("type") == SOURCE_TYPE
        and previous.get("experiment_id") == source.get("experiment_id")
    ):
        if _stamp_is_valid(previous, pipeline_id, program_id):
            return {**schema, "data_source": {**source, "authorization": previous["authorization"]}}
        return schema
    return {
        **schema,
        "data_source": authorize_ocs_participants_source(source, user, pipeline_id, program_id=program_id),
    }


def ocs_participants_program_id(data_source) -> int | None:
    """The program an ocs_participants stamp NAMES, else None. A routing hint (which
    gate, which cache scope); every read verifies the stamp for exactly this program."""
    if data_source is None or getattr(data_source, "type", None) != SOURCE_TYPE:
        return None
    auth = getattr(data_source, "authorization", None)
    if not isinstance(auth, dict) or auth.get("program_id") is None:
        return None
    try:
        return int(auth["program_id"])
    except (TypeError, ValueError):
        return None


def verify_ocs_participants_authorization(data_source, pipeline_id, *, program_id) -> dict:
    """The stamp, if it is valid for this pipeline and program; else OCSParticipantsSourceError."""
    auth = data_source.authorization if isinstance(data_source.authorization, dict) else {}
    sig, by, user_id = auth.get("signature"), auth.get("authorized_by", ""), auth.get("authorized_user_id")
    if not isinstance(sig, str) or not sig or not isinstance(by, str) or not isinstance(user_id, int):
        raise OCSParticipantsSourceError(
            "this source has not been authorized. A Dimagi staff member with a connected Open Chat Studio "
            "login must save the pipeline to authorize it."
        )
    if program_id is None or auth.get("program_id") != int(program_id):
        raise OCSParticipantsSourceError(f"this source is not authorized for program {program_id}.")
    expected = _signature(data_source.experiment_id, program_id, by, user_id, pipeline_id)
    if not hmac.compare_digest(sig.encode(), expected.encode()):
        raise OCSParticipantsSourceError(
            "this source is not authorized for this pipeline, or it was changed after it was authorized. "
            "Save the pipeline again to authorize it."
        )
    return auth


def check_ocs_participants_access(data_source, request=None, access_token=None, pipeline_id=None) -> None:
    """The gate every read passes, cached or fresh: a valid stamp for this pipeline and
    program AND a reader in the organization that owns the program."""
    from connect_labs.labs.analysis.backends.sql.gdrive_fetcher import _caller_owns_program

    program_id = ocs_participants_program_id(data_source)
    if program_id is None:
        raise OCSParticipantsSourceError(
            "this source has not been authorized. A Dimagi staff member with a connected Open Chat Studio "
            "login must save the pipeline to authorize it."
        )
    verify_ocs_participants_authorization(data_source, pipeline_id, program_id=program_id)
    owns = _caller_owns_program(request, access_token, program_id)
    if owns is None:
        raise OCSParticipantsSourceError(
            f"cannot confirm who is reading it or which organization manages program {program_id}, "
            "so it is not read. Sign in and retry.",
            refused_viewer=True,
        )
    if not owns:
        raise OCSParticipantsSourceError(
            f"only members of the organization that manages program {program_id} can read this source.",
            refused_viewer=True,
        )


# --------------------------------------------------------------------------- the read


def _row(identifier: str, answers: dict) -> dict:
    """One participant as a Participants-export row: identifier + data.<key> cells."""
    row = {"identifier": identifier}
    for key, value in answers.items():
        row[f"data.{key}"] = value
    return row


def _visit_dict(row: dict, index: int, read_at: str) -> dict:
    """Shaped like ``gdrive_fetcher.normalize_row_to_visit_dict``'s rows."""
    return {
        "id": f"ocs-live:{index}",
        "opportunity_id": 0,
        "username": row["identifier"],
        "visit_date": None,
        "status": "approved",
        "entity_id": "",
        "entity_name": "",
        "deliver_unit": "",
        "deliver_unit_id": None,
        "location": "",
        "flagged": False,
        "flag_reason": "",
        "reason": "",
        "form_json": {"row": row, "file": {"id": "ocs-live", "name": "ocs-participants-live", "modified": read_at}},
        "completed_work": "",
        "status_modified_date": None,
        "review_status": "",
        "review_created_on": None,
        "justification": "",
        "date_created": read_at,
        "completed_work_id": None,
        "images": [],
    }


def participants_to_visit_dicts(results: list[dict], experiment_id: str, read_at: str) -> list[dict]:
    """One visit dict per participant with data for this chatbot; others are skipped.

    The ``chatbot`` filter already narrows each participant's ``data`` list, but a
    participant who talked to several bots is matched on this one's id explicitly
    (an entry with no chatbot_id is taken as this bot's: the filter returned it).
    """
    out = []
    for participant in results:
        identifier = str(participant.get("identifier") or "").strip()
        if not identifier:
            continue
        entry = next(
            (
                e
                for e in participant.get("data") or []
                if isinstance(e, dict) and str(e.get("chatbot_id") or "") in (experiment_id, "")
            ),
            None,
        )
        if entry is None or not isinstance(entry.get("data"), dict):
            continue
        out.append(_visit_dict(_row(identifier, entry["data"]), len(out), read_at))
    return out


def fetch_ocs_participants_as_visit_dicts(data_source, pipeline_id=None) -> list[dict]:
    """Every participant's data for the source's chatbot, read with the stamped login."""
    import httpx

    from connect_labs.labs.integrations.ocs.ocs_tokens import OCSTokenError, get_valid_ocs_access_token
    from connect_labs.users.models import User

    program_id = ocs_participants_program_id(data_source)
    if program_id is None:
        raise OCSParticipantsSourceError("this source has not been authorized for a program.")
    auth = verify_ocs_participants_authorization(data_source, pipeline_id, program_id=program_id)
    who = auth["authorized_by"]
    user = User.objects.filter(pk=auth["authorized_user_id"]).first()
    if user is None:
        raise OCSParticipantsSourceError(
            f"the person who authorized it ({who}) is no longer a Labs user. Save the pipeline again to "
            "authorize it with your own Open Chat Studio login."
        )
    try:
        token = get_valid_ocs_access_token(user)
    except OCSTokenError:
        # The token error's own text is not passed on: it is about the login, not for every reader.
        logger.info("OCS login for pipeline %s's authorizer is unusable", pipeline_id, exc_info=True)
        raise OCSParticipantsSourceError(
            f"{who} must reconnect Open Chat Studio in Labs ({_CONNECT_PATH}); until then this source cannot "
            "be read. Anyone allowed can instead save the pipeline with their own connected login."
        ) from None

    base = getattr(settings, "OCS_URL", "https://www.openchatstudio.com").rstrip("/")
    url, params = f"{base}/api/participants", {"chatbot": data_source.experiment_id}
    results: list[dict] = []
    with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=30.0) as client:
        for page in range(1, MAX_PAGES + 1):
            try:
                response = client.get(url, params=params)
            except httpx.HTTPError as e:
                raise OCSParticipantsSourceError(f"could not reach Open Chat Studio ({type(e).__name__}).") from None
            if response.status_code in (401, 403):
                raise OCSParticipantsSourceError(
                    f"Open Chat Studio refused {who}'s login for this chatbot (HTTP {response.status_code}). "
                    f"They may have left its team, or must reconnect at {_CONNECT_PATH}."
                )
            if response.status_code >= 400:
                raise OCSParticipantsSourceError(
                    f"Open Chat Studio answered HTTP {response.status_code} for page {page}."
                )
            data = response.json()
            results.extend(data.get("results") or [])
            nxt = data.get("next")
            if not nxt:
                break
            # The cursor arrives as a full URL: follow it verbatim (rebuilding the query drops it).
            url, params = nxt, None
        else:
            raise OCSParticipantsSourceError(
                f"more than {MAX_PAGES} pages of participants: stopped, so a filter OCS ignored cannot walk "
                "a whole team."
            )
    read_at = datetime.now(UTC).isoformat()
    return participants_to_visit_dicts(results, data_source.experiment_id, read_at)
