"""The warehouse: one synced core of Connect data, and the transforms built on it.

Every global view in labs (Pulse, Where we work, the night map, CEA, marketplace
figures) reads the same core, and every derived table is a *transform* of it:
declared, rebuilt from the core on a schedule, never maintained alongside it. A
transform can always be thrown away and rebuilt; the core is the only thing synced
from Connect. Design: ``docs/superpowers/specs/2026-12-05-warehouse-core-design.md``.

Identified, opportunity-level ACL work (workflows and their visit caches,
microplanning, audit, per-user worker views) stays outside: it reads Connect as the
person, with their permissions, and is not part of the global core.

- ``core``: the synced tables and how they are kept current.
- ``transforms``: the registry, the runner, and each transform's last result.
"""
