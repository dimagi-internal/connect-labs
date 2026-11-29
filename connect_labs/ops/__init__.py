"""Operations reads for the people who keep labs running: the ``ops_*`` MCP tools.

Why this exists. Diagnosing a labs incident (a CPU page, an RDS connection climb, a
cache that keeps missing, "who caused this request") needs a handful of reads of the
production database's own state: the audit trail, ``pg_stat_activity``,
``pg_stat_statements``, the visit-cache slots, Redis's counters, a username's address.
Agents used to get them by running Python on a production task with the app's
write-capable login and every app secret. That path is gone (owner, 2026-11-29): an agent
reaches labs data the first-class way, through these reviewed tools, under its own labs
identity and labs' own permission checks.

The rules every tool here keeps (``access.py`` enforces the shared ones):

* **Read-only, at the database.** Each read runs in a transaction set ``READ ONLY`` with
  a ``statement_timeout``, so a mistake here can neither write nor hold the shared RDS.
* **Bounded and parameterised.** Fixed statements and ORM filters with caps on windows
  and row counts. No free-form SQL, no code execution, no "any model" reads.
* **Labs Admin tier.** The same gate as the Labs Admin pages and the audit-trail
  dashboard (``AdminRequiredMixin``: the ``admin`` feature, Dimagi users only). A tool
  returns no more about a person than those pages already show that tier, and less
  where an agent does not need it: no IP address, user agent, phone number, or any
  credential, token or secret, ever.
* **Full-access callers only.** No ``ops_*`` tool is in a restricted or delegated scope
  (``mcp/token_scopes.py``, ``labs/canopy.py``), so a no-user-visit token, a CommCare
  token and a canopy page grant all reach none of them.
* **Accounted for.** Each call writes an audit event naming what was asked
  (``resource_type="ops:<tool>"``), and the tools share a per-user rate budget
  (``MCP_OPS_RATE_LIMIT``).
"""
