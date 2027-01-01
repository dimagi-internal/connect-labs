"""Cost before running: what a Data query will read and whether it fits its time limit.

``engine.explain_query`` plans the exact statement ``engine.run_query`` would run (same
relations, same reader role and row-level grants, same timeout) with ``EXPLAIN`` and no
ANALYZE, so nothing is executed and no row is read. This module reads that plan, and the
SQL itself, into what an agent or a person needs before pressing Run:

- which relations the SQL names and which labs tables the plan reads;
- the plan shapes that have made Data queries slow -- a sequential scan of a cache, and a
  cache read on the inner side of a nested loop (re-read once per outer row; the
  2026-12-02 timeout, ``engine.visits_cte``);
- a rough time estimate and a verdict against the space's limit.

A query over the ``sem_*`` relations names no form and still opens every one: labs writes the SQL
that works the indicators out. ``service.explain`` counts the form fields that SQL reads and passes
them as ``IndicatorReads``.

The planner's cost cannot see where Data queries actually spend their time: unpacking
``form_json`` (each visit's whole form, stored compressed out of line). So the estimate
counts form unpacks from the SQL (``query_advice``) and multiplies by the visits in scope,
at the per-unpack cost measured there. It is a heuristic and says so; the verdict errs
toward "close" rather than "fits".
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from . import query_advice
from .sql_validator import SQLValidator

#: The labs table every Data query reads through ``visits``.
VISIT_CACHE = "labs_raw_visit_cache"
#: A sequential scan the planner prices below this is of a small table, where it is the right
#: plan (a fresh test cache; a cache with one small opportunity). Prod's raw cache is millions of
#: rows: a scan of it is priced in the hundreds of thousands.
SEQ_SCAN_COST_WORTH_A_WARNING = 10_000
#: The CTEs ``engine.compose_query`` builds ``visits`` from, a row per opportunity or worker.
#: A cache read looped over one of them is how ``visits`` itself is made -- one index read per
#: opportunity -- not the per-row re-read the nested-loop warning is about.
SCOPE_CTES = frozenset({"explorer_generations", "explorer_opportunities", "explorer_workers"})
#: Every labs cache a relation can read (``visits``, and a workflow's ``p_*`` relations).
CACHE_TABLES = frozenset(
    {VISIT_CACHE, "labs_computed_visit_cache", "labs_computed_flw_cache", "labs_computed_entity_cache"}
)

#: The plan fields a node in a summary carries (no ANALYZE: estimates only).
PLAN_NODE_FIELDS = (
    "Node Type",
    "Parent Relationship",
    "Relation Name",
    "Alias",
    "Index Name",
    "Index Cond",
    "Recheck Cond",
    "Filter",
    "Join Filter",
    "Hash Cond",
    "CTE Name",
    "Subplan Name",
    "Plan Rows",
    "Plan Width",
    "Total Cost",
)

#: Seconds to unpack one visit's form once, and to read one visit row without its form.
#: From ``query_advice``'s measurements (48,000 visits, ~19 KB forms: one field 0.43 s,
#: twelve separate reads 4.3 s, a count with no form read well under a second).
SECONDS_PER_FORM_UNPACK = 9e-6
SECONDS_PER_VISIT_ROW = 1e-6
#: Working the indicators out from the visits: per visit, and per visit for each form field the SQL
#: labs writes reads. Measured on labs 2027-01-01 over 60,622 visits: ten queries reading 11 to 247
#: fields took 1.4 s to 9.8 s. Count the fields with ``data_explain`` on labs, not from a test's registry.
SECONDS_PER_INDICATOR_VISIT = 1.9e-5
SECONDS_PER_INDICATOR_FIELD = 5.7e-7
#: The same from the rows the pipelines stored, which opens no form: about a second over those visits.
SECONDS_PER_STORED_VISIT = 1.5e-5
#: The rewrite when the time goes on working indicators out from the visits.
FEWER_INDICATORS = (
    "Labs opens every form to work these indicators out. Name only the indicators and columns you need "
    "(WHERE indicator IN (...), never SELECT *): it then reads only the form fields those use."
)
#: Below this share of the limit a query "fits"; up to the limit it is "close".
FITS_SHARE = 0.5

FITS, CLOSE, OVER = "fits", "close", "over"


def plan_nodes(node: dict, path: tuple = ()):
    """Every node of a JSON plan, with the nodes above it (outermost first)."""
    yield node, path
    for child in node.get("Plans") or []:
        yield from plan_nodes(child, path + (node,))


def plan_node(node: dict) -> dict:
    return {k: node[k] for k in PLAN_NODE_FIELDS if k in node}


def summarise_plan(plan: list, table: str = VISIT_CACHE) -> dict:
    """What a slow-query diagnosis reads first: the cost, every read of ``table``, and the
    two shapes that have made Data queries slow -- a sequential scan of it, and a read of it
    on the inner side of a nested loop."""
    if not plan:
        return {}
    root = plan[0].get("Plan") or {}
    reads, seq_scans, inner_loops = [], [], []
    for node, path in plan_nodes(root):
        if node.get("Relation Name") != table:
            continue
        reads.append(plan_node(node))
        if node.get("Node Type") == "Seq Scan" and (node.get("Total Cost") or 0) >= SEQ_SCAN_COST_WORTH_A_WARNING:
            seq_scans.append(plan_node(node))
        chain = path + (node,)
        for i in range(len(chain) - 1, 0, -1):
            parent, child = chain[i - 1], chain[i]
            if parent.get("Node Type") == "Nested Loop" and child.get("Parent Relationship") == "Inner":
                if not _loops_over_scope(parent):
                    inner_loops.append({"loop": plan_node(parent), "inner_read": plan_node(node)})
                break
    return {
        "total_cost": root.get("Total Cost"),
        "estimated_rows": root.get("Plan Rows"),
        "cache_reads": reads,
        "cache_seq_scans": seq_scans,
        "cache_reads_inside_nested_loop": inner_loops,
    }


def _loops_over_scope(loop: dict) -> bool:
    """True when the loop's outer side reads nothing but the scope CTEs (``SCOPE_CTES``)."""
    outer = [c for c in loop.get("Plans") or [] if c.get("Parent Relationship") == "Outer"]
    if not outer:
        return False
    for node, _path in plan_nodes(outer[0]):
        if node.get("Relation Name"):
            return False
        if node.get("Node Type") == "CTE Scan" and node.get("CTE Name") not in SCOPE_CTES:
            return False
    return True


def tables_read(plan: list) -> list[str]:
    """Every table the plan reads, in first-read order (labs caches and anything a later
    relation -- a kept table, a semantic relation -- is built on)."""
    if not plan:
        return []
    seen: list[str] = []
    for node, _path in plan_nodes(plan[0].get("Plan") or {}):
        name = node.get("Relation Name")
        if name and name not in seen and not name.startswith("labsdata_scope"):
            seen.append(name)
    return seen


def relations_named(sql: str) -> list[str]:
    """The relations ``sql`` reads by name (``visits``, ``p_<alias>``, ...), not its own CTEs."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except Exception:  # noqa: BLE001 -- the validator, not this, reports unparseable SQL
        return []
    if tree is None:
        return []
    return sorted(
        {
            t.name if t.this.quoted else t.name.lower()
            for t in tree.find_all(exp.Table)
            # By scope: ``WITH visits AS (SELECT * FROM visits)`` still reads labs' own ``visits``.
            if isinstance(t.this, exp.Identifier) and not SQLValidator._is_cte_reference(t)
        }
    )


def form_unpacks(sql: str) -> int:
    """How many times each visit's form is unpacked: 0 when the SQL never names form_json,
    once per pass over ``visits`` when it unpacks in one step (the ``OFFSET 0`` pattern),
    else once per reference."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except Exception:  # noqa: BLE001
        return 0
    if tree is None:
        return 0
    refs = sum(1 for c in tree.find_all(exp.Column) if c.name == "form_json")
    if not refs:
        return 0
    if query_advice._reads_forms_once(tree):
        # Once per pass over `visits` (a second pass unpacks every form again).
        return max(1, query_advice._references(tree, "visits"))
    # Every reference unpacks the form again, for every visit it is evaluated on.
    return refs


#: One field read in the SQL labs writes: from the form, from a section of it taken out once, or by
#: jsonpath (``query_builder``).
_FIELD_READ_RE = re.compile(r"\b(?:form_json|labs_form_section_\d+)(?:->'(?:[^']|'')*')*->>|\(form_json,")


@dataclass(frozen=True)
class IndicatorReads:
    """What labs reads to work out the ``sem_*`` relations a query names."""

    #: Form fields read per visit by the SQL labs writes; 0 when the values come from stored rows.
    form_fields: int = 0

    @classmethod
    def of(cls, semantic_sql: str) -> IndicatorReads:
        return cls(len(_FIELD_READ_RE.findall(semantic_sql)))

    @property
    def seconds_per_visit(self) -> float:
        if not self.form_fields:
            return SECONDS_PER_STORED_VISIT
        return SECONDS_PER_INDICATOR_VISIT + self.form_fields * SECONDS_PER_INDICATOR_FIELD


def verdict(seconds: float, limit_seconds: float, risky_shape: bool) -> str:
    if seconds > limit_seconds:
        return OVER
    if risky_shape or seconds > limit_seconds * FITS_SHARE:
        return CLOSE
    return FITS


def explain(
    sql: str,
    plan: list,
    *,
    visits_in_scope: int,
    statement_timeout_ms: int,
    opportunity_count: int,
    indicators: IndicatorReads | None = None,
) -> dict:
    """The plan and the SQL read into relations, plan shapes, an estimate and a verdict.

    ``visits_in_scope`` is how many visits ``visits`` holds for the selection (the cache's
    own counts). ``indicators`` is what labs reads for the ``sem_*`` relations the SQL names, None
    when it names none. The estimate is only as good as the measured constants; the verdict is
    raised to ``close`` by any plan shape that has made a Data query slow, and by pairwise
    or self-join patterns, which grow with the square of the data."""
    summary = summarise_plan(plan)
    unpacks = form_unpacks(sql)
    per_visit = unpacks * SECONDS_PER_FORM_UNPACK + SECONDS_PER_VISIT_ROW
    if indicators is not None:
        per_visit += indicators.seconds_per_visit
    seconds = visits_in_scope * per_visit
    limit = statement_timeout_ms / 1000
    hints = query_advice.advise(sql, opportunity_count=opportunity_count)
    if indicators is not None and indicators.form_fields:
        hints = [*hints, FEWER_INDICATORS]
    shape_warnings = []
    if summary.get("cache_seq_scans"):
        shape_warnings.append(
            "The plan scans the whole visit cache instead of using the opportunity index. Filter on "
            "opportunity_id in the first step."
        )
    if summary.get("cache_reads_inside_nested_loop"):
        shape_warnings.append(
            "The plan reads the visit cache inside a nested loop: once per row of the other side. Read "
            "`visits` once into a step (WITH raw AS (... OFFSET 0)) and join to that."
        )
    quadratic = any("pairwise" in h or "joined to itself" in h for h in hints)
    risky = bool(shape_warnings) or quadratic
    out = {
        "relations": relations_named(sql),
        "tables_read": tables_read(plan),
        "plan": {
            "total_cost": summary.get("total_cost"),
            "estimated_rows": summary.get("estimated_rows"),
            "visit_cache_reads": len(summary.get("cache_reads") or []),
            "warnings": shape_warnings,
        },
        "estimate": {
            "visits_in_scope": visits_in_scope,
            "form_unpacks_per_visit": unpacks,
            "form_fields_read_by_labs": indicators.form_fields if indicators else 0,
            "seconds": round(seconds, 1),
            "time_limit_seconds": round(limit, 1),
            "verdict": verdict(seconds, limit, risky),
            "basis": (
                "Rough: visits in scope x times each form is unpacked x the measured unpack cost, plus the "
                "form fields labs reads to work out any sem_* relation named. The planner "
                "cannot see form unpacking, where Data queries spend their time; a pairwise or self-join "
                "pattern or a bad plan shape raises the verdict to at least `close`."
            ),
        },
    }
    if out["estimate"]["verdict"] != FITS and hints:
        out["hints"] = hints
    return out


def structure_only(out: dict) -> dict:
    """``explain``'s result for an agent not cleared for production rows: the verdict, the
    relations, the plan's shape warnings and the hints -- no counts, no estimated rows, no
    seconds (each, with the others, gives the size of the data away)."""
    return {
        "relations": out["relations"],
        "tables_read": out["tables_read"],
        "plan": {"warnings": out["plan"]["warnings"]},
        "estimate": {
            "verdict": out["estimate"]["verdict"],
            "time_limit_seconds": out["estimate"]["time_limit_seconds"],
            "basis": out["estimate"]["basis"],
        },
        **({"hints": out["hints"]} if out.get("hints") else {}),
        "withheld": "counts, estimated rows and seconds (production data, not cleared for this agent)",
    }
