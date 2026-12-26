"""
With these settings, tests run faster.
"""

import platform

from .base import *  # noqa
from .base import env

if platform.system() == "Darwin":
    GDAL_LIBRARY_PATH = env("GDAL_LIBRARY_PATH")
    GEOS_LIBRARY_PATH = env("GEOS_LIBRARY_PATH")
else:
    # A machine with no system GDAL (ACE's cloud runner: scripts/cea_models_sync.sh) names the ones to load.
    GDAL_LIBRARY_PATH = env("GDAL_LIBRARY_PATH", default=GDAL_LIBRARY_PATH)  # noqa: F405
    GEOS_LIBRARY_PATH = env("GEOS_LIBRARY_PATH", default=GEOS_LIBRARY_PATH)  # noqa: F405

# GENERAL
# ------------------------------------------------------------------------------
SECRET_KEY = env(
    "DJANGO_SECRET_KEY",
    default="G11wtQ0L0YWp13SJhMLlKlFrCsTuNm6s5Q6Q2o0U2E75hf0kRoV5hiK86yye0Tar",
)
TEST_RUNNER = "django.test.runner.DiscoverRunner"

# Tests run with DEBUG off, and many describe what the sandbox switches do when they are
# used (workflow/tests/test_workflow_sandbox.py). The production guard that refuses them
# without an emergency reason has its own tests, which clear this.
LABS_SANDBOX_OFF_EMERGENCY = "tests exercise the sandbox switches"

# PASSWORDS
# ------------------------------------------------------------------------------
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# DEBUGGING FOR TEMPLATES
# ------------------------------------------------------------------------------
TEMPLATES[0]["OPTIONS"]["debug"] = True  # type: ignore # noqa: F405

STORAGES["staticfiles"]["BACKEND"] = "django.contrib.staticfiles.storage.StaticFilesStorage"  # noqa: F405

# Register the labs app so its models (RawVisitCache, ComputedVisitCache, etc.)
# get migrations applied to the test database. Mirrors the registration in
# local.py and labs_aws.py — base.py does not include it because those two
# files already opt in and double-registration raises ImproperlyConfigured.
INSTALLED_APPS = INSTALLED_APPS + ["connect_labs.labs", "connect_labs.campaign"]  # noqa: F405


# MCP sign-in
# ------------------------------------------------------------------------------
# A fixed origin so the discovery documents are assertable. Tests that care about
# the unconfigured case set it to "" themselves.
LABS_PUBLIC_URL = "https://labs.connect.dimagi.com"

# CommCareConnect
# ------------------------------------------------------------------------------

# Pulse
# ------------------------------------------------------------------------------
# Summary caching off: tests assert the payload tracks DB changes within a
# single run, which a TTL cache would (correctly, in prod) prevent.
PULSE_SUMMARY_CACHE_SECONDS = 0
PULSE_SUMMARY_SLOW_SECONDS = 0
# The live views' shared head and ingest verdict (pulse/live.py): off, so a
# test that changes health rows or events sees the change on its next request.
PULSE_LIVE_CACHE_SECONDS = 0

# The supply ACL shadow observer (supply_chain/access_shadow.py) is ON by
# default and samples one read in SUPPLY_ACL_SHADOW_SAMPLE AT RANDOM, opening a
# savepoint when it does. Left on, every query-count test on a supply page fails
# about one run in twenty (test_worker_screens' "the page costs the same"
# did, 37 == 35). Off here; the tests about it turn it on with SAMPLE = 1.
SUPPLY_ACL_SHADOW = False

# CACHES
# ------------------------------------------------------------------------------
# Tests must not reach a live Redis, and must not share cache state with each
# other or with a developer's running instance. base.py points `default` at
# REDIS_URL, which under django_redis' IGNORE_EXCEPTIONS quietly degrades to a
# permanent miss when Redis is absent — so a cache-dependent test would pass
# locally for the wrong reason and behave differently in CI. locmem is explicit;
# tests that care clear it between cases.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "labs-tests",
    }
}

# Task results stay in this process for the same reason: a task run inline still records its
# progress, and on a machine with no Redis that write failed the audit creation tests.
CELERY_RESULT_BACKEND = "cache+memory://"

# Long-running MCP tools run their job in the calling thread (connect_labs/mcp/jobs.py),
# through the same claim/run/record path the worker uses, with no broker.
MCP_JOBS_RUN_INLINE = True

# Overture: tests never read the snapshot manifest from S3 (overture.py). With it
# off, active_release() is the code floor and no tiles are listed, which is what a
# test that wants a manifest sets up itself.
OVERTURE_SNAPSHOTS_READ_MANIFEST = False

# Request-concentration windows are process-wide; a flush would land in whichever
# test crossed the window. Its own tests switch it on (test_alarm_diagnosability).
TELEMETRY_REQUESTER_CONCENTRATION = False
