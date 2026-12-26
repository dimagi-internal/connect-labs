import contextlib
import datetime
import gc
import itertools

import pytest
from canopy_sdk.testing import built_once as built_once_plugin
from canopy_sdk.testing.built_once import browser, built_once
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory

from connect_labs.testing.db_template import django_db_setup_with_template
from connect_labs.users.models import User
from connect_labs.users.tests.factories import UserFactory

# Override pytest-django's own django_db_setup: under xdist, migrate once into a
# template database and clone it per worker instead of migrating N times.
# See connect_labs/testing/db_template.py for why.
django_db_setup = pytest.fixture(scope="session")(django_db_setup_with_template)


@pytest.fixture(autouse=True, scope="session")
def _every_page_is_imported():
    """Load every view module before the first test runs.

    The routes import the views, and they load on the first request. When that request is
    inside a test that has replaced a function (`get_org_data`, the supply app's `_access`),
    a view module written `from x import f` keeps the replacement for the rest of the run,
    and tests that never asked for it fail, or pass, by their order."""
    from django.urls import get_resolver

    get_resolver().url_patterns


#: pytest-django's, as one a `@built_once` world may sign in.
client = built_once(browser)


@contextlib.contextmanager
def _as_every_test_has_it():
    """What this file's autouse fixtures give every test, for a `@built_once` world: it is built between tests."""
    from connect_labs.effectiveness import sizing_hooks

    cache.clear()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sizing_hooks, "national_figures", lambda: {})
        _install_fake_canopy(patch)
        yield
    cache.clear()


built_once_plugin.configure(whole_run=["connect_labs"], around_build=_as_every_test_has_it)


@pytest.fixture(scope="session")
def _media_folders(tmp_path_factory):
    root = tmp_path_factory.mktemp("media")
    return (str(root / str(n)) for n in itertools.count())


@pytest.fixture(autouse=True)
def media_storage(settings, _media_folders):
    """A media folder of its own for each test. Django makes it when a file is first saved: making one for all
    24,000 tests cost the suite about 50 seconds."""
    settings.MEDIA_ROOT = next(_media_folders)


# What Django's flush puts back after emptying it, so it is not emptied.
_KEPT_ON_FLUSH = {"django_migrations", "django_content_type", "auth_permission"}


def _empty_the_tables_with_rows(connection) -> None:
    """Django's flush for a test that commits, without its cost: that TRUNCATEs every table and rebuilds every
    permission, about a second a test. A test writes to a few tables, so delete from those that hold a row. The
    deletes skip foreign key triggers, since everything that could refer to a deleted row goes with it."""
    quote = connection.ops.quote_name
    tables = [
        t
        for t in connection.introspection.django_table_names(only_existing=True, include_views=False)
        if t not in _KEPT_ON_FLUSH
    ]
    with connection.cursor() as cursor:
        cursor.execute(
            " UNION ALL ".join(
                f"SELECT {i} WHERE EXISTS (SELECT 1 FROM {quote(t)})" for i, t in enumerate(tables)  # nosec B608
            )
        )
        with_rows = [tables[i] for (i,) in cursor.fetchall()]
        if with_rows:
            cursor.execute("SET session_replication_role = replica")
            cursor.execute("; ".join(f"DELETE FROM {quote(t)}" for t in with_rows))  # nosec B608
            cursor.execute("SET session_replication_role = DEFAULT")


@pytest.fixture(autouse=True, scope="session")
def _tests_that_commit_clean_up_cheaply():
    from django.db import connections
    from django.test import TransactionTestCase

    original = TransactionTestCase._fixture_teardown

    def teardown(self):
        # TestCase has its own teardown (a rollback), so only a test that commits comes here.
        names = list(self._databases_names(include_mirrors=False))
        if self.available_apps is None and all(connections[n].vendor == "postgresql" for n in names):
            for name in names:
                _empty_the_tables_with_rows(connections[name])
        else:
            original(self)

    TransactionTestCase._fixture_teardown = teardown
    yield
    TransactionTestCase._fixture_teardown = original


_COLLECTED_ON = datetime.date.today()
# Both clocks a module might read its TODAY from at import: the OS day and
# Django's (TIME_ZONE). They differ for a few hours a day on a machine that is
# not on UTC.
_COLLECTION_DAYS = {_COLLECTED_ON, timezone.localdate()}


def pytest_sessionstart(session):
    """Read the collection day once the clock is set: `--clock-shift` moves it at configure."""
    global _COLLECTED_ON, _COLLECTION_DAYS
    _COLLECTED_ON = datetime.date.today()
    _COLLECTION_DAYS = {_COLLECTED_ON, timezone.localdate()}


def pytest_collection_finish(session):
    """What is loaded by now stays for the whole run: Python's cycle collector stops walking it.
    Each full walk paused whichever test was running for up to a second in CI.

    How often it looks is left alone: garbage that lives longer can hold a half-read database cursor,
    whose closing then breaks the transaction of a later test."""
    gc.collect()
    gc.freeze()


@pytest.fixture(autouse=True)
def _today_is_today(request):
    """Keep a test module's import-time `TODAY` in step with the code's own today.

    Many modules write `TODAY = date.today()` (or `timezone.localdate()`) at import,
    which is collection time, while the code under test asks for today when the test
    runs. A run that crosses midnight then builds fixtures for one day and asserts on
    another: 77 sachets over 4 days became "15 a day" against an expected 19, and
    connect-labs#2340 and #2341 both went red on it at 00:02 UTC. Shifting by the
    days elapsed since collection keeps each module's own clock (localdate vs today).

    Only a TODAY that WAS the collection day moves. A fixed calendar date
    (`TODAY = date(2026, 9, 28)`) is the test's own day and already independent of
    the clock; moving it past midnight turned "asked on 9 Sep" into "10 Sep" in
    every reminder test and pushed a forecast's as-of off by one.
    """
    module = request.module
    collected = getattr(module, "TODAY", None)
    moved = shifted_today(collected, datetime.date.today(), _COLLECTED_ON, _COLLECTION_DAYS)
    if moved is None:
        yield
        return
    module.TODAY = moved
    yield
    module.TODAY = collected


def shifted_today(collected, today, collected_on, collection_days):
    """What a module's TODAY becomes once the run has moved on a day (or None: it stays)."""
    elapsed = today - collected_on
    if not elapsed or type(collected) is not datetime.date or collected not in collection_days:
        return None
    return collected + elapsed


@pytest.fixture(autouse=True)
def _isolate_cache():
    """Give every test an empty cache.

    Caches that outlive a single request are the point of a cache, and under
    locmem they also outlive a single TEST — so state leaks in test-declaration
    order and produces failures that vanish when the test is run alone. That is
    exactly what happened when the synthetic FixtureStore gained a shared tier:
    21 export-API tests began failing together, because several of them serve
    fixtures for the same opp id and were suddenly seeing each other's data.
    Clear between tests so a cached value can never be an invisible input.
    """
    cache.clear()
    yield
    cache.clear()


@pytest.fixture()
def api_rf() -> APIRequestFactory:
    """APIRequestFactory instance"""
    return APIRequestFactory()


@pytest.fixture
def api_client() -> APIClient:
    return APIClient()


@pytest.fixture
def user(db) -> User:
    return UserFactory()


@pytest.fixture(autouse=True)
def _labs_national_off(request, monkeypatch):
    """The CEA sizing holds no Labs national coverage figures unless a test says so (``labs_national`` marker, or its
    own patch of ``sizing_hooks.national_figures``): every other CEA test then runs the models on the specs' own
    country figures, as it was written against, and needs no database to do it (``effectiveness/labs_inputs.py``)."""
    if request.node.get_closest_marker("labs_national"):
        return
    from connect_labs.effectiveness import sizing_hooks

    monkeypatch.setattr(sizing_hooks, "national_figures", lambda: {})


@pytest.fixture(autouse=True)
def fake_canopy(monkeypatch):
    """canopy's site agents API, faked: by default it agrees with labs' ticks
    (``connect_labs/testing/fake_canopy.py``); ``fake_canopy.set(...)`` to say otherwise."""
    return _install_fake_canopy(monkeypatch)


def _install_fake_canopy(monkeypatch):
    from connect_labs.labs import canopy_settings
    from connect_labs.testing.fake_canopy import FakeCanopy

    fake = FakeCanopy()
    monkeypatch.setattr(canopy_settings, "site_agents", fake)
    monkeypatch.setattr(canopy_settings, "refresh", fake.refresh)
    monkeypatch.setattr(canopy_settings, "last_error", fake.last_error)
    return fake


@pytest.fixture
def canopy_agents(db):
    """Save labs' canopy agent settings (a ``CanopyAgentSettings`` row, as Labs Admin ›
    Canopy agents does): ``canopy_agents("ace", offered=[...], sensitive_data=[...],
    runner_requirements=[...], acts_as_visitor=True)``. See
    ``connect_labs/testing/canopy_agents.py``."""
    from connect_labs.testing.canopy_agents import save_agents

    return save_agents


@pytest.fixture
def canopy_default_agent(canopy_agents):
    """Labs set up as production is: ``ace`` the default agent, nothing else ticked.
    For a test about a page's panel, not about which agent it offers."""
    return canopy_agents("ace")
