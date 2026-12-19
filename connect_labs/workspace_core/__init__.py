"""The shared workspace core: the parts of labs' custom-screen workspace that another system
(the CommCare HQ fork, ``dimagi-internal/commcare-hq-workspace``) runs unchanged.

Labs is the canonical home. A consumer COPIES these files at a pinned labs commit (no live
dependency); ``VENDORING.md`` says exactly which, and ``python tools/workspace_core_manifest.py``
prints their sha256s so a consumer can check its copy against that commit.

Rules for anything in here:

* Standard library only. No Django, no labs or HQ imports, no settings: what differs between
  hosts is passed in (a ``direct.Source``, a route policy), never reached for.
* Relative imports between core modules only (``from . import contract``), so the package can
  sit at any import path in the consumer.
* A change here is a change to every consumer's next re-vendor: keep the interface in
  VENDORING.md stable, and say in the PR when it is not.
"""
