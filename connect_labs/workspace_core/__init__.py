"""Connect Web's direct-submission engine: compile a released XForm into a submission contract,
check a worker's answers against it, and build the instance HQ's receiver takes, without
Formplayer.

* ``xpath.py``: the XPath subset (CommCare's semantics) a contract evaluates.
* ``contract.py``: XForm -> `Contract`; a `Form` run over answers gives the submission.
* ``direct.py``: the rules (which forms a build has, the user's own open case, the stale-contract
  check, the request and response shapes) over a `direct.Source`.
* ``caseload.py``: keeping a large caseload up to date from what changed, confirmed by HQ
  (``docs/CASE_READS.md``).
* ``search.py``: for a caseload too large to download, HQ's remote search and its saved queries,
  kept to the user's own cases, over a `search.SearchSource`.

Labs' `Source` is ``connect_web/direct.py`` (``LabsSource``: the build's files and the worker's
restore from CommCare HQ over HTTP, the form POSTed to HQ's receiver); the API routes call that
module, never this package directly.

The package is standard library only and imports nothing from Django or the rest of labs, so
its tests (``tests/test_core.py``) run without a database over a fake `Source`. Keep it that
way: what is labs-specific goes in the `Source`.
"""
