"""Why a Data query is slow, read from its SQL alone, written for the agent that wrote it.

A data space stores no tables, so every query re-reads ``form_json`` -- each visit's whole
submitted form, stored compressed out of line (TOAST) -- from the visit cache. What makes
a query slow is almost always how often it unpacks those forms, not how many rows it
returns. Measured on Postgres (48,000 visits, ~19 KB of form each; connect-labs PR that
added this module):

    one field                                       0.43 s
    12 fields, each   form_json #>> '{form,...}'    4.3 s    every reference unpacks the form again
    12 fields from a  MATERIALIZED CTE of the form  7.6 s    the whole form is copied to a temp store
    12 fields from    (SELECT form_json -> 'form' AS f FROM visits OFFSET 0)
                                                    0.52 s   unpacked once; the 12 reads are in memory
    that, flattened to columns in a MATERIALIZED
    CTE and read twice                              0.64 s   (the same CTE of whole forms read twice: 10.5 s)

``advise`` names the patterns that cost that time, in the query in front of it, with the
rewrite. It runs only when a query timed out or ran close to its limit, and only on the
SQL: it never reads data. Every check is a heuristic -- advice, never a refusal.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

#: Below this many references to ``form_json`` a query is not worth a note.
FORM_READS_WORTH_A_NOTE = 4

READ_ONCE = (
    "Unpack each form once: `WITH raw AS (SELECT visit_id, opportunity_id, username, visit_date, "
    "form_json -> 'form' AS f FROM visits WHERE <filters> OFFSET 0)`, then read fields from `f` "
    "(f #>> '{group,question}'). The `OFFSET 0` is what keeps Postgres from unpacking the form again "
    "for every field; without it the rewrite is no faster."
)
FLATTEN = (
    "If later steps need the fields more than once, flatten them first: `flat AS MATERIALIZED "
    "(SELECT visit_id, f #>> '{a}' AS a, f #>> '{b}' AS b ... FROM raw)`, and read `flat` as often as "
    "you like. Never MATERIALIZE whole forms (form_json, or form_json -> 'form'): that copies every "
    "form into a temporary store and is slower than reading them again."
)


def advise(sql: str, *, opportunity_count: int = 1) -> list[str]:
    """Notes on what makes ``sql`` slow and how to rewrite it; [] when nothing stands out
    (or the SQL does not parse -- the validator, not this, reports that)."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except Exception:  # noqa: BLE001 -- advice is best-effort; never break the error path
        return []
    if tree is None:
        return []
    notes: list[str] = []
    ctes = {c.alias_or_name: c for c in tree.find_all(exp.CTE)}

    form_reads = sum(1 for c in tree.find_all(exp.Column) if c.name == "form_json")
    whole_form_ctes = [name for name, cte in ctes.items() if _keeps_whole_form(cte)]
    if form_reads >= FORM_READS_WORTH_A_NOTE and not _reads_forms_once(tree):
        notes.append(
            f"This query reads form_json {form_reads} times. Each read unpacks the whole stored form for "
            f"every visit, so the cost grows with every field you pull. {READ_ONCE}"
        )
    materialized_forms = [n for n in whole_form_ctes if _materialized(ctes[n]) or _references(tree, n) > 1]
    if materialized_forms:
        names = ", ".join(sorted(materialized_forms))
        notes.append(f"`{names}` keeps whole forms and is materialized or read more than once. {FLATTEN}")

    visit_reads = _references(tree, "visits")
    if visit_reads > 1:
        notes.append(
            f"This query reads `visits` {visit_reads} times; each is a full pass over every form. Read it once "
            f"(one `raw` step as below) and build each later step from that. {READ_ONCE}"
        )

    if opportunity_count > 1 and not _filters_opportunities(tree):
        notes.append(
            f"This query reads all {opportunity_count} opportunities in scope and never filters on "
            "opportunity_id. If the question is about some of them, filter in the first step "
            "(WHERE opportunity_id IN (...)): every opportunity left out is forms never unpacked."
        )

    if _pairwise_series(tree):
        notes.append(
            "This query compares points pairwise (generate_series over arrays, or a self-join on coordinates). "
            "That grows with the square of the points in each cell, and visits recorded at the same place "
            "(a facility, a household) make one cell huge. Count per grid cell instead: "
            "ROUND(lat / 0.001), ROUND(lon / 0.0015) as the cell, GROUP BY it, and compare cells, not points. "
            "Distances are direct now: 2 * 6371000 * asin(sqrt(power(sin(radians(lat2 - lat1) / 2), 2) + "
            "cos(radians(lat1)) * cos(radians(lat2)) * power(sin(radians(lon2 - lon1) / 2), 2))) -- "
            "no series expansion."
        )

    for name in _self_joined(tree):
        notes.append(
            f"`{name}` is joined to itself. If the join key repeats (a blank or shared id), the join multiplies "
            f"rows and never finishes. Check it first: SELECT COUNT(*), COUNT(DISTINCT <key>) FROM {name}."
        )
    return notes


def _references(tree: exp.Expression, name: str) -> int:
    """How many times relation ``name`` is read (FROM / JOIN), outside its own definition."""
    return sum(1 for t in tree.find_all(exp.Table) if t.name == name and not t.args.get("db"))


def _materialized(cte: exp.CTE) -> bool:
    return bool(cte.args.get("materialized"))


def _keeps_whole_form(cte: exp.CTE) -> bool:
    """The CTE selects ``form_json`` itself, or ``form_json -> 'form'``, as a column."""
    query = cte.this
    if not isinstance(query, exp.Select):
        return False
    for projection in query.expressions:
        inner = projection.this if isinstance(projection, exp.Alias) else projection
        if isinstance(inner, exp.Column) and inner.name == "form_json":
            return True
        if isinstance(inner, exp.Star):
            return any(t.name == "visits" for t in query.find_all(exp.Table))
        if (
            isinstance(inner, exp.JSONExtract)
            and isinstance(inner.this, exp.Column)
            and inner.this.name == "form_json"
        ):
            return True
    return False


def _reads_forms_once(tree: exp.Expression) -> bool:
    """Some subquery or CTE unpacks the form with ``OFFSET 0`` -- the read-once pattern."""
    for select in tree.find_all(exp.Select):
        offset = select.args.get("offset")
        if offset is None:
            continue
        value = offset.expression if isinstance(offset, exp.Offset) else offset
        if isinstance(value, exp.Literal) and value.this == "0":
            if any(c.name == "form_json" for c in select.find_all(exp.Column)):
                return True
    return False


def _filters_opportunities(tree: exp.Expression) -> bool:
    """A WHERE / ON / HAVING anywhere compares opportunity_id (=, IN, ANY)."""
    for node in tree.find_all(exp.EQ, exp.In, exp.NEQ):
        if any(c.name == "opportunity_id" for c in node.find_all(exp.Column)):
            if node.find_ancestor(exp.Where, exp.Join, exp.Having) is not None:
                return True
    return False


def _pairwise_series(tree: exp.Expression) -> bool:
    """generate_series driven by array_length (point-by-point loops over aggregated arrays),
    or a join whose condition compares two coordinates."""
    for fn in tree.find_all(exp.Anonymous, exp.Func):
        name = (fn.name or fn.sql_name() or "").lower()
        if "generate_series" in name or isinstance(fn, exp.GenerateSeries):
            if any(
                isinstance(n, exp.ArraySize) or (getattr(n, "name", "") or "").lower() == "array_length"
                for n in fn.walk()
            ):
                return True
    for join in tree.find_all(exp.Join):
        on = join.args.get("on")
        if on is not None:
            names = {c.name.lower() for c in on.find_all(exp.Column)}
            if names & {"lat", "latitude"} and names & {"lon", "lng", "longitude"}:
                return True
    return False


def _self_joined(tree: exp.Expression) -> list[str]:
    """Relations that appear on both sides of one join (``FROM x a JOIN x b``)."""
    out = []
    for select in tree.find_all(exp.Select):
        sources = []
        from_ = select.args.get("from_") or select.args.get("from")
        if from_ is not None and isinstance(from_.this, exp.Table):
            sources.append(from_.this.name)
        for join in select.args.get("joins") or []:
            if isinstance(join.this, exp.Table):
                sources.append(join.this.name)
        for name in sorted({n for n in sources if sources.count(n) > 1}):
            if name not in out:
                out.append(name)
    return out
