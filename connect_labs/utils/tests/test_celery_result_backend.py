"""Task results stay in the test process, so a machine with no Redis runs the same tests as CI."""

from celery.backends.cache import CacheBackend
from celery.result import AsyncResult

from config.celery_app import app


def test_results_are_kept_in_memory():
    backend = app.backend

    assert isinstance(backend, CacheBackend), type(backend)
    backend.store_result("result-backend-test", {"percent": 40}, "PROGRESS")
    assert AsyncResult("result-backend-test", app=app).info == {"percent": 40}
    assert AsyncResult("never-ran", app=app).state == "PENDING"
