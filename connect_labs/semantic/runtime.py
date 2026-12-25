"""Execute the semantic registry in-process — the consumer it never had.

WHY THIS MODULE EXISTS

The registry, the compiler, Layer 1 and the gates were all built and proven: five
parity tests execute the compiled SQL against real Postgres and agree with the
JavaScript dashboard on 5,698 checks at four scopes. And then nothing imported any
of it. A grep for ``connect_labs.semantic`` across the application returned the
package itself and its own tests, and nothing else — so the workflow that carries
the name "SQL semantic layer" was serving numbers frozen into a saved run, not
numbers this code produced.

A layer that is correct and unreachable is worth roughly what an unwritten one is,
and the gap was never a hard one: ``labs/analysis/backends/sql/backend.py`` says in
its first line that it "uses PostgreSQL tables for caching AND computation", and
``execute_entity_aggregation`` runs its query through a plain
``django.db.connection.cursor()``. The compiled SQL wants exactly that — the visit
cache is already in this database. All that was missing was something to hand one
to the other.

WHAT THIS NOW OWNS

This module was originally additive — callers asked for indicators and got rows,
while the dashboard kept computing the C-series in JavaScript. That is no longer
true. The browser's indicator engine was DELETED (#1566): the C-series comes from
here, and the saved-run path grades the same registry through the
`semantic_snapshot` builder (`workflow/snapshot_builders.py`) rather than a
hand-ported copy. So this is the single engine, and the parity guarantee in
PARITY.md is what stands in for the JavaScript it replaced — a change here moves
the live dashboard and every future snapshot together.
"""

from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path
from typing import Any

import yaml

from connect_labs.semantic import targets as _targets
from connect_labs.semantic.compiler import (
    _check_scopes,
    _rollup_select,
    case_rows_select,
    compile_indicator_sql,
    compile_props_sql,
    compile_rollup_sql,
)
from connect_labs.semantic.layer1 import build_visit_sql
from connect_labs.semantic.legacy import DEFAULT_REGISTRY_NAME
from connect_labs.semantic.model import indicator_series, series_prefixes
from connect_labs.utils import fast_yaml

logger = logging.getLogger(__name__)

REGISTRY_ROOT = Path(__file__).resolve().parent / "registry"

# A measure references another as `{other_measure}` inside its sql. `{CUBE}` is the
# cube self-reference, not a measure, and must not be followed.
_MEASURE_REF = re.compile(r"\{([a-z][a-z0-9_]*)\}")


class SemanticRuntimeError(RuntimeError):
    """Raised when the registry cannot be loaded or the query cannot run."""


class RegistryNotFound(SemanticRuntimeError):
    """A bound registry record that cannot be read: absent, or not visible to the reader.

    Connect answers "exists but you may not see it" and "does not exist" with the
    same 404, so the message cannot honestly tell them apart and says both. It is
    written to be shown to a person as-is (the indicator-definition popover does).
    """

    def __init__(self, registry_id):
        self.registry_id = registry_id
        super().__init__(
            f"The indicator definitions (registry {registry_id}) could not be found or are not "
            f"visible to you. No semantic registry with id {registry_id} could be read in the "
            f"scope this workflow binds it in, nor as a public record."
        )


def load_registry(name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(properties_doc, indicators_doc) for a registry directory."""
    root = REGISTRY_ROOT / name
    if not root.is_dir():
        raise SemanticRuntimeError(f"no semantic registry named {name!r} at {root}")
    try:
        props = fast_yaml.safe_load((root / "properties.yml").read_text())
        inds = fast_yaml.safe_load((root / "indicators.yml").read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise SemanticRuntimeError(f"registry {name!r} did not load: {exc}") from exc
    return props, inds


def load_deployment(name: str) -> tuple[dict[Any, str], dict[str, dict[Any, bool]]]:
    """(llo_map, settings) for a registry directory; empty pair when undeclared.

    The compiler needs both and can derive neither. `llo` is not a column on a visit
    row, so the `llo` scope and every llo-scoped suppression rule are compiled from
    a CASE over this map; and the workbook's credibility gates are typed human
    judgements that exist in no table.

    Until this existed the only copy lived in the browser (`LLO_OF`,
    `MORTALITY_CREDIBLE`, `COMPLETION_CREDIBLE` in kmc_programme_metrics_render.js),
    which is why `semantic_indicators_api` could not serve the `llo` scope at all and
    -- silently -- emitted no suppression columns for any scope.
    """
    facts = load_deployment_facts(name)
    return facts["llo_map"], facts["settings"]


def load_deployment_facts(name: str) -> dict[str, Any]:
    """Every deployment fact for an on-disk registry: llo_map, settings, app_asks, asks_as."""
    root = REGISTRY_ROOT / name / "deployment.yml"
    if not root.is_file():
        return normalise_deployment_facts(None)
    try:
        doc = fast_yaml.safe_load(root.read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise SemanticRuntimeError(f"deployment facts for {name!r} did not load: {exc}") from exc
    return normalise_deployment_facts(doc)


def normalise_deployment_facts(doc: dict[str, Any] | None) -> dict[str, Any]:
    """Coerce deployment facts to the types their consumers compare against.

    Opportunity ids arrive from a query as ints. From YAML they are usually ints
    already; from a JSON record they are ALWAYS strings, because JSON object keys
    can only be strings. An llo_map keyed by "10021" silently matches no row and
    every LLO comes back NULL, so this is not defensive tidying -- it is the
    difference between the llo scope working and returning nothing.

    The two directions differ on purpose. `llo_map` is compared against a row's
    `opportunity_id`, so its keys are INTS. `app_asks` is looked up by an
    availability gate that has always keyed on `str(opportunity_id)`, so its keys
    are STRS -- and YAML reads `10021:` as an int, so without this a map moved out
    of Python would match nothing and every gate would fail open to "asks".

    Returns the whole fact set rather than a pair, because `app_asks` and `asks_as`
    used to be static dicts in `semantic/gates.py`: a workflow bound to a registry
    RECORD read its bands from the record and its availability gates from the repo.
    That is the same split-brain `settings` was unified here to end.
    """
    doc = doc or {}
    return {
        "llo_map": {int(k): str(v) for k, v in (doc.get("llo_map") or {}).items()},
        "settings": {
            str(setting): {str(llo): bool(v) for llo, v in (table or {}).items()}
            for setting, table in (doc.get("settings") or {}).items()
        },
        "app_asks": {
            str(opp): {str(field): bool(v) for field, v in (fields or {}).items()}
            for opp, fields in (doc.get("app_asks") or {}).items()
        },
        "asks_as": {str(k): str(v) for k, v in (doc.get("asks_as") or {}).items()},
        # What a reader calls each opportunity, when the author wants to say it
        # (keyed by str, like every map a JSON record carries). Optional: without
        # it the snapshot builder names opportunities from their own records.
        "opportunity_labels": {
            str(k): str(v) for k, v in (doc.get("opportunity_labels") or {}).items() if v not in (None, "")
        },
        # Plans an indicator is graded against, per LLO (semantic/targets.py): e.g. the
        # monthly enrollment targets behind "% enrollment on target". Optional.
        "targets": _targets.normalise(doc.get("targets")),
    }


def _normalise_deployment(doc: dict[str, Any] | None) -> tuple[dict[Any, str], dict[str, dict[Any, bool]]]:
    """Back-compat pair for callers that only want the compiler's two inputs."""
    facts = normalise_deployment_facts(doc)
    return facts["llo_map"], facts["settings"]


def resolve_registry(
    source: dict[str, Any] | None = None,
    registry_access=None,
) -> tuple[dict[str, Any], dict[str, Any], dict[Any, str], dict[str, dict[Any, bool]], dict[str, Any]]:
    """Return (properties, indicators, llo_map, settings, deployment) for a source.

    `deployment` is the whole fact set (llo_map, settings, app_asks, asks_as). It is
    returned alongside the two the compiler needs because the availability gates read
    `app_asks`, and those used to be static dicts in `semantic/gates.py` -- so a
    workflow bound to a RECORD took its bands from the record and its gates from the
    repo, and the two could disagree with nothing to notice.

    One resolver for both worlds, because a caller should not have to care which
    one it got:

      ``None`` / ``{}``          the default on-disk registry (legacy.DEFAULT_REGISTRY_NAME:
                                 every unbound workflow predates records and is KMC)
      ``{"name": "kmc"}``        a named on-disk registry
      ``{"registry_id": 41}``    a live record, edited without a deploy

    The on-disk registries stay, and stay the default. They are the seed a record
    is created FROM and the thing that still works when nothing is bound, so
    adding this took nothing away: a workflow that names no registry behaves
    exactly as it did.
    """
    source = source or {}
    registry_id = source.get("registry_id")

    if registry_id is None:
        name = source.get("name") or DEFAULT_REGISTRY_NAME
        props, inds = load_registry(name)
        facts = load_deployment_facts(name)
        return props, inds, facts["llo_map"], facts["settings"], facts

    if registry_access is None:
        raise SemanticRuntimeError(
            f"registry_source names registry_id {registry_id!r}, but no registry_access was "
            f"supplied to read it with. Falling back to the on-disk registry would serve "
            f"numbers from a DIFFERENT definition than the one the workflow asked for, so "
            f"this is an error rather than a default."
        )

    # Read the record where it LIVES when the binding says so (an org-owned registry
    # bound by an opportunity-owned workflow); otherwise in the accessor's own scope.
    from connect_labs.workflow.data_access import REGISTRY_HOME_SCOPE_KEYS

    home = {k: source[k] for k in REGISTRY_HOME_SCOPE_KEYS if source.get(k) is not None}
    if source.get("public") is True:
        home = {"public": True}
    from connect_labs.labs.integrations.connect.api_client import LabsAPIError

    try:
        record = registry_access.get_registry(int(registry_id), **home)
    except LabsAPIError as exc:
        # A 403/404 from Connect is a visibility answer, not a server fault: say
        # which registry, in words, instead of letting it surface as a 500.
        if exc.status_code in (403, 404):
            raise RegistryNotFound(registry_id) from exc
        raise
    if record is None:
        raise RegistryNotFound(registry_id)

    props = record.properties_doc
    inds = record.indicators_doc
    if not props or not inds:
        raise SemanticRuntimeError(
            f"registry {registry_id} is missing its " f"{'properties' if not props else 'indicators'} document"
        )
    facts = normalise_deployment_facts(record.deployment)
    return props, inds, facts["llo_map"], facts["settings"], facts


def filter_to_series(registry: dict[str, Any], series: str) -> dict[str, Any]:
    """A copy of the registry carrying ONE indicator series and nothing else.

    An indicator is three measures — a numerator, a denominator, and the value over
    them — and only the value carries ``meta``. So "keep everything without meta"
    is the obvious rule and the wrong one: it retains every OTHER series' numerators
    and denominators too, which then compile into the result as columns nobody asked
    for. Measured on the first run of this function: the N-series result came back
    carrying c01_numerator and its siblings.

    Instead the parts are found by following references. A kept measure's ``sql``
    names the measures it is built from as ``{other_measure}``, so the reachable set
    is a transitive walk from the indicators that matched, and anything outside it
    belongs to a series that was not asked for.
    """
    series = series.upper()
    # Which families exist is the registry's to say (`series:`, or the prefixes of
    # its own indicator ids) -- there is no fixed list. A caller asking for one must
    # not silently receive another family's columns.
    known = series_prefixes(registry)
    if series not in known:
        raise SemanticRuntimeError(f"unknown indicator series {series!r}; known: {known}")

    by_name = {m["name"]: m for m in registry.get("measures", []) if m.get("name")}

    roots = [
        m for m in registry.get("measures", []) if m.get("meta") and indicator_series(registry, m["meta"]) == series
    ]

    reachable: set[str] = set()
    queue = []
    for m in roots:
        name = m.get("name")
        if not name:
            continue
        queue.append(name)
        # An indicator OWNS its numerator and denominator by convention, even when
        # its value expression does not reference both -- a count indicator's sql is
        # just {x_numerator}. Following references alone would drop the denominator,
        # and the registry's whole no-bare-numbers rule is that a value is never
        # reportable without it.
        queue.append(name + "_numerator")
        queue.append(name + "_denominator")
    while queue:
        name = queue.pop()
        if name in reachable or name not in by_name:
            continue
        reachable.add(name)
        sql = str(by_name[name].get("sql") or "")
        for ref in _MEASURE_REF.findall(sql):
            if ref in by_name and ref not in reachable:
                queue.append(ref)

    # Gates are INFRASTRUCTURE, not part of any series, and the reachability walk
    # cannot find them: they carry no `meta`, so they are not roots, and no
    # indicator's sql references them -- they are read alongside a value, not inside
    # it. So filtering to one series dropped every `anyrec_*` column, and the caller
    # got indicators with no way to tell "the app never asked" from "the answer is
    # 0". Measured cost of that distinction when it was first ported: 268 of 5,302
    # per-FLW checks.
    out = dict(registry)
    out["measures"] = [m for m in registry.get("measures", []) if m.get("name") in reachable or m.get("gate")]
    return out


def measure_catalog(registry: dict[str, Any]) -> list[dict[str, Any]]:
    """The display contract for a series: one entry per INDICATOR, in registry order.

    The render needs `bands`, `direction` and `unit` to colour a value, and until now
    it had no way to get them — the C-series carries a hand-kept copy of its own
    registry in the JavaScript, which is exactly the duplication the semantic layer
    exists to end. Serving them alongside the rows keeps the YAML authoritative.

    `bands_source` rides along deliberately: several N-series ranges are DERIVED (from
    the workbook's counterpart, or from the spec's own expected-answers table) rather
    than stated by the spec, and a threshold whose provenance is invisible is one
    nobody can correct.
    """
    by_name = {m.get("name"): m for m in registry.get("measures", []) if m.get("name")}
    # How a value is FORMATTED, which `unit` alone does not decide. C06 and C24 are
    # unit 'n' like C01, but they are means, not counts: rendering them as integers
    # drops a real decimal and looks like a value, not a bug. Every indicator's own
    # measure is `type: number` (it divides two others), so the distinction lives on
    # its NUMERATOR -- count / avg / sum -- which is where the render's old `kind`
    # came from too.
    kinds = {"count": "count", "avg": "mean", "sum": "sumratio"}
    # The display contract (semantic/display.py): label, plain sentence, headline
    # position, target, order, scorecard membership and credibility table, with
    # every default filled, so a generic report reads its presentation from here
    # rather than from page code.
    from connect_labs.semantic.display import indicator_display

    shown = indicator_display(registry.get("measures", []))

    out = []
    for m in registry.get("measures", []):
        meta = m.get("meta")
        if not meta:
            continue
        # Only when the indicator IS its numerator. A rate's numerator is a
        # `count` too -- C09 counts cases -- but C09 is a percentage, and calling
        # it a count would format it as a whole number.
        numerator = {}
        if str(m.get("sql") or "").strip() == "{" + str(m["name"]) + "_numerator}":
            numerator = by_name.get(str(m["name"]) + "_numerator") or {}
        out.append(
            {
                "id": m["name"],
                "indicator": meta.get("indicator"),
                # The family, stated. Readers of a frozen catalog (the benchmark
                # publisher) used to re-derive it from the id's letters, which only
                # works while ids are codes.
                "series": indicator_series(registry, meta),
                "title": m.get("title"),
                "category": meta.get("category"),
                # Which indicators are headline rather than supporting. The render
                # groups its tables on this; without it every measure reads as equal.
                "prominence": meta.get("prominence"),
                "unit": meta.get("unit"),
                "kind": kinds.get(str(numerator.get("type"))),
                "direction": meta.get("direction"),
                # Whether this indicator may be BENCHMARKED -- published as an
                # anonymised peer figure for other opportunities to compare
                # against. A property of the indicator, decided once in the
                # registry, not something a publisher should infer from the
                # unit: `unit: n` covers both a count (which re-identifies) and
                # a mean (which does not), and `g/kg/d` is no more dangerous
                # than `%`. Absent means undeclared, and the publisher's own
                # fallback decides.
                "benchmarkable": meta.get("benchmarkable"),
                "bands": meta.get("bands"),
                "bands_source": meta.get("bands_source"),
                "min_denominator": meta.get("min_denominator"),
                # The derived inputs this indicator needs present in scope, and the
                # optional thin-coverage rule. Both were hardcoded Python -- a dict
                # in `gates.IND_INPUTS` and `if ind_id == "C16"` with a 0.45 literal
                # in the snapshot builder. Serving them here is what lets ONE generic
                # builder grade any registry, and what lets the render stop keeping
                # its own copy (see this function's docstring).
                "inputs": meta.get("inputs") or [],
                "min_input_coverage": meta.get("min_input_coverage"),
                "coverage_denominator": meta.get("coverage_denominator"),
                # Why a value is unbanded even though it computes. The render shows
                # it as a warning next to the name; dropping it would quietly turn
                # "we have no threshold for this yet" into "this looks fine".
                "tbd_input": meta.get("tbd_input"),
                # C14's table row pools every LLO while the headline card is gated to
                # the credible recorders, so the two legitimately differ. Its own
                # comment in the render put it best: an unlabelled pair reads as a bug.
                "scope_note": meta.get("scope_note"),
                "flw_applicable": meta.get("flw_applicable", False),
                # What a coaching conversation may DISCUSS about this indicator --
                # a topic, part of one, background only, or nothing
                # (workflow/coach_briefing.py:coach_plan). Absent on every indicator
                # means the old rule: whatever is red or yellow.
                "coach": meta.get("coach"),
                # A count graded over a deployment target (semantic/targets.py), not a
                # ratio of two counts: the snapshot builder fills these cells itself.
                **({"target_plan": meta["target_plan"]} if meta.get("target_plan") else {}),
                **{
                    k: v
                    for k, v in (shown.get(meta.get("indicator")) or {}).items()
                    if k in ("label", "plain", "headline", "target", "order", "scorecard", "credibility")
                },
            }
        )
    return out


def _rows_from_cursor(cursor) -> list[dict[str, Any]]:
    columns = [c[0] for c in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


# ── Where the compiled SQL runs ──────────────────────────────────────────────
#
# A registry is editable data, and its fragments are spliced into the statement: the
# grammar (compiler.py) is what stands between an author and the database. It used to
# be the ONLY thing -- the statement ran on the app's own connection, as the app's role,
# with no time limit. Now it runs in labs' one sandbox (`labsdata.engine.run_sandboxed`),
# the same one every Data query runs in: as `labs_data_reader`, over row-level grants for
# exactly the cache slots Layer 1 reads, under a time limit, rolled back.
#
# Two things differ from a Data query, both forced by what the runtime is:
# - search_path is `public`: the compiler and the query builder name tables bare. The
#   role's grants, not the path, are the boundary for SQL labs' own builders emit.
# - `evaluate_with_cases` (and `materialize_visits`) make a TEMPORARY table, which
#   Postgres refuses in a read-only transaction, so those run read-write. The role holds
#   no write privilege on any real table; the temporary table dies with the rollback.
#
# A source the reader is not granted yet -- a CommCare project's stored rows
# (`incremental.source_rows_cte` reads the hqdata store) -- and a Layer 1 a caller hands
# in as SQL (tests) still run on the app's role, under the same time limit, rolled back;
# `_sandbox_grants` returns None for such a source and it is logged.

_MATERIALIZED = re.compile(r"SELECT \* FROM (semantic_visits_[0-9a-f]{12})\Z")


def _timeout_ms() -> int:
    from connect_labs.labsdata import limits

    return limits.SEMANTIC_STATEMENT_TIMEOUT_MS


def _sandbox_grants(pipeline_schema, opportunity_ids, extra_fields) -> list[tuple[int, int]] | None:
    """The `(opportunity, cache slot)` pairs Layer 1 reads: the pipeline's raw slot and each
    lookup pipeline's, on every opportunity. None when a source reads beyond the raw visit
    cache (the reader role is granted the caches only)."""
    from connect_labs.labs.analysis.backends.sql.incremental import maintains_in_place
    from connect_labs.semantic.layer1 import LOOKUPS_KEY

    configs = [pipeline_schema, *((extra_fields or {}).get(LOOKUPS_KEY) or {}).values()]
    slots = set()
    for config in configs:
        slot = getattr(config, "raw_slot_id", None)
        if config is None or slot is None or getattr(config, "joins", None) or maintains_in_place(config):
            return None
        slots.add(int(slot))
    return [(int(o), slot) for o in opportunity_ids for slot in sorted(slots)]


def _run(work, *, grants, visit_sql: str | None, readonly: bool, connection):
    """Run ``work(cursor)`` where the compiled SQL belongs (see above) and return its result."""
    from django.db import connection as django_connection

    from connect_labs.labsdata import engine

    if connection is not None and connection is not django_connection:
        # A caller that hands its own connection runs there (it owns that boundary).
        with connection.cursor() as cursor:
            return work(cursor)
    materialized = bool(visit_sql and _MATERIALIZED.match(visit_sql.strip()))
    if visit_sql and not materialized:
        # Layer 1 handed in as SQL by code (tests' fixture tables), not built from the
        # registry and the cache: it reads what that code chose, which the reader is not
        # granted. Production passes only a `materialize_visits` table.
        grants = None
    if grants is None:
        from django.db import transaction

        logger.info("[semantic] a source outside the reader's grants: running on the app role, time-boxed")
        with transaction.atomic(), django_connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL statement_timeout = {_timeout_ms()}")
            out = work(cursor)
            transaction.set_rollback(True)
            return out
    try:
        # A materialised Layer 1 lives on the app's connection, owned by the reader that
        # made it (`materialize_visits`): read it there, as the reader, with no grant needed.
        return engine.run_sandboxed(
            work,
            [] if materialized else grants,
            _timeout_ms(),
            search_path="public",
            readonly=readonly,
            local=materialized,
        )
    except engine.QueryError as exc:
        raise SemanticRuntimeError(f"semantic query failed: {exc.message}") from exc


def _registry_and_visit_sql(
    pipeline_schema,
    opportunity_ids,
    *,
    visit_sql,
    extra_fields,
    registry_name,
    registry_documents,
    series,
    visit_filter,
):
    """The registry to compile and the Layer 1 visit SQL to compile it over.

    Shared by `evaluate` and `evaluate_with_cases`, which differ only in what they
    read off the compiled chain.
    """
    if visit_sql is None and not opportunity_ids:
        raise SemanticRuntimeError("evaluate() needs at least one opportunity id")

    # `registry_documents` is how a DB-backed registry reaches the compiler. Without
    # it this function could only ever read the files on disk, so binding a workflow
    # to a live registry would have changed the LABELS the endpoint returns and none
    # of the numbers underneath them -- the worst possible half-fix, because the two
    # would disagree silently.
    if registry_documents is not None:
        props_doc, registry = registry_documents
    elif registry_name:
        props_doc, registry = load_registry(registry_name)
    else:
        raise SemanticRuntimeError("evaluate() needs registry_documents or a registry_name")
    if series:
        registry = filter_to_series(registry, series)

    # Layer 1 is generated from the pipeline's OWN schema, never hand-written --
    # a paraphrase of it dropped 7 of 10 danger-sign paths once and the three
    # indicators over those paths were exactly the ones that disagreed. An explicit
    # visit_sql is for a caller that already holds one (the parity fixture does);
    # everything else goes through the generator.
    if visit_sql is None:
        if pipeline_schema is None:
            raise SemanticRuntimeError("evaluate() needs a pipeline_schema, or an explicit visit_sql")
        # Layer 1 generation reaches into the pipeline engine's own query builder, so
        # it can fail for reasons that have nothing to do with this module. Naming the
        # stage is the whole diagnostic: an opaque 500 from the endpoint says only
        # that something in a five-stage chain broke.
        # build_visit_sql delegates to the pipeline engine's query builder, which
        # wants an AnalysisPipelineConfig OBJECT — not the raw schema dict stored on
        # the definition. Passing the dict fails five frames down as
        # `'dict' object has no attribute 'terminal_stage'`, naming neither the
        # argument nor the caller. Caught here, where the fix is obvious.
        if isinstance(pipeline_schema, dict):
            raise SemanticRuntimeError(
                "evaluate() needs an AnalysisPipelineConfig, not the raw schema dict — "
                "convert it first (PipelineDataAccess._schema_to_config), or pass an "
                "explicit visit_sql"
            )
        try:
            visit_sql = build_visit_sql(
                pipeline_schema,
                opportunity_ids,
                extra_fields=extra_fields,
                visit_filter=visit_filter,
                props_doc=props_doc,
            )
        except SemanticRuntimeError:
            raise
        except Exception as exc:
            raise SemanticRuntimeError(f"layer 1 generation failed ({type(exc).__name__}): {exc}") from exc

    return props_doc, registry, visit_sql


def evaluate(
    pipeline_schema: dict[str, Any] | None,
    opportunity_ids: list[int],
    *,
    visit_sql: str | None = None,
    extra_fields: dict[str, Any] | None = None,
    registry_name: str | None = None,
    registry_documents: tuple[dict[str, Any], dict[str, Any]] | None = None,
    series: str | None = None,
    scope: str = "programme",
    scopes: list[str] | None = None,
    as_of: str = "CURRENT_DATE",
    llo_map: dict[Any, str] | None = None,
    settings: dict[str, dict[Any, bool]] | None = None,
    visit_filter: dict[str, Any] | None = None,
    connection=None,
) -> list[dict[str, Any]]:
    """Compile the registry and RUN it, returning one dict per result row.

    Pass ``scopes`` for several scopes in one pass — that routes to
    ``compile_rollup_sql``, whose GROUPING SETS collapse exists precisely because
    calling the single-scope form per scope re-runs the whole Layer 1 extraction
    each time (28.2s + 31.2s + 27.3s for three scopes, measured on opp 10042).
    Asking for scopes one at a time is the slow path; it is available, not default.

    ``series`` restricts the result to one indicator family. Omit it and you get
    the registry as written, which is both.

    ``extra_fields`` adds per-visit columns drawn from ANOTHER pipeline, keyed by the
    column name -- the registry's `pipelines.extra_fields` (see
    `workflow_binding.build_evaluate_inputs`). KMC needs it: its per-visit weight
    lives in a separate weight-series pipeline.

    The registry is ``registry_documents`` (a record's two documents) or the on-disk
    ``registry_name``; one of them is required -- there is no default registry here.
    """
    visit_sql_in = visit_sql
    props_doc, registry, visit_sql = _registry_and_visit_sql(
        pipeline_schema,
        opportunity_ids,
        visit_sql=visit_sql,
        extra_fields=extra_fields,
        registry_name=registry_name,
        registry_documents=registry_documents,
        series=series,
        visit_filter=visit_filter,
    )

    # Compilation is the second stage that can fail on its own terms — an unknown
    # scope, a measure referencing a column the properties do not define.
    try:
        if scopes:
            sql = compile_rollup_sql(
                props_doc,
                registry,
                visit_sql,
                scopes=scopes,
                as_of=as_of,
                llo_map=llo_map,
                settings=settings,
                visit_filter=visit_filter,
            )
        else:
            sql = compile_indicator_sql(
                props_doc,
                registry,
                visit_sql,
                scope=scope,
                as_of=as_of,
                llo_map=llo_map,
                settings=settings,
                visit_filter=visit_filter,
            )
    except SemanticRuntimeError:
        raise
    except Exception as exc:
        raise SemanticRuntimeError(f"compilation failed ({type(exc).__name__}): {exc}") from exc

    logger.info(
        "[semantic] evaluating registry=%s series=%s scopes=%s opps=%d",
        registry_name or "(documents)",
        series or "all",
        scopes or [scope],
        len(opportunity_ids),
    )

    def work(cursor):
        cursor.execute(sql)
        return _rows_from_cursor(cursor)

    try:
        return _run(
            work,
            grants=_sandbox_grants(pipeline_schema, opportunity_ids, extra_fields),
            visit_sql=visit_sql_in,
            readonly=True,
            connection=connection,
        )
    except SemanticRuntimeError:
        logger.debug("[semantic] failing SQL:\n%s", sql)
        raise
    except Exception as exc:
        # The compiled statement is long and the useful part is which column or
        # relation was missing, not the whole CTE chain. Log the SQL at debug and
        # keep the message short enough to read.
        logger.debug("[semantic] failing SQL:\n%s", sql)
        raise SemanticRuntimeError(f"semantic query failed: {exc}") from exc


def _plain(value: Any) -> Any:
    """A database value as the JSON a saved run stores: ISO dates, plain numbers."""
    import datetime as _dt
    from decimal import Decimal

    if isinstance(value, _dt.datetime):
        return value.date().isoformat()
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def evaluate_with_cases(
    pipeline_schema: dict[str, Any] | None,
    opportunity_ids: list[int],
    *,
    scopes: list[str],
    case_fields: dict[str, str],
    case_opportunity_ids: list[int] | None = None,
    visit_sql: str | None = None,
    extra_fields: dict[str, Any] | None = None,
    registry_name: str | None = None,
    registry_documents: tuple[dict[str, Any], dict[str, Any]] | None = None,
    series: str | None = None,
    as_of: str = "CURRENT_DATE",
    llo_map: dict[Any, str] | None = None,
    settings: dict[str, dict[Any, bool]] | None = None,
    visit_filter: dict[str, Any] | None = None,
    connection=None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Every scope's indicator rows AND the case list, from ONE extraction.

    Returns `(rows, cases, dropped_case_fields)`. `rows` is exactly what
    `evaluate(scopes=...)` returns. `cases` is one dict per case -- identity
    (`opportunity_id`, `username`, `entity_id`, `llo` when there is an llo_map) plus
    `case_fields` (output name -> props column) -- AS OF the same date, from the same
    `props` rows the indicators were graded from. So a worker's list is exactly the
    cases their score counted, and a past week's list shows each case as it stood
    that week rather than as it stands today.

    `case_opportunity_ids` limits the LIST (not the indicators) to some
    opportunities; None lists every case, [] lists none. The Layer 1 -> Layer 2
    chain is materialised into a temporary table once and both answers read it, so
    the case list costs a scan of a few thousand rows, not a second extraction.
    """
    visit_sql_in = visit_sql
    props_doc, registry, visit_sql = _registry_and_visit_sql(
        pipeline_schema,
        opportunity_ids,
        visit_sql=visit_sql,
        extra_fields=extra_fields,
        registry_name=registry_name,
        registry_documents=registry_documents,
        series=series,
        visit_filter=visit_filter,
    )
    try:
        _check_scopes(scopes, llo_map, props_doc=props_doc)
        props_sql, compiled = compile_props_sql(
            props_doc, registry, visit_sql, as_of=as_of, llo_map=llo_map, visit_filter=visit_filter
        )
        table = f"semantic_props_{uuid.uuid4().hex[:12]}"
        rollup_sql = _rollup_select(registry, compiled, scopes, settings, llo_map, source=table)
        cases_sql, dropped = case_rows_select(props_doc, case_fields or {}, source=table, llo=bool(llo_map))
        if case_opportunity_ids is not None:
            opps = ", ".join(str(int(o)) for o in case_opportunity_ids) or "NULL"
            cases_sql = cases_sql.replace("\nORDER BY", f"\nWHERE props.opportunity_id IN ({opps})\nORDER BY", 1)
    except SemanticRuntimeError:
        raise
    except Exception as exc:
        raise SemanticRuntimeError(f"compilation failed ({type(exc).__name__}): {exc}") from exc

    logger.info(
        "[semantic] evaluating with cases registry=%s scopes=%s opps=%d",
        registry_name or "(documents)",
        scopes,
        len(opportunity_ids),
    )

    def work(cursor):
        cursor.execute(f"CREATE TEMPORARY TABLE {table} AS\n{props_sql}")
        try:
            cursor.execute(rollup_sql)
            rows = _rows_from_cursor(cursor)
            cases: list[dict[str, Any]] = []
            if case_opportunity_ids != []:
                cursor.execute(cases_sql)
                cases = [{k: _plain(v) for k, v in r.items()} for r in _rows_from_cursor(cursor)]
        finally:
            # Never let the cleanup mask the real failure: inside an aborted
            # transaction this DROP fails too, and the temp table dies with the
            # rollback regardless.
            try:
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
            except Exception:  # noqa: BLE001
                logger.debug("[semantic] could not drop %s", table, exc_info=True)
        return rows, cases

    try:
        rows, cases = _run(
            work,
            grants=_sandbox_grants(pipeline_schema, opportunity_ids, extra_fields),
            visit_sql=visit_sql_in,
            readonly=False,  # the temporary table
            connection=connection,
        )
    except SemanticRuntimeError:
        logger.debug("[semantic] failing SQL:\n%s\n%s\n%s", props_sql, rollup_sql, cases_sql)
        raise
    except Exception as exc:
        logger.debug("[semantic] failing SQL:\n%s\n%s\n%s", props_sql, rollup_sql, cases_sql)
        raise SemanticRuntimeError(f"semantic query failed: {exc}") from exc
    return rows, cases, dropped


def materialize_visits(
    pipeline_schema: dict[str, Any] | None,
    opportunity_ids: list[int],
    *,
    extra_fields: dict[str, Any] | None = None,
    registry_documents: tuple[dict[str, Any], dict[str, Any]] | None = None,
    registry_name: str | None = None,
    visit_sql: str | None = None,
    connection=None,
) -> str:
    """Run the Layer 1 extraction ONCE into a temporary table and return its name.

    The extraction -- every JSON path out of every cached visit, de-duplicated --
    does not depend on the report date: the date only cuts the visit SET, in the
    compiled chain's `visits` CTE. A history rebuild grades dozens of dates over the
    same cache, so it extracts once and passes `visit_sql="SELECT * FROM <table>"`
    to every evaluation. On the production KMC cohort the extraction is most of a
    week's cost and grows with the cohort (40 s a week rising to 66 s, 2026-10-04).

    The table lives on the caller's database connection and dies with it; the
    caller drops it when done (`drop_materialized`).
    """
    _props_doc, _registry, visit_sql = _registry_and_visit_sql(
        pipeline_schema,
        opportunity_ids,
        visit_sql=visit_sql,
        extra_fields=extra_fields,
        registry_name=registry_name,
        registry_documents=registry_documents,
        series=None,
        visit_filter=None,
    )
    table = f"semantic_visits_{uuid.uuid4().hex[:12]}"
    from django.db import connection as django_connection

    own = connection is None or connection is django_connection
    grants = _sandbox_grants(pipeline_schema, opportunity_ids, extra_fields) if own else None
    connection = connection or django_connection
    try:
        if grants is None:
            with connection.cursor() as cursor:
                cursor.execute(f"SET statement_timeout = {_timeout_ms()}")
                try:
                    cursor.execute(f"CREATE TEMPORARY TABLE {table} AS\n{visit_sql}")
                finally:
                    cursor.execute("RESET statement_timeout")
        else:
            _materialize_as_reader(connection, table, visit_sql, grants)
    except Exception as exc:
        raise SemanticRuntimeError(f"layer 1 materialisation failed: {exc}") from exc
    return table


def _materialize_as_reader(connection, table: str, visit_sql: str, grants) -> None:
    """``CREATE TEMPORARY TABLE <table> AS <visit_sql>`` as ``labs_data_reader``, over
    ``grants``, time-boxed -- and KEPT: unlike every other sandboxed statement this one
    commits, because a batch reads the table on this connection for many dates. Only the
    temporary table survives (owned by the reader, so later reads run as the reader with no
    grant at all); the grants are deleted before the commit and the role is reset."""
    from django.db import transaction

    from connect_labs.labsdata import engine

    with transaction.atomic(), connection.cursor() as cursor:
        engine._lock(cursor, grants, search_path="public", readonly=False, timeout_ms=_timeout_ms())
        cursor.execute(f"CREATE TEMPORARY TABLE {table} AS\n{visit_sql}")
        cursor.execute("RESET ROLE")
        cursor.execute("DELETE FROM public.labsdata_scope_grant WHERE token = current_setting('labsdata.token', true)")
        # Inside a request's transaction this block is a savepoint, and releasing one does not
        # undo SET LOCAL: put back what the rest of that transaction runs with.
        cursor.execute("RESET statement_timeout")
        cursor.execute("RESET search_path")


def materialized_exists(table: str, connection=None) -> bool:
    """Whether a table from `materialize_visits` is still on this connection."""
    if connection is None:
        from django.db import connection as django_connection

        connection = django_connection
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass(%s)", [table])
            return cursor.fetchone()[0] is not None
    except Exception:  # noqa: BLE001
        return False


def drop_materialized(table: str, connection=None) -> None:
    """Drop a `materialize_visits` table. Never raises: it dies with the session anyway."""
    if not re.fullmatch(r"semantic_visits_[0-9a-f]{12}", str(table)):
        return
    if connection is None:
        from django.db import connection as django_connection

        connection = django_connection
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS {table}")
    except Exception:  # noqa: BLE001
        logger.debug("[semantic] could not drop %s", table, exc_info=True)
