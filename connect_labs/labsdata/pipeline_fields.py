"""Add the fields a suggestion names to a workflow's pipeline, on the person's own click.

``stored_indicators.suggestion`` finds the few fields that, copied from the workflow's entity
pipeline into its visit-level one, let more indicators be read from stored rows. The pipeline
belongs to the people whose program or opportunity it is, so this happens only from the page, in
their session, after a confirmation that names the pipeline and the fields. No agent tool and no
page action reaches it. Connect decides whether they may write the record.

A field is copied word for word from the workflow's own other pipeline, never written here, and
only a field that suggestion could offer: anything else is refused. One already there is left alone.
"""

from __future__ import annotations

import copy
import logging

from connect_labs.audit_trail.models import Action
from connect_labs.audit_trail.service import record
from connect_labs.labs.integrations.connect.api_client import LabsAPIError

from . import engine, stored_indicators

logger = logging.getLogger(__name__)

_CANNOT_EDIT = (
    "You can't change this pipeline from your account. Ask someone who manages the program or "
    "opportunity it belongs to."
)


def _open(token: str, user, home: dict):
    from connect_labs.workflow.data_access import PipelineDataAccess

    return PipelineDataAccess(user=user, access_token=token, **home)


def add(caller, space, token: str, pipeline_id: int, names: list[str]) -> dict:
    """Copy ``names`` into pipeline ``pipeline_id``. ``QueryError`` (its message is for the
    person) when they are not a suggestion for it, or Connect refuses the write."""
    selection = space.selection
    src = stored_indicators.sources(getattr(selection, "semantic", None), selection.relations)
    names = [str(n) for n in names or []]
    if src is None or src.visit is None or src.visit.pipeline_id != pipeline_id or not src.visit.home:
        raise engine.QueryError(
            "not_offered", "This pipeline has no suggested fields. Reload the page to see what does."
        )
    if not names or len(set(names)) != len(names) or len(names) > stored_indicators.MOST_FIELDS:
        raise engine.QueryError("not_offered", "Those fields are not a suggestion for this pipeline.")
    if not set(names) <= stored_indicators.suggestible(src) | set(src.visit.field_names):
        raise engine.QueryError("not_offered", "Those fields are not a suggestion for this pipeline any more.")
    try:
        access = _open(token, caller.user, dict([src.entity_home or src.visit.home]))
        try:
            source = access.get_definition(int((stored_indicators.entity_pipeline(src) or {})["id"]))
        finally:
            access.close()
        access = _open(token, caller.user, dict([src.visit.home]))
        try:
            target = access.get_definition(pipeline_id)
            if source is None or target is None:
                raise engine.QueryError("not_editable", _CANNOT_EDIT)
            schema = copy.deepcopy(target.schema)
            held = {f.get("name") for f in schema.get("fields") or []}
            offered = {f.get("name"): f for f in (source.schema or {}).get("fields") or []}
            new = [copy.deepcopy(offered[n]) for n in names if n not in held and n in offered]
            if [n for n in names if n not in held and n not in offered]:
                raise engine.QueryError(
                    "not_offered", "Those fields are not in the workflow's other pipeline any more."
                )
            if new:
                schema["fields"] = [*(schema.get("fields") or []), *new]
                access.update_definition(pipeline_id, schema=schema)
        finally:
            access.close()
    except LabsAPIError as e:
        logger.info("labsdata: pipeline %s was not changed (%s)", pipeline_id, e.status_code)
        if e.status_code in (401, 403, 404):
            raise engine.QueryError("not_editable", _CANNOT_EDIT) from e
        raise engine.QueryError("not_saved", "Connect did not save the change. Try again in a minute.") from e
    if new:
        record(
            Action.UPDATE,
            resource_type="pipeline_definition",
            resource_id=pipeline_id,
            opportunity_id=selection.opportunities[0].id,
            metadata={"added_fields": [f["name"] for f in new], "copied_from": source.id, "via": "labsdata"},
            user=caller.user,
        )
    return {"pipeline": {"id": pipeline_id, "name": target.name}, "added": [f["name"] for f in new]}
