"""Labs Admin › Claude API key: set, replaced and deleted, and never shown. Every key here is invented."""

import logging
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import override_settings
from django.urls import reverse

from connect_labs.ai import canopy_examples, claude
from connect_labs.labs.models import ClaudeAPIKey
from connect_labs.labs.tests.test_settings import LABS_SETTINGS

pytestmark = pytest.mark.django_db

KEY = "sk-ant-invented-never-shown-9f2c"
FERNET = "MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE="
OTHER_FERNET = "MTEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE="


@pytest.fixture(autouse=True)
def labs(settings):
    for name, value in LABS_SETTINGS.items():
        setattr(settings, name, value)
    settings.LABS_FIELD_ENCRYPTION_KEYS = [FERNET]


@pytest.fixture
def verdict(monkeypatch):
    """What Anthropic says of the next key; the keys it was asked about are in `asked`."""

    class Verdict:
        value = claude.VALID
        asked = []

    said = Verdict()
    said.asked = []
    said.reason = ""
    monkeypatch.setattr(claude, "check", lambda key: said.asked.append(key) or claude.Check(said.value, said.reason))
    return said


@pytest.fixture
def staff(client):
    user = get_user_model().objects.create_user(username="s", email="s@dimagi.com", password="pw")
    client.force_login(user)
    return user


def url():
    return reverse("labs_admin:claude_key")


def post(client, **data):
    return client.post(url(), data, follow=True).content.decode()


def test_an_outsider_can_neither_see_nor_change_it(client, verdict):
    ClaudeAPIKey.objects.create(pk=1, key=KEY)
    client.force_login(get_user_model().objects.create_user(username="o", email="o@partner.example", password="pw"))
    assert client.get(url()).status_code == 403
    assert client.post(url(), {"key": "sk-ant-other"}).status_code == 403
    assert client.post(url(), {"delete": "1"}).status_code == 403
    assert client.post(url(), {"try_canopy": "1"}).status_code == 403
    assert claude.api_key() == KEY and not verdict.asked


def test_a_saved_key_is_in_force_encrypted_and_never_shown_or_logged(client, staff, verdict, caplog):
    caplog.set_level(logging.DEBUG)
    html = post(client, key=f"  {KEY[:12]}\n{KEY[12:]} ")
    assert verdict.asked == [KEY]
    assert claude.api_key() == KEY
    assert "Anthropic accepted the key" in html and "s@dimagi.com" in html
    assert "sk-ant-invented" not in html + client.get(url()).content.decode() + caplog.text
    with connection.cursor() as cursor:
        cursor.execute("select key from labs_claude_api_key")
        [(stored,)] = cursor.fetchall()
    assert stored.startswith("fernet1:") and KEY not in stored


def test_saving_again_replaces_it(client, staff, verdict):
    post(client, key=KEY)
    post(client, key="sk-ant-second")
    assert claude.api_key() == "sk-ant-second" and ClaudeAPIKey.objects.count() == 1


@pytest.mark.parametrize("bad", ["", "   ", "not-a-key"])
def test_what_is_not_a_key_changes_nothing(client, staff, verdict, bad):
    ClaudeAPIKey.objects.create(pk=1, key=KEY)
    post(client, key=bad)
    assert claude.api_key() == KEY and not verdict.asked


def test_a_key_anthropic_rejects_changes_nothing(client, staff, verdict):
    ClaudeAPIKey.objects.create(pk=1, key=KEY)
    verdict.value, verdict.reason = claude.REJECTED, "This organization is off. (HTTP 400)"
    html = post(client, key="sk-ant-revoked")
    assert "nothing changed" in html and "This organization is off. (HTTP 400)" in html
    assert claude.api_key() == KEY


def test_a_key_that_could_not_be_checked_is_saved_and_the_page_says_so(client, staff, verdict):
    verdict.value, verdict.reason = claude.UNKNOWN, "APITimeoutError"
    assert "could not be checked: APITimeoutError" in post(client, key=KEY)
    assert claude.api_key() == KEY


def test_deleting_leaves_no_key_even_with_one_in_the_environment(client, staff, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-env")
    ClaudeAPIKey.objects.create(pk=1, key=KEY)
    html = post(client, delete="1")
    assert "Claude features will fail" in html and "Not set: everything" in html
    with pytest.raises(claude.NoClaudeKey):
        claude.api_key()


def test_a_key_that_cannot_be_decrypted_can_be_replaced(client, staff, verdict):
    ClaudeAPIKey.objects.create(pk=1, key=KEY)
    with override_settings(LABS_FIELD_ENCRYPTION_KEYS=[OTHER_FERNET]):
        assert "cannot be decrypted" in client.get(url()).content.decode()
        post(client, key="sk-ant-second")
        assert claude.api_key() == "sk-ant-second"


def test_the_admin_index_links_here(client, staff):
    assert url() in client.get(reverse("labs_admin:index")).content.decode()


def _canopy_that_says(text):
    message = SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=9, output_tokens=2),
    )
    return SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: message))


def test_the_canopy_examples_show_what_passed_and_need_no_key(client, staff, monkeypatch):
    monkeypatch.setattr(claude, "canopy_client", lambda: _canopy_that_says("42"))
    monkeypatch.setattr(
        canopy_examples,
        "EXAMPLES",
        {"plain": canopy_examples.plain, "image": canopy_examples.image, "streamed": canopy_examples.streamed},
    )
    # In this thread: a pool thread's connection would be closed under the test's transaction.
    monkeypatch.setattr(canopy_examples, "run_all", lambda: [canopy_examples.run(n) for n in canopy_examples.EXAMPLES])
    shown = " ".join(post(client, try_canopy="1").split())
    assert shown.count(">Passed<") == 1  # 42 is the sum
    assert shown.count(">Failed<") == 2  # it is not a colour, and this stand-in cannot stream
    assert "AttributeError" in shown
    assert not ClaudeAPIKey.objects.exists()


def test_the_canopy_examples_say_when_labs_has_no_canopy_site(client, staff, settings):
    settings.CANOPY_SIGNING_KEY = ""
    assert "canopy site is not configured" in post(client, try_canopy="1")
