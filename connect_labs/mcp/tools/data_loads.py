"""``data_loads_list`` and ``data_load_run``: labs' reference-data loads, for an agent, as a person.

The loads (admin boundaries, Nigeria's ward populations, the targeting indicators) are named
in ``labs/data_loads/registry.py`` with a JSON schema for each one's parameters; nothing else
can run. ``data_load_run`` runs one as a long-running job (``mcp/jobs.py``) on a machine of
its own when that is on (``job_runner="standalone"``: a full indicator rebuild is hours),
as the calling person, and returns a job id to follow with ``job_status``.

Who: Labs Admin -- the ``"admin"`` feature, the gate the Labs Admin pages (where boundaries
are loaded by hand, ``admin_boundaries/views.py``) and the ``ops_*`` tools use, which resolves
to Dimagi sign-ins only. Checked in the request (``precheck``, so a refused call is never
queued) and again when the job starts. Full tokens only: in none of ``token_scopes``'
restricted sets and in no canopy scope.

Audit: the call's ``MCPAuditLog`` row (who, ``name`` and ``params`` in full -- it is a write)
when it is accepted or refused, and an ``AuditEvent`` (``resource_type="data_load"``,
``resource_id=<name>``) when the load ends, carrying its parameters, the job id and how it
ended (``registry.recording``). ``data_loads_list`` shows each load's last such event.

This replaces dispatching ``run-labs-command.yml``, which runs ``manage.py <free text>``
as nobody in particular with the app's database login and every secret.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from connect_labs.labs.data_loads import DataLoadError, InvalidParams, registry
from connect_labs.utils.feature_access import user_has_feature_access

from ..tool_registry import MCPToolError, register

logger = logging.getLogger(__name__)

#: The Labs Admin feature key (``labs.view_mixins.AdminRequiredMixin``, ``ops.access.OPS_FEATURE``).
ADMIN_FEATURE = "admin"


def _require_admin(user) -> None:
    if (
        user is None
        or not getattr(user, "is_authenticated", False)
        or not user_has_feature_access(user, ADMIN_FEATURE)
    ):
        raise MCPToolError(
            "PERMISSION_DENIED",
            "Data loads are for Labs Admin (Dimagi staff), the people the Labs Admin pages are for: they "
            "replace reference data every labs page reads.",
        )


def _validated(name, params) -> dict:
    try:
        return registry.validate(name, params)
    except registry.UnknownLoad as e:
        raise MCPToolError("NOT_FOUND", str(e), {"loads": sorted(registry.loads())}) from e
    except InvalidParams as e:
        raise MCPToolError(
            "INVALID_SCHEMA",
            str(e),
            {"parameters": registry.loads()[name].schema if name in registry.loads() else None},
        ) from e


def _precheck(user, arguments: dict) -> None:
    """In the request, before the job is queued: who may, and whether the load and its parameters exist."""
    _require_admin(user)
    _validated(arguments.get("name"), arguments.get("params"))


@register(
    name="data_loads_list",
    description=(
        "Labs Admin (Dimagi staff) only. The reference-data loads labs can run (admin boundaries from "
        "geoBoundaries, GeoPoDe, GRID3 and OCHA COD-AB; Nigeria's ward populations; the targeting "
        "indicators), each with the JSON schema of its parameters and its last run (when, who, how it "
        "ended, its parameters and job id). Run one with data_load_run."
    ),
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
)
def data_loads_list(user) -> dict[str, Any]:
    _require_admin(user)
    last = registry.last_runs()
    return {
        "loads": [
            {
                "name": entry.name,
                "description": entry.description,
                "parameters": entry.schema,
                "heavy": entry.heavy,
                "last_run": last.get(entry.name),
            }
            for entry in registry.loads().values()
        ],
        "run_with": "data_load_run",
        "poll_with": "job_status",
    }


@register(
    name="data_load_run",
    description=(
        "Labs Admin (Dimagi staff) only. Run one registered reference-data load (data_loads_list names them "
        "and their parameters) as a background job, as you. `name` is the load; `params` its parameters, "
        "checked against its schema before anything is queued (an unknown load or parameter is refused). "
        "Returns a job_id to follow with job_status (progress, then the load's summary); job_cancel stops it. "
        "Every load is idempotent, and dry_run (where offered) reports without writing. A load replaces data "
        "every labs page reads: prefer a dry run first, and narrow heavy loads to the countries you need."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "The load, e.g. load_hdx_cod (see data_loads_list)."},
            "params": {
                "type": "object",
                "description": "The load's parameters, per its schema in data_loads_list. Omit for none.",
            },
        },
        "required": ["name"],
        "additionalProperties": False,
    },
    is_write=True,
    long_running=True,
    job_runner="standalone",
    wants_progress=True,
    precheck=_precheck,
)
def data_load_run(user, name: str, params: dict | None = None, progress=None) -> dict[str, Any]:
    _require_admin(user)  # again, on the worker: access can change while a job waits
    clean = _validated(name, params)
    lines = {"n": 0}
    main = threading.current_thread()

    def log(message: str) -> None:
        lines["n"] += 1
        logger.info("data load %s: %s", name, message)
        # Loads fan work out to thread pools; the job's progress is written from this thread only.
        if progress is not None and threading.current_thread() is main:
            progress(lines["n"], None, str(message)[:300])

    try:
        result = registry.run(name, clean, log=log)
    except InvalidParams as e:
        raise MCPToolError("INVALID_SCHEMA", str(e)) from e
    except DataLoadError as e:
        raise MCPToolError("UPSTREAM_ERROR", str(e)) from e
    return {"load": name, "params": clean, "result": result}
