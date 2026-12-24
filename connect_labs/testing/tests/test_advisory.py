"""`@pytest.mark.advisory`: a failure is a warning in CI, and only an advisory one."""

import pytest

pytest_plugins = ["pytester"]

_ISOLATED = ("-p", "no:django", "-p", "no:cacheprovider", "-p", "no:logfire")


@pytest.fixture
def suite(scratch_plugins, pytester):
    pytester.makepyfile("""
        import pytest

        @pytest.mark.advisory
        def test_wording():
            assert "colour" == "color", "100% wrong"

        @pytest.mark.advisory
        def test_fine():
            pass

        def test_behaviour():
            pass
        """)
    return scratch_plugins("connect_labs.testing.advisory")


def test_run_by_hand_an_advisory_failure_is_a_failure(suite):
    suite.runpytest_subprocess(*_ISOLATED).assert_outcomes(passed=2, failed=1)


@pytest.mark.parametrize("workers", [(), ("-n", "2")])
def test_in_ci_it_warns_once_and_the_run_is_green(suite, monkeypatch, workers):
    summary = suite.path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    result = suite.runpytest_subprocess("--advisory-warn", *workers, *_ISOLATED)
    assert result.ret == 0
    result.assert_outcomes(passed=2, xfailed=1)
    warnings = [line for line in result.outlines if line.startswith("::warning ")]
    assert len(warnings) == 1
    assert "test_wording: AssertionError: 100%25 wrong%0A" in warnings[0]
    assert "test_wording" in summary.read_text()


def test_any_other_failure_still_fails_the_run(suite):
    suite.makepyfile(test_access="def test_access(): assert False")
    result = suite.runpytest_subprocess("--advisory-warn", *_ISOLATED)
    assert result.ret == 1
    result.assert_outcomes(passed=2, xfailed=1, failed=1)
