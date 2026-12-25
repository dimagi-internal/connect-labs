import pytest
from canopy_sdk.testing.built_once import built_once
from cryptography.fernet import Fernet
from django.core.cache import cache

from connect_labs.commcare_screens import builds
from connect_labs.commcare_screens import http as hq_http
from connect_labs.connect_web import http
from connect_labs.connect_web.models import PoolWorker
from connect_labs.users.models import User

from . import fakes

#: One for the run: rows a `@built_once` world encrypted must open in every test.
ENCRYPTION_KEY = Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def _connect_web_settings(settings):
    settings.PERSONALID_SERVER_URL = fakes.PERSONALID
    settings.CONNECT_PRODUCTION_URL = fakes.CONNECT
    settings.CONNECT_WEB_PERSONALID_CLIENT_ID = "pid-client"
    settings.CONNECT_WEB_HQ_CLIENT_ID = "hq-client"
    settings.CONNECT_WEB_DEFAULT_HQ_URL = fakes.HQ
    settings.CONNECT_WEB_HQ_HOSTS = ["www.commcarehq.org"]
    settings.CONNECT_WEB_ALLOWED_EMAILS = []
    settings.CONNECT_WEB_IDLE_TAKEOVER_MINUTES = 60
    settings.LABS_FIELD_ENCRYPTION_KEYS = [ENCRYPTION_KEY]
    settings.CONNECT_WEB_FORMPLAYER_URL = fakes.FORMPLAYER
    settings.CONNECT_WEB_FORMPLAYER_KEY = fakes.fake_formplayer.KEY
    settings.CONNECT_WEB_MEDIA_MAX_BYTES = 4 * 1048576 - 1024
    # Resolving a build queues a Formplayer warm (formplayer.schedule_warm); only test_warm turns it on.
    settings.CONNECT_WEB_WARM_APPS = False
    # No canopy lease unless a test turns it on (test_canopy_lease.py): checkouts as before.
    settings.CONNECT_WEB_CANOPY_POOL = ""
    # Build ids and app targets are cached; no test may see another's.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def servers(monkeypatch):
    """Every Connect Web HTTP call goes to the fakes; a test can never reach a real server."""
    fake = fakes.FakeServers()
    transport = fake.transport()
    monkeypatch.setattr(http, "HTTP_TRANSPORT", transport)
    monkeypatch.setattr(hq_http, "TRANSPORT", transport)
    monkeypatch.setattr(http, "_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(builds, "PAUSE", 0)
    return fake


@pytest.fixture(autouse=True)
def card_warms(monkeypatch):
    """Card warms the Inbox's poll queues (`messaging.schedule_card_warm`), recorded instead of sent to a broker."""
    from connect_labs.connect_web import tasks

    calls = []
    monkeypatch.setattr(tasks.warm_cards_task, "delay", lambda *args: calls.append(args))
    return calls


@pytest.fixture(autouse=True)
def background_syncs(monkeypatch):
    """Message syncs a poll queues (`messaging.schedule_sync`): recorded, and run at once as a worker would."""
    from connect_labs.connect_web import tasks

    calls = []

    def run(*args):
        calls.append(args)
        tasks.sync_messages_task(*args)

    monkeypatch.setattr(tasks.sync_messages_task, "delay", run)
    return calls


@pytest.fixture(autouse=True)
def player_warms(monkeypatch):
    """Player warms a checkout or an opportunity page queues (`service.schedule_player_warm`), recorded
    instead of sent to a broker."""
    from connect_labs.connect_web import tasks

    calls = []
    monkeypatch.setattr(tasks.warm_player_task, "delay", lambda *args: calls.append(args))
    return calls


@built_once
def pool_worker(db):
    return PoolWorker.objects.create(phone_number="+74260000001", display_name="Test Worker 1", backup_code="123456")


@built_once
def staff(db):
    return User.objects.create(username="staffer", email="staffer@dimagi.com")


@built_once
def other_staff(db):
    return User.objects.create(username="colleague", email="colleague@dimagi.com", name="Col League")


@built_once
def outsider(db):
    return User.objects.create(username="outsider", email="outsider@example.com")
