"""A fill asks for a current CommCare HQ token per pipeline, not once at the start.

On 2026-12-01 a fill of MBW Solina (workflow 26762, opp 765) downloaded Connect visits for
~10 minutes; the first HQ pipeline after that was refused ("CommCare HQ did not accept your
connection") with a token read before the download, while a second pass minutes later
worked. Headless HQ clients never refresh, so the token must be current when each HQ
pipeline runs.
"""

from __future__ import annotations

import pytest

from connect_labs.workflow import visit_cache


def test_a_string_token_is_used_as_is():
    assert visit_cache.current_cchq_token("abc") == "abc"
    assert visit_cache.current_cchq_token(None) is None


def test_a_provider_is_asked_each_time():
    tokens = iter(["first", "second"])
    provider = lambda: next(tokens)  # noqa: E731

    assert visit_cache.current_cchq_token(provider) == "first"
    assert visit_cache.current_cchq_token(provider) == "second"


def test_a_failing_provider_reads_as_no_login():
    def provider():
        raise RuntimeError("refresh failed")

    assert visit_cache.current_cchq_token(provider) is None


@pytest.fixture
def seen(monkeypatch):
    import connect_labs.labs.analysis.pipeline as pipeline_module
    import connect_labs.workflow.data_access as data_access_module

    seen: list = []

    class FakeAnalysis:
        def __init__(self, request=None, access_token=None, cchq_access_token=None):
            self.backend = None

    class FakePDA:
        def __init__(self, access_token=None, cchq_access_token=None, **scope):
            seen.append(cchq_access_token)

        def use_sources(self, sources):
            pass

        def execute_pipeline(self, pipeline_id, opp):
            return {"rows": []}

        def close(self):
            pass

    monkeypatch.setattr(pipeline_module, "AnalysisPipeline", FakeAnalysis)
    monkeypatch.setattr(data_access_module, "PipelineDataAccess", FakePDA)
    return seen


def test_each_pipeline_run_gets_the_token_current_when_it_runs(seen):
    tokens = iter(["at-start", "after-visits-download", "later"])
    _manager, _fetch_raw, run_pipeline = visit_cache._default_slot(
        "connect-token", {"opportunity_id": 765}, None, cchq_access_token=lambda: next(tokens)
    )
    # The AnalysisPipeline took the first token when the slot was built.
    run_pipeline(765, 26665)
    run_pipeline(765, 26666)

    assert seen == ["after-visits-download", "later"]


def test_a_plain_token_still_reaches_every_pipeline(seen):
    _manager, _fetch_raw, run_pipeline = visit_cache._default_slot(
        "connect-token", {"opportunity_id": 765}, None, cchq_access_token="fixed"
    )
    run_pipeline(765, 26665)
    run_pipeline(765, 26666)

    assert seen == ["fixed", "fixed"]
