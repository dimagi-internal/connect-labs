"""The scheduled example calls through canopy: when they run, and that a failure is said."""

import logging

import pytest

from connect_labs.ai import canopy_examples, tasks


@pytest.mark.parametrize("configured, passed, said", [(True, False, True), (True, True, False), (False, False, False)])
def test_it_runs_only_on_a_canopy_site_and_names_what_failed(monkeypatch, caplog, configured, passed, said):
    ran = []
    monkeypatch.setattr(tasks.conf, "site_configured", lambda: configured)
    monkeypatch.setattr(canopy_examples, "run_all", lambda: ran.append(1) or [{"example": "plain", "passed": passed}])
    with caplog.at_level(logging.WARNING, logger=tasks.__name__):
        tasks.try_claude_through_canopy()
    assert bool(ran) is configured
    assert ("failed: plain" in caplog.text) is said
