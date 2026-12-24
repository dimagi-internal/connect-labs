"""``@pytest.mark.advisory``: a check that warns and never blocks a merge.

For wording, docs and bookkeeping: worth knowing about on the pull request, not
worth stopping one. Behaviour, access, money and migrations are never advisory.

``pytest --advisory-warn`` (CI) runs these checks with everything else and turns
a failed one into a GitHub warning. Without the option they fail like any other
test, so whoever runs the file sees them.
"""

import os

import pytest

_PROPERTY = "advisory_failure"
_failures: list[tuple[str, str]] = []


def pytest_addoption(parser):
    parser.addoption(
        "--advisory-warn",
        action="store_true",
        help="Report a failed `advisory` test as a warning instead of a failure.",
    )


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "advisory: a check on wording, docs or bookkeeping; in CI it warns and never blocks a merge"
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.failed and item.config.getoption("--advisory-warn") and item.get_closest_marker("advisory"):
        why = call.excinfo.exconly() if call.excinfo else "failed"
        # Travels with the report from an xdist worker to the controller.
        report.user_properties.append((_PROPERTY, why[:1500]))
        report.outcome = "skipped"
        report.wasxfail = "advisory"
    return report


def pytest_runtest_logreport(report):
    _failures.extend((report.nodeid, why) for name, why in report.user_properties if name == _PROPERTY)


def annotation(nodeid: str, why: str) -> str:
    # GitHub reads one annotation per line, with these three characters escaped.
    text = f"{nodeid}: {why}".replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return f"::warning title=Advisory check (does not block)::{text}"


def pytest_terminal_summary(terminalreporter):
    if not _failures:
        return
    terminalreporter.section("advisory checks that failed (not blocking)")
    for nodeid, why in _failures:
        terminalreporter.write_line(annotation(nodeid, why))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as out:
            out.write("### Advisory checks: worth fixing, not blocking\n\n")
            for nodeid, why in _failures:
                out.write(f"- `{nodeid}`\n\n  ```\n" + "".join(f"  {line}\n" for line in why.splitlines()) + "  ```\n")
