"""Labs Admin › AI calls: staff see who answers each call, change it, go back to the default, and try them."""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.contrib.auth import get_user_model
from django.urls import reverse

from connect_labs.ai import calls, checks
from connect_labs.labs.models import AICallChoice
from connect_labs.labs.tests.test_settings import LABS_SETTINGS

pytestmark = pytest.mark.django_db

OPUS = "anthropic:claude-opus-5-6"


@pytest.fixture(autouse=True)
def labs(settings, monkeypatch):
    for name, value in LABS_SETTINGS.items():
        setattr(settings, name, value)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


@built_once
def staff(client):
    user = get_user_model().objects.create_user(username="s", email="s@dimagi.com", password="pw")
    client.force_login(user)
    return user


def url():
    return reverse("labs_admin:ai_calls")


def post(client, **data):
    return client.post(url(), data, follow=True).content.decode()


def test_an_outsider_can_neither_see_change_nor_try_them(client, monkeypatch):
    monkeypatch.setattr(checks, "check_all", lambda: pytest.fail("tried"))
    client.force_login(get_user_model().objects.create_user(username="o", email="o@partner.example", password="pw"))
    assert client.get(url()).status_code == 403
    assert client.post(url(), {"criteria": OPUS}).status_code == 403
    assert client.post(url(), {"check": "1"}).status_code == 403
    assert not AICallChoice.objects.exists()


def test_every_call_is_listed_with_who_answers_it_and_the_index_links_here(client, staff):
    html = client.get(url()).content.decode()
    for key, use in calls.USES.items():
        assert f'data-testid="{key}"' in html and use.label in html
    # Calls that can carry personal data stay on the API key; every other one goes through canopy.
    personal = {key for key, use in calls.USES.items() if use.personal}
    assert personal == {"ors_pack_check", "call_notes"}
    assert html.count('canopy:claude-sonnet-4-6" selected') == len(calls.USES) - len(personal)
    assert html.count('anthropic:claude-sonnet-4-6" selected') == len(personal)
    assert "OpenAI" not in html and 'data-testid="warn"' not in html
    assert url() in client.get(reverse("labs_admin:index")).content.decode()


def test_a_change_is_in_force_at_once_and_the_default_clears_it(client, staff):
    unchanged = {key: calls.choice(key) for key in calls.USES}
    html = post(client, **{**unchanged, "criteria": OPUS})
    assert "in use from now on: Suggested criteria for a new call." in html and "by s@dimagi.com" in html
    assert calls.choice("criteria") == OPUS
    assert AICallChoice.objects.get().updated_by == staff
    post(client, criteria=calls.USES["criteria"].default)
    assert calls.choice("criteria") == "canopy:claude-sonnet-4-6" and not AICallChoice.objects.exists()


def test_a_model_labs_does_not_offer_changes_nothing(client, staff):
    assert "does not offer that model" in post(client, criteria="openai:gpt-5.2", fund_report=OPUS)
    assert not AICallChoice.objects.exists()


def test_personal_data_through_canopy_is_warned_about(client, staff):
    assert 'data-testid="warn"' in post(client, ors_pack_check="canopy:claude-sonnet-5-6")


def test_trying_shows_what_passed_and_changes_nothing(client, staff, monkeypatch):
    results = [
        {"use": "criteria", "via": OPUS, "passed": True, "said": "42", "seconds": 1.2},
        {"use": "fund_report", "via": OPUS, "passed": False, "said": "NoClaudeKey: none", "seconds": 0.1},
    ]
    monkeypatch.setattr(checks, "check_all", lambda: results)
    html = post(client, check="1", criteria=OPUS)
    assert html.count(">Passed<") == 1 and html.count(">Failed<") == 1 and "NoClaudeKey: none" in html
    assert not AICallChoice.objects.exists()
