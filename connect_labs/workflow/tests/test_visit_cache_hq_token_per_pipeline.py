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


def test_each_pipeline_run_gets_the_provider_itself(seen):
    """The HQ client asks it when the pipeline runs, and again if HQ rejects the token midway
    (commcare/tests/test_token_provider.py)."""

    def provider():
        return "current"

    _manager, _fetch_raw, run_pipeline = visit_cache._default_slot(
        "connect-token", {"opportunity_id": 765}, None, cchq_access_token=provider
    )
    run_pipeline(765, 26665)
    run_pipeline(765, 26666)

    assert seen == [provider, provider]


def test_a_plain_token_still_reaches_every_pipeline(seen):
    _manager, _fetch_raw, run_pipeline = visit_cache._default_slot(
        "connect-token", {"opportunity_id": 765}, None, cchq_access_token="fixed"
    )
    run_pipeline(765, 26665)
    run_pipeline(765, 26666)

    assert seen == ["fixed", "fixed"]


def test_a_schedule_periodic_save_passes_the_provider_on(monkeypatch):
    """run_default_for_definition hands a schedule's provider to save_latest_period."""
    from types import SimpleNamespace

    from connect_labs.workflow import history_rebuild, templates

    seen = {}
    monkeypatch.setattr(templates, "_definition_template_key", lambda d: None)
    monkeypatch.setattr(templates, "definition_saves_periods", lambda d: True)
    monkeypatch.setattr(templates, "scheduled_period", lambda d: "weekly")
    monkeypatch.setattr(
        history_rebuild, "save_latest_period", lambda definition, **kw: seen.update(kw) or {"ok": True}
    )

    def provider():
        return "fresh"

    templates.run_default_for_definition(
        SimpleNamespace(id=26677),
        access_token="t",
        cchq_access_token="stale",
        cchq_token_provider=provider,
        program_id=60,
    )
    assert seen["cchq_access_token"] is provider


def test_without_a_provider_the_plain_token_still_goes_through(monkeypatch):
    from types import SimpleNamespace

    from connect_labs.workflow import history_rebuild, templates

    seen = {}
    monkeypatch.setattr(templates, "_definition_template_key", lambda d: None)
    monkeypatch.setattr(templates, "definition_saves_periods", lambda d: True)
    monkeypatch.setattr(templates, "scheduled_period", lambda d: "weekly")
    monkeypatch.setattr(
        history_rebuild, "save_latest_period", lambda definition, **kw: seen.update(kw) or {"ok": True}
    )

    templates.run_default_for_definition(SimpleNamespace(id=26677), access_token="t", cchq_access_token="plain")
    assert seen["cchq_access_token"] == "plain"


def test_a_warm_whose_refresh_fails_still_carries_the_first_token():
    """A failed refresh must not leave the HQ pipelines with no token: the first token goes
    on, HQ refuses it with the re-auth mark, and the reader is told to reconnect."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from connect_labs.workflow.visit_cache import warm_visit_cache_in_background

    ensure = MagicMock(return_value={"failed": [], "opportunities": []})
    users = MagicMock()
    users.objects.filter.return_value.first.return_value = SimpleNamespace(pk=7)
    tokens = iter(["first-tok", None])
    with (
        patch("connect_labs.workflow.data_access.WorkflowDataAccess", return_value=MagicMock()),
        patch.object(visit_cache, "ensure_visit_cache", ensure),
        patch("django.contrib.auth.get_user_model", return_value=users),
        patch("connect_labs.labs.integrations.commcare.cchq_tokens.cchq_token_or_none", lambda u: next(tokens)),
    ):
        warm_visit_cache_in_background(
            "tok", definition_id=5, owner_opportunity_id=765, scope={"opportunity_id": 765}, user_id=7
        )
        provider = ensure.call_args.kwargs["cchq_access_token"]
        assert visit_cache.current_cchq_token(provider) == "first-tok"
