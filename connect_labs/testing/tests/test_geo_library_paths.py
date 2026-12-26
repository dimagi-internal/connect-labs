"""Where Django finds GDAL and GEOS on a machine that does not have them installed."""

import json
import os
import subprocess
import sys

import pytest
from django.conf import settings

SHOW = (
    "import json; from config.settings import base; "
    "print(json.dumps([base.GDAL_LIBRARY_PATH, base.GEOS_LIBRARY_PATH]))"
)


@pytest.mark.skipif(sys.platform != "linux", reason="macOS and Windows have their own rules")
@pytest.mark.parametrize("given", [{"GDAL_LIBRARY_PATH": "/x/libgdal.so", "GEOS_LIBRARY_PATH": "/x/libgeos_c.so"}, {}])
def test_linux_takes_the_geo_libraries_from_the_environment(given):
    env = {k: v for k, v in os.environ.items() if k not in ("GDAL_LIBRARY_PATH", "GEOS_LIBRARY_PATH")}
    out = subprocess.run(
        [sys.executable, "-c", SHOW],
        cwd=settings.BASE_DIR,
        env=env | given,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert json.loads(out.splitlines()[-1]) == [given.get("GDAL_LIBRARY_PATH"), given.get("GEOS_LIBRARY_PATH")]
