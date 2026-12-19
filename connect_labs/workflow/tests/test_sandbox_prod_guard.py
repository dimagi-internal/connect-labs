"""The production guard: outside DEBUG, a switch that takes render code out of the sandbox
takes effect only with LABS_SANDBOX_OFF_EMERGENCY set to a reason (workflow/sandbox.py)."""

import logging

import pytest
from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.test import override_settings

from connect_labs.workflow import sandbox
from connect_labs.workflow.tests.test_workflow_sandbox import WORKFLOW, _definition

NO_OVERRIDE = {"DEBUG": False, "LABS_SANDBOX_OFF_EMERGENCY": ""}


@pytest.mark.parametrize("mode", ["off", "opt_in"])
def test_production_ignores_a_workflow_switch_without_a_reason(mode, caplog):
    with override_settings(LABS_WORKFLOW_SANDBOX=mode, **NO_OVERRIDE), caplog.at_level(logging.ERROR):
        assert sandbox.workflow_sandbox_mode() == "all"
        assert sandbox.should_sandbox(_definition(WORKFLOW))
    assert "LABS_SANDBOX_OFF_EMERGENCY" in caplog.text and "stays ON" in caplog.text


def test_production_ignores_the_page_switch_without_a_reason(caplog):
    from connect_labs.workflow.tests.test_page_mode import PAGE

    with override_settings(LABS_PAGE_SANDBOX=False, **NO_OVERRIDE), caplog.at_level(logging.ERROR):
        assert sandbox.sandbox_enabled()
        assert sandbox.should_sandbox(_definition(PAGE))
        assert sandbox.should_sandbox(_definition(WORKFLOW))
    assert "LABS_PAGE_SANDBOX=false" in caplog.text


def test_with_a_reason_the_emergency_switch_works_and_is_logged(caplog):
    with (
        override_settings(
            DEBUG=False, LABS_PAGE_SANDBOX=False, LABS_SANDBOX_OFF_EMERGENCY="jj 2026-12-19: frame broken in Safari"
        ),
        caplog.at_level(logging.WARNING),
    ):
        assert not sandbox.sandbox_enabled()
        assert not sandbox.should_sandbox(_definition(WORKFLOW))
    assert "SANDBOX EMERGENCY OVERRIDE" in caplog.text and "frame broken in Safari" in caplog.text


def test_debug_needs_no_reason():
    with override_settings(DEBUG=True, LABS_SANDBOX_OFF_EMERGENCY="", LABS_WORKFLOW_SANDBOX="off"):
        assert sandbox.workflow_sandbox_mode() == "off"


def test_the_system_check_reports_a_switch_without_a_reason():
    with override_settings(LABS_PAGE_SANDBOX=False, LABS_WORKFLOW_SANDBOX="off", **NO_OVERRIDE):
        errors = sandbox.check_sandbox_settings()
        assert [e.id for e in errors] == ["workflow.E001"]
        assert "LABS_PAGE_SANDBOX=false" in errors[0].msg and "LABS_WORKFLOW_SANDBOX=off" in errors[0].msg
        with pytest.raises(SystemCheckError, match="workflow.E001"):
            call_command("check", tags=["security"])


def test_the_system_check_is_quiet_by_default_and_with_a_reason():
    with override_settings(LABS_PAGE_SANDBOX=True, LABS_WORKFLOW_SANDBOX="all", **NO_OVERRIDE):
        assert sandbox.check_sandbox_settings() == []
    with override_settings(DEBUG=False, LABS_WORKFLOW_SANDBOX="off", LABS_SANDBOX_OFF_EMERGENCY="incident 42"):
        assert sandbox.check_sandbox_settings() == []
