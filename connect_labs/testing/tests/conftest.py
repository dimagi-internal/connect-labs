from pathlib import Path

import pytest

import connect_labs


@pytest.fixture
def scratch_plugins(pytester, monkeypatch):
    """A scratch pytest that loads only the named plugins of this repo, with none of its Django setup."""
    monkeypatch.setenv("PYTHONPATH", str(Path(connect_labs.__file__).resolve().parents[1]))
    monkeypatch.delenv("DJANGO_SETTINGS_MODULE", raising=False)

    def load(*plugins):
        pytester.makeconftest(f"pytest_plugins = {list(plugins)!r}")
        return pytester

    return load
