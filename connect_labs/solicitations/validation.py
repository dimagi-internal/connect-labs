"""Canonical schema validation for solicitation payloads.

Single source of truth for the shape of a solicitation record's ``data``
dict. Every write path (UI form view, HTTP API, MCP tool) ultimately flows
through :class:`SolicitationsDataAccess` (create and update), which calls
:func:`validate_solicitation_payload`. Nested-shape checks (``questions[]``,
``evaluation_criteria[]``) are enforced here because the Django form
delegates those fields to client-side JS, leaving API-only callers
unprotected against drift — exactly the gap ACE drifted through when it
shipped ``overview``/``response_window_days``/``rubric`` instead of the
canonical names.

The validator raises Django's :class:`ValidationError` so the existing form
machinery surfaces messages naturally; HTTP/MCP callers map the same
exception to their own protocol envelopes (HTTP 400 with ``message_dict``,
MCP ``INVALID_SCHEMA``).
"""

from __future__ import annotations

from datetime import date

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

# =========================================================================
# Canonical enums — imported by forms.py for the UI ChoiceFields so the
# validator and the form stay in lockstep automatically.
# =========================================================================

SOLICITATION_TYPE_CHOICES: tuple[tuple[str, str], ...] = (
    ("eoi", "Expression of Interest"),
    ("rfp", "Request for Proposal"),
)
STATUS_CHOICES: tuple[tuple[str, str], ...] = (
    ("draft", "Draft"),
    ("active", "Active"),
    ("closed", "Closed"),
    ("awarded", "Awarded"),
)
QUESTION_TYPES: tuple[str, ...] = ("text", "textarea", "number", "multiple_choice", "checkboxes")
# Answered by picking from ``options``: one (multiple_choice) or any number (checkboxes).
CHOICE_TYPES: tuple[str, ...] = ("multiple_choice", "checkboxes")
# How a multiple_choice question is drawn; a dropdown when unset.
CHOICE_DISPLAYS: tuple[str, ...] = ("radio", "dropdown")

VALID_SOLICITATION_TYPES: frozenset[str] = frozenset(c[0] for c in SOLICITATION_TYPE_CHOICES)
VALID_STATUSES: frozenset[str] = frozenset(c[0] for c in STATUS_CHOICES)

# Allowed top-level keys persisted into LabsRecord.data. Anything outside
# this set is drift — reject loudly. ``is_public`` lives on the LabsRecord
# envelope, not in data, but callers commonly pass it alongside data and
# the data-access layer strips it before calling the validator; we tolerate
# it here so a stray ``is_public`` in a test payload doesn't false-positive.
ALLOWED_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "description",
        "scope_of_work",
        "solicitation_type",
        "status",
        "application_deadline",
        "expected_start_date",
        "expected_end_date",
        "estimated_scale",
        "contact_email",
        "program_name",
        "connect_opportunity_id",
        "fund_id",
        "questions",
        "evaluation_criteria",
        "created_by",
        "plans",
        # Admin areas the work must be inside; never together with plans.
        "service_area_limits",
        "source_program_id",
        "source_group_id",
        "source_plan_ids",
        # Lock-before-publish: the rubric was reviewed and locked so the weighted
        # criteria are fixed before any firm responds.
        "criteria_locked",
        "criteria_locked_at",
        # ISO 4217 code the award is paid in; the award page shows it.
        "currency",
    }
)

REQUIRED_FIELDS: tuple[str, ...] = ("title", "description", "solicitation_type")

_QUESTION_FIELDS: frozenset[str] = frozenset(
    {"id", "text", "type", "required", "options", "framing", "display", "grid"}
)
# A grid ("rank these 1st, 2nd, 3rd") is stored the way a Google Form's arrives
# (`marketplace.form_structure`): one question per row, each carrying ``grid``.
# Consecutive rows sharing ``grid.id`` draw as one table (`answers.question_blocks`).
_GRID_FIELDS: frozenset[str] = frozenset({"id", "title", "help", "columns", "row", "one_per_column", "required"})
_CRITERION_FIELDS: frozenset[str] = frozenset(
    {"id", "name", "weight", "description", "scoring_guide", "linked_questions"}
)
_PLAN_FIELDS: frozenset[str] = frozenset(
    {"plan_id", "name", "region", "wards", "arms", "work_area_count", "household_count", "population", "boundaries"}
)
_BOUNDARY_FIELDS: frozenset[str] = frozenset({"name", "arm", "geometry"})


# =========================================================================
# Helpers
# =========================================================================


def _validate_iso_date(value, field_name: str) -> None:
    if value is None or value == "":
        return
    if not isinstance(value, str):
        raise ValidationError({field_name: "must be a YYYY-MM-DD string"})
    try:
        date.fromisoformat(value)
    except ValueError as e:
        raise ValidationError({field_name: f"must be YYYY-MM-DD ({e})"}) from e


def _validate_questions(questions) -> set[str]:
    """Validate questions[] shape and return the set of declared question IDs.

    IDs must be unique within a solicitation — responses are keyed by question
    ID, and duplicates silently overwrite each other in the response shape.
    """
    if not isinstance(questions, list):
        raise ValidationError({"questions": "must be a list"})
    seen_ids: set[str] = set()
    for i, q in enumerate(questions):
        prefix = f"questions[{i}]"
        if not isinstance(q, dict):
            raise ValidationError({prefix: "must be an object"})
        unknown = set(q.keys()) - _QUESTION_FIELDS
        if unknown:
            raise ValidationError({prefix: f"unknown keys {sorted(unknown)}"})

        q_id = q.get("id")
        if not isinstance(q_id, str) or not q_id:
            raise ValidationError({f"{prefix}.id": "must be a non-empty string"})
        if q_id in seen_ids:
            raise ValidationError({f"{prefix}.id": f"{q_id!r} duplicates an earlier question"})
        seen_ids.add(q_id)

        if not isinstance(q.get("text"), str) or not q["text"]:
            raise ValidationError({f"{prefix}.text": "must be a non-empty string"})

        q_type = q.get("type")
        if q_type not in QUESTION_TYPES:
            raise ValidationError({f"{prefix}.type": f"{q_type!r} must be one of {sorted(QUESTION_TYPES)}"})

        if "required" in q and not isinstance(q["required"], bool):
            raise ValidationError({f"{prefix}.required": "must be a boolean"})

        if "framing" in q and (not isinstance(q["framing"], str) or not q["framing"].strip()):
            # Optional, but if present must be non-empty — empty framing renders
            # an awkward "Why we're asking: " label with nothing after it.
            raise ValidationError({f"{prefix}.framing": "must be a non-empty string"})

        if q_type in CHOICE_TYPES:
            opts = q.get("options")
            if not isinstance(opts, list) or not opts:
                raise ValidationError({f"{prefix}.options": f"required and non-empty when type={q_type}"})
            if not all(isinstance(o, str) for o in opts):
                raise ValidationError({f"{prefix}.options": "must be strings"})

        if "display" in q and (q_type != "multiple_choice" or q["display"] not in CHOICE_DISPLAYS):
            raise ValidationError(
                {f"{prefix}.display": f"only for type=multiple_choice, one of {list(CHOICE_DISPLAYS)}"}
            )

        if "grid" in q:
            _validate_grid_row(q, prefix)

    _validate_grids(questions)
    return seen_ids


def _validate_grid_row(q: dict, prefix: str) -> None:
    """One row of a grid question: its ``grid`` says which table it belongs to.

    The row's options are the grid's columns. ``one_per_column`` (a ranking:
    only one row may be "1st choice") needs one pick per row, so it is for
    multiple_choice rows only.
    """
    grid = q["grid"]
    key = f"{prefix}.grid"
    if q.get("type") not in CHOICE_TYPES:
        raise ValidationError({key: f"only for type in {list(CHOICE_TYPES)}"})
    if not isinstance(grid, dict):
        raise ValidationError({key: "must be an object"})
    unknown = set(grid.keys()) - _GRID_FIELDS
    if unknown:
        raise ValidationError({key: f"unknown keys {sorted(unknown)}"})
    for name in ("id", "title", "row"):
        if not isinstance(grid.get(name), str) or not grid[name].strip():
            raise ValidationError({f"{key}.{name}": "must be a non-empty string"})
    if "help" in grid and not isinstance(grid["help"], str):
        raise ValidationError({f"{key}.help": "must be a string"})
    if grid.get("columns") != q.get("options"):
        raise ValidationError({f"{key}.columns": "must match the row's options"})
    if "one_per_column" in grid:
        if not isinstance(grid["one_per_column"], bool):
            raise ValidationError({f"{key}.one_per_column": "must be a boolean"})
        if grid["one_per_column"] and q.get("type") != "multiple_choice":
            raise ValidationError({f"{key}.one_per_column": "only for type=multiple_choice"})
    if "required" in grid:
        # A required ranking: every column must go to some row. The rows stay
        # optional -- with more rows than columns, not every row can be answered.
        if not isinstance(grid["required"], bool):
            raise ValidationError({f"{key}.required": "must be a boolean"})
        if grid["required"] and not grid.get("one_per_column"):
            raise ValidationError({f"{key}.required": "only with one_per_column; otherwise mark the rows required"})
        if grid["required"] and q.get("required"):
            raise ValidationError({f"{prefix}.required": "a required ranking's rows are optional (grid.required)"})


# What every row of one grid must agree on: they draw as one table.
_GRID_SHARED: tuple[str, ...] = ("title", "help", "columns", "one_per_column", "required")


def _validate_grids(questions: list[dict]) -> None:
    """A grid's rows sit together and agree on the table they make.

    `answers.question_blocks` draws consecutive rows as one table from the
    first row's settings, and the respond form checks one_per_column per grid;
    rows that disagree, or are split by another question, would draw one rule
    and enforce another.
    """
    first: dict[str, int] = {}
    previous = None
    for i, q in enumerate(questions):
        grid_id = (q.get("grid") or {}).get("id")
        if grid_id is None:
            previous = None
            continue
        if grid_id in first and previous != grid_id:
            raise ValidationError({f"questions[{i}].grid.id": f"{grid_id!r}'s rows must be consecutive"})
        first.setdefault(grid_id, i)
        lead = questions[first[grid_id]]["grid"]
        for name in _GRID_SHARED:
            if q["grid"].get(name) != lead.get(name):
                raise ValidationError({f"questions[{i}].grid.{name}": f"must match the first row of grid {grid_id!r}"})
        if q.get("type") != questions[first[grid_id]].get("type"):
            raise ValidationError({f"questions[{i}].type": f"must match the first row of grid {grid_id!r}"})
        previous = grid_id
    for grid_id, i in first.items():
        lead = questions[i]["grid"]
        rows = sum(1 for q in questions if (q.get("grid") or {}).get("id") == grid_id)
        if lead.get("required") and rows < len(lead.get("columns") or []):
            raise ValidationError(
                {f"questions[{i}].grid.required": f"grid {grid_id!r} has fewer rows than columns to fill"}
            )


def _validate_evaluation_criteria(criteria, question_ids: set[str]) -> None:
    """Validate evaluation_criteria[] shape.

    ``linked_questions`` must reference IDs in the questions[] list — dangling
    references silently break the reviewer UI.
    """
    if not isinstance(criteria, list):
        raise ValidationError({"evaluation_criteria": "must be a list"})
    seen_ids: set[str] = set()
    for i, c in enumerate(criteria):
        prefix = f"evaluation_criteria[{i}]"
        if not isinstance(c, dict):
            raise ValidationError({prefix: "must be an object"})
        unknown = set(c.keys()) - _CRITERION_FIELDS
        if unknown:
            raise ValidationError({prefix: f"unknown keys {sorted(unknown)}"})

        c_id = c.get("id")
        if not isinstance(c_id, str) or not c_id:
            raise ValidationError({f"{prefix}.id": "must be a non-empty string"})
        if c_id in seen_ids:
            raise ValidationError({f"{prefix}.id": f"{c_id!r} duplicates an earlier criterion"})
        seen_ids.add(c_id)

        if not isinstance(c.get("name"), str) or not c["name"]:
            raise ValidationError({f"{prefix}.name": "must be a non-empty string"})

        weight = c.get("weight")
        if not isinstance(weight, (int, float)) or isinstance(weight, bool):
            raise ValidationError({f"{prefix}.weight": "must be a number"})
        if weight < 0 or weight > 100:
            raise ValidationError({f"{prefix}.weight": f"{weight} must be in [0, 100]"})

        linked = c.get("linked_questions", [])
        if not isinstance(linked, list) or not all(isinstance(q, str) for q in linked):
            raise ValidationError({f"{prefix}.linked_questions": "must be a list of strings"})
        dangling = [q for q in linked if q not in question_ids]
        if dangling:
            raise ValidationError({f"{prefix}.linked_questions": f"{dangling} reference unknown question IDs"})


def _validate_plans(plans) -> None:
    """Validate the snapshotted plans[] list carried from a micro-plan.

    plan_id must be unique within the list — selections are keyed by it.
    """
    if not isinstance(plans, list):
        raise ValidationError({"plans": "must be a list"})
    seen_ids: set[int] = set()
    for i, p in enumerate(plans):
        prefix = f"plans[{i}]"
        if not isinstance(p, dict):
            raise ValidationError({prefix: "must be an object"})
        unknown = set(p.keys()) - _PLAN_FIELDS
        if unknown:
            raise ValidationError({prefix: f"unknown keys {sorted(unknown)}"})

        p_id = p.get("plan_id")
        if not isinstance(p_id, int) or isinstance(p_id, bool):
            raise ValidationError({f"{prefix}.plan_id": "must be an integer"})
        if p_id in seen_ids:
            raise ValidationError({f"{prefix}.plan_id": f"{p_id} duplicates an earlier plan"})
        seen_ids.add(p_id)

        if not isinstance(p.get("name"), str) or not p["name"]:
            raise ValidationError({f"{prefix}.name": "must be a non-empty string"})

        if "region" in p and not isinstance(p["region"], str):
            raise ValidationError({f"{prefix}.region": "must be a string"})

        for list_field in ("wards", "arms"):
            if list_field in p:
                val = p[list_field]
                if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                    raise ValidationError({f"{prefix}.{list_field}": "must be a list of strings"})

        for int_field in ("work_area_count", "household_count", "population"):
            if int_field in p:
                val = p[int_field]
                if not isinstance(val, int) or isinstance(val, bool):
                    raise ValidationError({f"{prefix}.{int_field}": "must be an integer"})

        if "boundaries" in p:
            bounds = p["boundaries"]
            if not isinstance(bounds, list):
                raise ValidationError({f"{prefix}.boundaries": "must be a list"})
            for j, b in enumerate(bounds):
                bprefix = f"{prefix}.boundaries[{j}]"
                if not isinstance(b, dict):
                    raise ValidationError({bprefix: "must be an object"})
                unknown_b = set(b.keys()) - _BOUNDARY_FIELDS
                if unknown_b:
                    raise ValidationError({bprefix: f"unknown keys {sorted(unknown_b)}"})
                if "name" in b and not isinstance(b["name"], str):
                    raise ValidationError({f"{bprefix}.name": "must be a string"})
                if "arm" in b and not isinstance(b["arm"], str):
                    raise ValidationError({f"{bprefix}.arm": "must be a string"})
                geom = b.get("geometry")
                if not isinstance(geom, dict) or "type" not in geom or "coordinates" not in geom:
                    raise ValidationError({f"{bprefix}.geometry": "must be a GeoJSON geometry object"})


def _validate_area_limits(limits) -> None:
    """The stored shape of service_area_limits[] (resolved by `service_areas.normalise`)."""
    if not isinstance(limits, list):
        raise ValidationError({"service_area_limits": "must be a list"})
    for i, lim in enumerate(limits):
        if not isinstance(lim, dict) or not isinstance(lim.get("name"), str) or not lim["name"]:
            raise ValidationError({f"service_area_limits[{i}]": "must be an area with a name"})
        geom = lim.get("geometry")
        if not isinstance(geom, dict) or "type" not in geom or "coordinates" not in geom:
            raise ValidationError({f"service_area_limits[{i}].geometry": "must be a GeoJSON geometry object"})


# =========================================================================
# Public entry point
# =========================================================================


def validate_solicitation_payload(data, *, partial: bool = False) -> None:
    """Validate a solicitation payload against the canonical schema.

    Raises :class:`ValidationError` on any drift. Callers map to their
    protocol error envelope (HTTP 400, MCP INVALID_SCHEMA, form
    non_field_errors).

    With ``partial=False`` (default — create path), ``REQUIRED_FIELDS`` are
    enforced.

    With ``partial=True`` (update path), required fields are skipped — callers
    send only the keys they want to change — but every other check
    (unknown-field rejection, enums, dates, email, nested shapes,
    linked-questions references) applies identically.

    Cross-field invariants like "evaluation_criteria.linked_questions must
    reference declared question ids" are validated against whatever ``data``
    the caller passes — so for partial updates, the caller must merge the
    update_data with the existing record's data BEFORE validating, otherwise
    a criteria-only update would falsely reject for unknown question ids that
    actually live on the existing record. The MCP update_solicitation tool
    handles this by fetching, merging, then validating the merged shape.
    """
    if not isinstance(data, dict):
        raise ValidationError({"data": "must be a dict"})

    unknown = set(data.keys()) - ALLOWED_FIELDS - {"is_public"}
    if unknown:
        raise ValidationError(
            {"data": f"unknown fields: {sorted(unknown)} — see solicitations.validation.ALLOWED_FIELDS"}
        )

    if not partial:
        for field in REQUIRED_FIELDS:
            value = data.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValidationError({field: "required, must be a non-empty string"})

    if "solicitation_type" in data:
        s_type = data["solicitation_type"]
        if s_type not in VALID_SOLICITATION_TYPES:
            raise ValidationError(
                {"solicitation_type": f"{s_type!r} must be one of {sorted(VALID_SOLICITATION_TYPES)}"}
            )

    if "status" in data:
        status = data["status"]
        if status not in VALID_STATUSES:
            raise ValidationError({"status": f"{status!r} must be one of {sorted(VALID_STATUSES)}"})

    _validate_iso_date(data.get("application_deadline"), "application_deadline")
    _validate_iso_date(data.get("expected_start_date"), "expected_start_date")
    _validate_iso_date(data.get("expected_end_date"), "expected_end_date")

    email = data.get("contact_email")
    if email:
        # Use Django's validator (same one SolicitationForm.contact_email uses
        # via EmailField) so the MCP/API paths agree with the UI on what counts
        # as a valid address.
        try:
            validate_email(email)
        except ValidationError as e:
            raise ValidationError({"contact_email": "must be a valid email address"}) from e

    coid = data.get("connect_opportunity_id")
    if coid is not None and (not isinstance(coid, int) or isinstance(coid, bool)):
        raise ValidationError({"connect_opportunity_id": "must be an integer"})

    currency = data.get("currency")
    if currency not in (None, "") and (not isinstance(currency, str) or not currency.isalpha() or len(currency) > 8):
        raise ValidationError({"currency": "must be a currency code such as 'USD'"})

    fid = data.get("fund_id")
    if fid is not None and (not isinstance(fid, int) or isinstance(fid, bool)):
        raise ValidationError({"fund_id": "must be an integer"})

    for ref_field in ("source_program_id", "source_group_id"):
        val = data.get(ref_field)
        if val is not None and (not isinstance(val, int) or isinstance(val, bool)):
            raise ValidationError({ref_field: "must be an integer"})

    spids = data.get("source_plan_ids")
    if spids is not None:
        if not isinstance(spids, list) or not all(isinstance(x, int) and not isinstance(x, bool) for x in spids):
            raise ValidationError({"source_plan_ids": "must be a list of integers"})

    plans = data.get("plans")
    if plans is not None:
        _validate_plans(plans)

    limits = data.get("service_area_limits")
    if limits is not None:
        _validate_area_limits(limits)
        if limits and plans:
            raise ValidationError(
                {
                    "service_area_limits": "a call offers either its micro-plan's study areas or areas to work "
                    "within, not both"
                }
            )

    questions = data.get("questions")
    question_ids = _validate_questions(questions) if questions is not None else set()

    criteria = data.get("evaluation_criteria")
    if criteria is not None:
        _validate_evaluation_criteria(criteria, question_ids)
