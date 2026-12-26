"""scripts/cea_models_sync.sh on a runner that has never run it: it makes its own Python environment."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "cea_models_sync.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _run(tmp_path, uv_body, **env):
    """Run the script with a stand-in `uv`, and a `gh` that fails, so it stops at the clone, right after the environment."""
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    for name, body in {"uv": uv_body, "gh": "exit 1"}.items():
        path = fakes / name
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)
    done = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=30,
        env={
            "HOME": str(tmp_path),
            "PATH": f"{fakes}{os.pathsep}{os.environ['PATH']}",
            "CEA_MODELS_DIR": str(tmp_path / "models"),
            "CALLS": str(tmp_path / "calls"),
            **env,
        },
    )
    calls = tmp_path / "calls"
    return done.stdout.strip().splitlines()[-1], calls.read_text() if calls.exists() else ""


#: `uv venv ... <dir>` makes the interpreter; every call is written down.
WORKING_UV = """echo "$@" >> "$CALLS"
if [ "$1" = venv ]; then d="${@: -1}"; mkdir -p "$d/bin"; printf '#!/bin/bash\\n' > "$d/bin/python"; chmod +x "$d/bin/python"; fi"""


def test_a_missing_environment_is_built(tmp_path):
    last, calls = _run(tmp_path, WORKING_UV)
    assert "could not clone" in last  # it got past the environment
    assert (tmp_path / "work/cea-env/venv/bin/python").exists()
    assert "requirements-dev.txt" in calls and "rasterio" in calls


def test_a_build_that_fails_says_so_and_leaves_no_half_environment(tmp_path):
    last, _ = _run(tmp_path, WORKING_UV + '\n[ "$1" = venv ]')
    assert last.startswith("SYNC: FAILED could not build the Python environment")
    assert not (tmp_path / "work/cea-env/venv").exists()


def test_a_named_interpreter_that_is_missing_is_not_replaced(tmp_path):
    last, calls = _run(tmp_path, WORKING_UV, CEA_ENV_PY=str(tmp_path / "mine/python"))
    assert last.startswith("SYNC: FAILED no Python at") and calls == ""
