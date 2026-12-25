"""Signed links to private media: the same link as django-storages', from one shared client."""

import pickle
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from storages.backends.s3boto3 import S3Boto3Storage

from connect_labs.utils.storages import MediaRootS3Boto3Storage


@pytest.fixture
def storage():
    return MediaRootS3Boto3Storage(
        bucket_name="labs-media-test", region_name="us-east-1", access_key="test-key", secret_key="test-secret"
    )


def _parts(url):
    """The link without what changes from one second to the next."""
    split = urlsplit(url)
    query = parse_qs(split.query)
    for name in ("X-Amz-Date", "X-Amz-Signature", "X-Amz-Credential", "Signature", "Expires"):
        query.pop(name, None)
    return split.scheme, split.netloc, split.path, query


def test_a_link_per_thread_builds_one_session(storage):
    """Each request has a thread of its own under ASGI, so a per-thread client is a client per request."""
    with patch.object(storage, "_create_session", wraps=storage._create_session) as sessions:
        for i in range(4):
            with ThreadPoolExecutor(max_workers=1) as request_thread:
                assert request_thread.submit(storage.url, f"supply/{i}.jpg").result()
    assert sessions.call_count == 1


@pytest.mark.parametrize(
    "name, kwargs",
    [
        ("supply/photo.jpg", {}),
        ("supply/à côté/reçu 1.pdf", {}),
        ("supply/photo.jpg", {"expire": 60}),
        ("supply/photo.jpg", {"parameters": {"ResponseContentDisposition": "attachment"}}),
        ("supply/photo.jpg", {"http_method": "HEAD"}),
    ],
)
def test_the_link_is_the_one_django_storages_signs(storage, name, kwargs):
    ours, theirs = storage.url(name, **kwargs), S3Boto3Storage.url(storage, name, **kwargs)
    assert _parts(ours) == _parts(theirs)
    assert "/media/supply/" in ours


def test_reads_and_writes_keep_a_connection_per_thread(storage):
    """A boto3 resource is not safe to share between threads."""
    storage.url("a.jpg")
    with ThreadPoolExecutor(max_workers=1) as other:
        assert other.submit(lambda: storage.connection).result() is not storage.connection


def test_a_storage_that_has_signed_can_be_pickled(storage):
    storage.url("a.jpg")
    assert pickle.loads(pickle.dumps(storage)).url("a.jpg")
