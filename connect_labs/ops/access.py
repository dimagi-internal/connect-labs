"""The gate, the read-only transaction and the audit row every ``ops_*`` tool shares."""

from __future__ import annotations

import re
from contextlib import contextmanager

from django.db import OperationalError, connection, transaction

from connect_labs.mcp.rate_limit import enforce_ops_limit
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.utils.feature_access import user_has_feature_access

#: The feature key the Labs Admin pages and the audit-trail dashboard are gated on
#: (``labs.view_mixins.AdminRequiredMixin``). Absent from ``EXTERNAL_USER_FEATURES``, so
#: it resolves to Dimagi users only.
OPS_FEATURE = "admin"

#: How long any one ops statement may run. These reads land on the RDS that labs,
#: canopy-web and ace-web share, usually while it is the thing being paged about.
STATEMENT_TIMEOUT_MS = 15_000

#: A metadata key that names a credential. Its value never leaves labs, whatever it holds.
CREDENTIAL_KEY = re.compile(
    r"(token|secret|password|passwd|authoriz|cookie|api[_-]?key|credential|session[_-]?key|private|bearer|dpop)",
    re.IGNORECASE,
)

#: How long a string in returned metadata may be.
METADATA_STRING_CHARS = 300


def require_ops(user) -> None:
    """Refuse anyone the Labs Admin pages would refuse, then spend one unit of the ops budget."""
    if user is None or not getattr(user, "is_authenticated", False) or not user_has_feature_access(user, OPS_FEATURE):
        raise MCPToolError(
            "PERMISSION_DENIED",
            "The ops_* tools are for Labs Admin (Dimagi staff), the same people the audit-trail "
            "dashboard and Labs Admin pages are for.",
        )
    enforce_ops_limit(user)


@contextmanager
def read_only(timeout_ms: int = STATEMENT_TIMEOUT_MS):
    """A cursor in a transaction (or savepoint) that Postgres itself holds read-only.

    ``SET TRANSACTION READ ONLY`` inside a savepoint lasts until the savepoint is
    released, and the timeout is put back on the way out, so a caller already inside a
    transaction gets its own settings back unchanged.
    """
    try:
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute("SHOW statement_timeout")
                previous = cur.fetchone()[0]
                cur.execute("SELECT set_config('statement_timeout', %s, true)", [str(int(timeout_ms))])
                yield cur
                # Only on success: a failed statement rolls the savepoint back, and that
                # undoes the set_config with it.
                cur.execute("SELECT set_config('statement_timeout', %s, true)", [previous])
    except OperationalError as e:
        if "statement timeout" in str(e).lower() or "canceling statement" in str(e).lower():
            raise MCPToolError(
                "UPSTREAM_ERROR",
                f"The read took longer than {timeout_ms // 1000}s and was stopped. Narrow it "
                "(a shorter window, one opportunity, a smaller limit) and ask again.",
            ) from e
        raise


def safe_metadata(value, depth: int = 0):
    """``value`` with every credential-named key dropped and every string bounded."""
    if depth > 3:
        return "…"
    if isinstance(value, dict):
        return {str(k): safe_metadata(v, depth + 1) for k, v in value.items() if not CREDENTIAL_KEY.search(str(k))}
    if isinstance(value, list | tuple):
        return [safe_metadata(v, depth + 1) for v in list(value)[:50]]
    if isinstance(value, str):
        return value if len(value) <= METADATA_STRING_CHARS else value[:METADATA_STRING_CHARS] + "…"
    return value


def record_ops_read(tool: str, *, record_count: int | None = None, resource_id=None, asked: dict | None = None):
    """Write the audit event that says who asked an ops tool what. Never raises."""
    from connect_labs.audit_trail import service
    from connect_labs.audit_trail.models import Action

    service.record(
        Action.LIST,
        resource_type=f"ops:{tool}",
        resource_id=resource_id,
        record_count=record_count,
        metadata={"asked": safe_metadata(asked or {})},
    )
