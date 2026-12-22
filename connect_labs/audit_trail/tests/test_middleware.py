import pytest
from django.http import HttpResponse, HttpResponseForbidden

from connect_labs.audit_trail import service
from connect_labs.audit_trail.middleware import AuditTrailMiddleware
from connect_labs.audit_trail.models import Action, AuditEvent, Outcome, Source


@pytest.mark.django_db
def test_view_events_flushed_with_envelope_and_status(rf, user):
    def view(request):
        service.record(Action.LIST, resource_type="task", record_count=2)
        return HttpResponse("ok")

    request = rf.get("/labs/tasks/", HTTP_USER_AGENT="pytest-agent", HTTP_X_FORWARDED_FOR="203.0.113.99, 10.1.2.3")
    request.user = user
    response = AuditTrailMiddleware(view)(request)
    assert response.status_code == 200

    event = AuditEvent.objects.get(action=Action.LIST)
    assert event.action == Action.LIST
    assert event.user_id == user.pk
    assert event.username == user.username
    assert event.source == Source.WEB
    # The load balancer's own (rightmost) entry, never the leftmost one the caller wrote.
    assert event.ip_address == "10.1.2.3"
    assert event.user_agent == "pytest-agent"
    assert event.path == "/labs/tasks/"
    assert event.status_code == 200
    assert event.request_id


@pytest.mark.django_db
def test_long_path_and_user_agent_reach_the_row_at_full_width(rf, user):
    """End-to-end through the real middleware: the producer hands over raw
    values and the row-boundary clamp is what bounds them."""
    limits = service._char_limits()
    request = rf.get("/labs/" + "a" * 500, HTTP_USER_AGENT="u" * 500)
    request.user = user
    AuditTrailMiddleware(lambda r: HttpResponse("ok"))(request)

    event = AuditEvent.objects.get(action=Action.PAGE_VIEW)
    assert len(event.path) == limits["path"]
    assert len(event.user_agent) == limits["user_agent"]


@pytest.mark.django_db
def test_403_records_access_denied(rf, user):
    def view(request):
        return HttpResponseForbidden("no")

    request = rf.get("/labs/secret/")
    request.user = user
    AuditTrailMiddleware(view)(request)

    event = AuditEvent.objects.get(action=Action.ACCESS_DENIED)
    assert event.outcome == Outcome.FAILURE
    assert event.status_code == 403
    assert event.path == "/labs/secret/"


@pytest.mark.django_db
def test_403_from_anonymous_is_not_recorded(rf):
    """Scanner traffic must not land in the access-denied record.

    §164.308(a)(1)(ii)(D) is about a known workforce member being refused; an
    anonymous 403 is a stranger. In prod every recorded denial over the first
    four days was unauthenticated — bare `/` hits and /admin/*.php probes —
    which is exactly the noise that makes the card unreadable.
    """
    from django.contrib.auth.models import AnonymousUser

    def view(request):
        return HttpResponseForbidden("no")

    request = rf.get("/admin/index.php")
    request.user = AnonymousUser()
    AuditTrailMiddleware(view)(request)

    assert not AuditEvent.objects.filter(action=Action.ACCESS_DENIED).exists()


@pytest.mark.django_db
def test_buffered_events_keep_their_own_timestamps(rf, user):
    """occurred_at is the time of the ACCESS, not of the flush.

    Under auto_now_add, bulk_create stamped every event in a request identically,
    so a request making hundreds of sequential API calls recorded them all as one
    instant and intra-request ordering was lost.
    """

    def view(request):
        service.record(Action.READ, resource_type="first")
        service.record(Action.READ, resource_type="second")
        return HttpResponse("ok")

    request = rf.get("/labs/thing/")
    request.user = user
    AuditTrailMiddleware(view)(request)

    first = AuditEvent.objects.get(resource_type="first")
    second = AuditEvent.objects.get(resource_type="second")
    assert first.occurred_at < second.occurred_at


@pytest.mark.django_db
def test_exception_still_flushes_buffer(rf, user):
    def view(request):
        service.record(Action.READ, resource_type="task", resource_id=7)
        raise RuntimeError("view blew up")

    request = rf.get("/labs/tasks/7/")
    request.user = user
    with pytest.raises(RuntimeError):
        AuditTrailMiddleware(view)(request)

    event = AuditEvent.objects.get(action=Action.READ)
    assert event.status_code == 500


@pytest.mark.django_db
def test_context_reset_after_request(rf, user):
    from connect_labs.audit_trail.context import get_audit_context

    def view(request):
        return HttpResponse("ok")

    request = rf.get("/")
    request.user = user
    AuditTrailMiddleware(view)(request)
    assert get_audit_context() is None


@pytest.mark.django_db
def test_page_view_carries_the_labs_context_it_was_viewed_in(rf, user):
    """Usage analytics attributes a page view to its scope from these columns;
    the organisation is a slug, so it rides in metadata."""

    def view(request):
        request.labs_context = {"opportunity_id": 812, "program_id": 25, "organization_id": "acme"}
        return HttpResponse("ok")

    request = rf.get("/labs/workflow/")
    request.user = user
    AuditTrailMiddleware(view)(request)

    event = AuditEvent.objects.get(action=Action.PAGE_VIEW)
    assert (event.opportunity_id, event.program_id) == (812, 25)
    assert event.metadata["organization_slug"] == "acme"
    assert set(event.metadata) == {"organization_slug", "duration_ms"}


# --- submit / error / duration: every app's use is counted, not only LabsRecord touches ---


@pytest.mark.django_db
def test_page_view_carries_its_duration(rf, user):
    request = rf.get("/labs/overview/")
    request.user = user
    AuditTrailMiddleware(lambda r: HttpResponse("ok"))(request)

    event = AuditEvent.objects.get(action=Action.PAGE_VIEW)
    assert isinstance(event.metadata["duration_ms"], int)
    assert event.metadata["duration_ms"] >= 0


@pytest.mark.django_db
def test_a_write_no_choke_point_saw_is_a_submit(rf, user):
    """An app with its own tables (supply chain, CEA ...) writes without LabsRecordAPIClient."""
    request = rf.post("/supply/items/new/", {"name": "x"})
    request.user = user
    AuditTrailMiddleware(lambda r: HttpResponse("ok"))(request)

    event = AuditEvent.objects.get(action=Action.SUBMIT)
    assert event.outcome == Outcome.SUCCESS
    assert event.status_code == 200
    assert event.path == "/supply/items/new/"
    assert event.metadata["method"] == "POST"
    assert "duration_ms" in event.metadata
    # The form's values are never recorded.
    assert "name" not in event.metadata and "x" not in str(event.metadata.values())


@pytest.mark.django_db
def test_a_refused_write_is_a_failed_submit(rf, user):
    request = rf.post("/supply/items/new/")
    request.user = user
    AuditTrailMiddleware(lambda r: HttpResponse("bad", status=400))(request)

    event = AuditEvent.objects.get(action=Action.SUBMIT)
    assert (event.outcome, event.status_code) == (Outcome.FAILURE, 400)


@pytest.mark.django_db
def test_a_write_the_choke_point_recorded_is_not_also_a_submit(rf, user):
    def view(request):
        service.record(Action.UPDATE, resource_type="task")
        return HttpResponse("ok")

    request = rf.post("/tasks/7/")
    request.user = user
    AuditTrailMiddleware(view)(request)

    assert AuditEvent.objects.filter(action=Action.UPDATE).count() == 1
    assert not AuditEvent.objects.filter(action=Action.SUBMIT).exists()


@pytest.mark.django_db
def test_a_write_that_only_fetched_from_connect_is_still_a_submit(rf, user):
    from connect_labs.labs.integrations.connect.export_client import _record_export_audit

    def view(request):
        _record_export_audit("/export/opportunity/7/user_data/", 3, None)
        return HttpResponse("ok")

    request = rf.post("/supply/items/new/")
    request.user = user
    AuditTrailMiddleware(view)(request)

    assert AuditEvent.objects.filter(action=Action.EXPORT).count() == 1
    assert AuditEvent.objects.filter(action=Action.SUBMIT).count() == 1


@pytest.mark.django_db
def test_a_403_write_is_access_denied_only(rf, user):
    request = rf.post("/supply/items/new/")
    request.user = user
    AuditTrailMiddleware(lambda r: HttpResponseForbidden("no"))(request)

    assert AuditEvent.objects.filter(action=Action.ACCESS_DENIED).count() == 1
    assert not AuditEvent.objects.filter(action=Action.SUBMIT).exists()


@pytest.mark.django_db
def test_an_anonymous_write_is_not_recorded(rf):
    from django.contrib.auth.models import AnonymousUser

    request = rf.post("/messaging/personalid/callback/")
    request.user = AnonymousUser()
    AuditTrailMiddleware(lambda r: HttpResponse("ok"))(request)

    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_gets_are_not_submits(rf, user):
    request = rf.get("/labs/workflow/api/1/rows/")
    request.user = user
    AuditTrailMiddleware(lambda r: HttpResponse("{}", content_type="application/json"))(request)

    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_a_server_error_records_the_class_never_the_message(rf, user):
    middleware = AuditTrailMiddleware(lambda r: None)

    def view(request):
        # What Django's handler does: process_exception, then a 500 response.
        middleware.process_exception(request, KeyError("a patient name"))
        return HttpResponse("oops", status=500)

    middleware.get_response = view
    request = rf.post("/labs/cea/scenarios/save/")
    request.user = user
    middleware(request)

    event = AuditEvent.objects.get(action=Action.ERROR)
    assert (event.outcome, event.status_code) == (Outcome.FAILURE, 500)
    assert event.metadata["error_class"] == "KeyError"
    assert "patient" not in str(event.metadata)
    assert not AuditEvent.objects.filter(action=Action.SUBMIT).exists()


@pytest.mark.django_db
def test_an_escaped_exception_records_an_error_too(rf, user):
    def view(request):
        raise RuntimeError("view blew up")

    request = rf.get("/labs/pulse/")
    request.user = user
    with pytest.raises(RuntimeError):
        AuditTrailMiddleware(view)(request)

    event = AuditEvent.objects.get(action=Action.ERROR)
    assert event.metadata["error_class"] == "RuntimeError"
    assert "blew" not in str(event.metadata)
