"""`get_managed_opp` runs on every opportunity page, so its answer is cached for a day."""

from unittest import mock

import pytest
from django.core.cache import cache

from connect_labs.program import utils


@pytest.fixture
def find(monkeypatch):
    cache.clear()
    find = mock.Mock()
    monkeypatch.setattr(utils, "_find_managed_opp", find)
    yield find
    cache.clear()


def test_the_second_ask_is_answered_from_the_cache(find):
    find.return_value = "managed opp"

    assert utils.get_managed_opp(7) == "managed opp"
    assert utils.get_managed_opp(7) == "managed opp"
    find.assert_called_once_with(7)


def test_not_managed_is_cached_too(find):
    find.return_value = None

    assert utils.get_managed_opp(7) is None
    assert utils.get_managed_opp(7) is None
    find.assert_called_once_with(7)


def test_each_opportunity_has_its_own_answer(find):
    find.side_effect = lambda opp_id: f"opp {opp_id}"

    assert utils.get_managed_opp(7) == "opp 7"
    assert utils.get_managed_opp(8) == "opp 8"


def test_the_answer_is_kept_for_a_day(find, monkeypatch):
    find.return_value = None
    saved = mock.Mock(wraps=cache.set)
    monkeypatch.setattr(utils.cache, "set", saved)

    utils.get_managed_opp(7)

    assert saved.call_args.args[2] == 24 * 60 * 60


def test_a_redis_outage_falls_through_to_the_database(find, monkeypatch):
    from django_redis.cache import RedisCache

    down = RedisCache("redis://127.0.0.1:1/0", {"OPTIONS": {"IGNORE_EXCEPTIONS": True}})
    monkeypatch.setattr(utils, "cache", down)
    find.return_value = "managed opp"

    assert utils.get_managed_opp(7) == "managed opp"
    assert utils.get_managed_opp(7) == "managed opp"
    assert find.call_count == 2


@pytest.mark.django_db
def test_the_lookup_takes_a_pk_or_a_uuid():
    assert utils._find_managed_opp("7") is None
    assert utils._find_managed_opp("6f1c0b1e-5a43-4d8e-9a52-0c1d2e3f4a5b") is None
