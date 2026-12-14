"""Reference-data loads as a first-class labs capability.

A load replaces or refreshes reference data every labs page reads -- admin boundaries
(geoBoundaries, GeoPoDe, GRID3, OCHA COD-AB) and the targeting indicators. Each one is a
plain function in its own app (``admin_boundaries/loads.py``, ``indicators/loads.py``)
with explicit, validated parameters. Three things call those functions:

* the management commands, now thin wrappers, for an engineer at a shell;
* :mod:`.registry`, the only list of loads anything else may run: a name, the function,
  and a JSON schema for its parameters. A name that is not there, or a parameter its
  schema does not allow, is refused before anything runs. There is no free-text path;
* the ``data_loads_list`` / ``data_load_run`` MCP tools (``mcp/tools/data_loads.py``),
  which run a registered load as the calling person, gated on Labs Admin, as a
  long-running MCP job (``mcp/jobs.py``), and audited.

Before this, an agent that needed a load dispatched ``run-labs-command.yml``, which runs
``python manage.py <free text>`` on a one-off Fargate task with the app's full database
login and every secret, as nobody in particular.
"""

from __future__ import annotations

from collections.abc import Callable

#: A load reports what it is doing through this: one line at a time, never required.
Log = Callable[[str], None]


def null_log(message: str) -> None:
    """The log a caller that does not listen gets."""


class DataLoadError(Exception):
    """A load refused its parameters or could not run. The message is for the person who asked."""


class InvalidParams(DataLoadError):
    """The parameters do not satisfy the load's schema or its own checks."""
