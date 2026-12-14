"""The named loads: the only reference-data loads anything outside a shell may run.

Each entry is a name, the function that does the work, and a JSON schema for its
parameters (types, allowed values, required and optional). :func:`validate` refuses a
name that is not here and any parameter the schema does not allow -- there is no
free-text argument and no passthrough of argv -- and :func:`run` runs the function only
with what survived, recording the run in the audit trail (:func:`recording`).

The names are the management commands' names, so a person who knows
``manage.py load_hdx_cod NER cod-ab-ner`` recognises ``load_hdx_cod`` with
``{"iso_code": "NER", "dataset": "cod-ab-ner"}``. A command option that names a file on
the server (``--manifest``, ``--path``) is deliberately not a parameter here.

Adding a load: write it as a function in its app's ``loads.py`` (explicit parameters,
a ``log`` callback, a JSON-safe summary back, safe to run again from the start), make the
command a wrapper over it, and add an entry to :func:`loads` below.
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from . import DataLoadError, InvalidParams, Log, null_log

#: What an audit event for a load is filed under (``AuditEvent.resource_type``); the load's
#: name is its ``resource_id``.
AUDIT_RESOURCE_TYPE = "data_load"

ISO3 = {"type": "string", "pattern": "^[A-Z]{3}$", "description": "ISO 3166-1 alpha-3, upper case, e.g. NGA"}
DRY_RUN = {"type": "boolean", "default": False, "description": "Report what would be loaded; write nothing."}


def _iso_list(enum: list[str] | None = None, *, max_items: int = 60) -> dict:
    items = {"type": "string", "enum": sorted(enum)} if enum is not None else ISO3
    return {"type": "array", "items": items, "minItems": 1, "maxItems": max_items, "uniqueItems": True}


def _levels(allowed: list[int]) -> dict:
    return {"type": "array", "items": {"type": "integer", "enum": allowed}, "minItems": 1, "uniqueItems": True}


def _exactly_one(a: str, b: str) -> Callable[[dict], None]:
    def check(params: dict) -> None:
        if bool(params.get(a)) == bool(params.get(b)):
            raise InvalidParams(f"give {a} or {b}, not both and not neither")

    return check


@dataclass(frozen=True)
class DataLoad:
    name: str
    description: str
    #: The function, imported on first use: ``"connect_labs.labs.x.loads:fn"``.
    target: str
    #: JSON schema ``properties``; ``additionalProperties`` is always false.
    properties: dict
    required: tuple[str, ...] = ()
    #: A check the schema cannot say (one of two parameters, say); raises InvalidParams.
    check: Callable[[dict], None] | None = None
    #: Hours rather than minutes at full width; said in the listing so a caller narrows it.
    heavy: bool = False

    @property
    def schema(self) -> dict:
        schema = {"type": "object", "properties": self.properties, "additionalProperties": False}
        if self.required:
            schema["required"] = list(self.required)
        return schema

    def function(self) -> Callable[..., dict]:
        module, _, attr = self.target.partition(":")
        return getattr(__import__(module, fromlist=[attr]), attr)


@functools.cache
def loads() -> dict[str, DataLoad]:
    """Every registered load by name. Built on first use: the schemas read the apps' own lists."""
    from connect_labs.labs.admin_boundaries import grid3
    from connect_labs.labs.admin_boundaries.loads import HDX_LEVELS, geopode_manifest
    from connect_labs.labs.admin_boundaries.models import AdminBoundary
    from connect_labs.labs.indicators import stages
    from connect_labs.labs.indicators.africa import SCOPE_CODES

    other_sources = sorted(s.value for s in AdminBoundary.Source if s != AdminBoundary.Source.HDX)
    entries = [
        DataLoad(
            name="load_boundaries",
            description=(
                "geoBoundaries (CC BY 4.0) admin boundaries for the named countries at the named levels "
                "(default 0, 1, 2). clear retires the countries' geoBoundaries rows first (kept as history)."
            ),
            target="connect_labs.labs.admin_boundaries.loads:load_geoboundaries",
            properties={
                "iso_codes": _iso_list(),
                "levels": _levels([0, 1, 2, 3, 4, 5]),
                "clear": {"type": "boolean", "default": False},
                "dry_run": DRY_RUN,
            },
            required=("iso_codes",),
        ),
        DataLoad(
            name="load_geopode_from_drive",
            description=(
                "GeoPoDe boundaries for the named countries (or all_countries), from the ZIPs the checked-in "
                "manifest names in the shared Drive folder. clear (default true) replaces the country's "
                "GeoPoDe rows; false appends."
            ),
            target="connect_labs.labs.admin_boundaries.loads:load_geopode_from_drive",
            properties={
                "iso_codes": _iso_list(list(geopode_manifest())),
                "all_countries": {"type": "boolean", "default": False},
                "clear": {"type": "boolean", "default": True},
                "dry_run": DRY_RUN,
            },
            check=_exactly_one("iso_codes", "all_countries"),
        ),
        DataLoad(
            name="load_grid3",
            description=(
                "GRID3 boundary layers (e.g. nga-wards, Nigeria's operational wards) at their latest release; "
                "earlier releases kept as history. Name datasets or all_datasets. After a level 3, the "
                "parents are linked by link_level3_parents (not a registered load)."
            ),
            target="connect_labs.labs.admin_boundaries.loads:load_grid3",
            properties={
                "datasets": {
                    "type": "array",
                    "items": {"type": "string", "enum": list(grid3.DATASETS)},
                    "minItems": 1,
                    "uniqueItems": True,
                },
                "all_datasets": {"type": "boolean", "default": False},
                "dry_run": DRY_RUN,
            },
            check=_exactly_one("datasets", "all_datasets"),
        ),
        DataLoad(
            name="load_ward_populations",
            description=(
                "Per-ward populations (WorldPop, Meta, GRID3 v3, GeoPoDe; total and under-5) from the bundled "
                "fixture onto Nigeria's GeoPoDe and GRID3 ward rows."
            ),
            target="connect_labs.labs.admin_boundaries.loads:load_ward_populations",
            properties={"dry_run": DRY_RUN},
        ),
        DataLoad(
            name="load_hdx_cod",
            description=(
                "An OCHA COD-AB dataset from HDX as the 'hdx' boundary source, as a new release (the layer it "
                "replaces kept as history). only_levels reads just those levels; supersede_source retires "
                "another source's layer at the loaded levels, so the country keeps one layer per level."
            ),
            target="connect_labs.labs.admin_boundaries.loads:load_hdx_cod",
            properties={
                "iso_code": ISO3,
                "dataset": {
                    "type": "string",
                    "pattern": "^cod-ab-[a-z0-9]+(-[a-z0-9]+)*$",
                    "maxLength": 60,
                    "description": "The HDX dataset id, e.g. cod-ab-ner.",
                },
                "only_levels": _levels(list(HDX_LEVELS)),
                "supersede_source": {"type": "string", "enum": other_sources},
                "dry_run": DRY_RUN,
            },
            required=("iso_code", "dataset"),
        ),
        DataLoad(
            name="load_africa_boundaries",
            description=(
                "ADM0 and ADM1 from geoBoundaries for the targeting analysis: all of Africa, or the named "
                "countries (the few beyond Africa load only when named). adm2 adds ADM2 where IGME publishes "
                "district mortality; missing_only skips countries that have ADM1."
            ),
            target="connect_labs.labs.indicators.loads:load_africa_boundaries",
            properties={
                "iso_codes": _iso_list(list(SCOPE_CODES)),
                "clear": {"type": "boolean", "default": False},
                "adm2": {"type": "boolean", "default": False},
                "missing_only": {"type": "boolean", "default": False},
            },
            heavy=True,
        ),
        DataLoad(
            name="load_indicators",
            description=(
                "The targeting indicators from their sources: one stage, or every stage in dependency order "
                "(stages: " + ", ".join(f"{s.name}{' (heavy)' if s.heavy else ''}" for s in stages.STAGES) + "), "
                "for all of Africa or the named countries. levels, workers, limit, missing_only and source "
                "narrow the population and raster stages; measure narrows mortality to one national series."
            ),
            target="connect_labs.labs.indicators.loads:load_indicators",
            properties={
                "iso_codes": _iso_list(list(SCOPE_CODES)),
                "stage": {"type": "string", "enum": list(stages.NAMES)},
                "workers": {"type": "integer", "minimum": 1, "maximum": 16},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100_000},
                "missing_only": {"type": "boolean", "default": False},
                "levels": _levels([0, 1, 2]),
                "source": {"type": "string", "enum": ["hapi", "worldpop"]},
                "measure": {"type": "string", "enum": ["u5mr", "imr", "nmr"]},
            },
            heavy=True,
        ),
    ]
    return {e.name: e for e in entries}


class UnknownLoad(InvalidParams):
    """A name that is not a registered load."""


def get(name: str) -> DataLoad:
    entry = loads().get(name) if isinstance(name, str) else None
    if entry is None:
        raise UnknownLoad(f"{name!r} is not a registered data load. Registered: {', '.join(sorted(loads()))}.")
    return entry


def validate(name: str, params: dict | None) -> dict:
    """The parameters as the load will get them, or InvalidParams saying what is wrong."""
    import jsonschema

    entry = get(name)
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise InvalidParams(f"params for {name} must be an object")
    try:
        jsonschema.validate(params, entry.schema)
    except jsonschema.ValidationError as e:
        where = ".".join(str(p) for p in e.absolute_path)
        raise InvalidParams(f"{name}: {where + ': ' if where else ''}{e.message}") from e
    if entry.check is not None:
        entry.check(params)
    return dict(params)


def run(name: str, params: dict | None, *, log: Log = null_log) -> dict:
    """Validate, then run the load and record it. Raises DataLoadError (InvalidParams included)."""
    entry = get(name)
    clean = validate(name, params)
    with recording(name, clean) as rec:
        result = entry.function()(**clean, log=log)
        if isinstance(result, dict) and result.get("refused"):
            raise DataLoadError(f"{name} refused to run: {result['refused']}")
        rec["result"] = result
    return result


def _job_id() -> str | None:
    """The long-running MCP job this runs in, from the audit context ``jobs._run`` opens."""
    from connect_labs.audit_trail.context import get_audit_context

    ctx = get_audit_context()
    request_id = getattr(ctx, "request_id", "") or ""
    return request_id.removeprefix("mcp-job:") if request_id.startswith("mcp-job:") else None


def _summary(result: Any, limit: int = 2000) -> Any:
    """The result, small enough for an audit row: whole if it is short, else its top-level counts."""
    import json

    text = json.dumps(result, default=str)
    if len(text) <= limit:
        return result
    if isinstance(result, dict):
        return {k: v for k, v in result.items() if isinstance(v, int | float | bool | str) and len(str(v)) < 200}
    return text[:limit]


@contextmanager
def recording(name: str, params: dict):
    """Write the audit event for one run of a load: who, which load, with what, in which job, and how it ended.

    Attributed by the audit context the caller is in -- the person, for an MCP job (whose
    request id names the job). One event when the run ends, success or failure; the error
    propagates. ``recording`` never raises on its own account: the audit write is
    best-effort, like every other (``audit_trail.service.record``).
    """
    from connect_labs.audit_trail import service
    from connect_labs.audit_trail.models import Action, Outcome

    started = time.monotonic()
    state: dict = {}
    metadata: dict = {"params": params, "job_id": _job_id(), "dry_run": bool(params.get("dry_run"))}
    try:
        yield state
    except BaseException as e:
        metadata.update(error=f"{type(e).__name__}: {e}"[:1000], seconds=round(time.monotonic() - started, 1))
        service.record(
            Action.UPDATE,
            resource_type=AUDIT_RESOURCE_TYPE,
            resource_id=name,
            outcome=Outcome.FAILURE,
            metadata=metadata,
        )
        raise
    metadata.update(seconds=round(time.monotonic() - started, 1), summary=_summary(state.get("result")))
    service.record(Action.UPDATE, resource_type=AUDIT_RESOURCE_TYPE, resource_id=name, metadata=metadata)


def last_runs() -> dict[str, dict]:
    """Each load's most recent recorded run (MCP or command), from the audit trail."""
    from connect_labs.audit_trail.models import AuditEvent

    out: dict[str, dict] = {}
    for name in loads():
        event = (
            AuditEvent.objects.filter(resource_type=AUDIT_RESOURCE_TYPE, resource_id=name)
            .order_by("-occurred_at")
            .first()
        )
        if event is None:
            continue
        meta = event.metadata or {}
        out[name] = {
            "at": event.occurred_at.isoformat(),
            "by": event.username or None,
            "source": event.source,
            "outcome": event.outcome,
            "params": meta.get("params"),
            "job_id": meta.get("job_id"),
            "dry_run": meta.get("dry_run"),
            **({"error": meta["error"]} if meta.get("error") else {}),
        }
    return out
