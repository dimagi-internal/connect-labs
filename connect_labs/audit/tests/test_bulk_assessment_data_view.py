"""Tests for ExperimentBulkAssessmentDataView's bulk_primary_flw_name field.

The bulk assessment page's header used to show the FLW's raw Connect username
(e.g. a connect_id) instead of their display name, because the primary-FLW
summary only threaded through `bulk_primary_username` — unlike the per-assessment
rows, which already resolve names via `flw_names.get(username, username)`.
"""

import csv
import io
import time

from canopy_sdk.testing.built_once import built_once
from django.test import Client


@built_once
def labs_client(db):
    """Django test client with a valid labs session and authenticated user."""
    from connect_labs.users.models import User

    user, _ = User.objects.update_or_create(
        username="testuser",
        defaults={"email": "testuser@example.com"},
    )
    client = Client(enforce_csrf_checks=False)
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {
        "access_token": "test-token-abc",
        "expires_at": time.time() + 3600,
        "user_profile": {"username": "testuser", "id": 42, "email": "testuser@example.com"},
    }
    session.save()
    return client


def _make_session(username):
    from connect_labs.audit.models import AuditSessionRecord

    return AuditSessionRecord(
        {
            "id": 5456,
            "experiment": "audit",
            "type": "AuditSession",
            "opportunity_id": 1973,
            "labs_record_id": None,
            "data": {
                "opportunity_id": 1973,
                "visit_ids": [111],
                "related_fields": [],
                "visit_results": {},
                "visit_images": {
                    "111": [
                        {
                            "blob_id": "b1",
                            "name": "img1.jpg",
                            "question_id": "form/photo",
                            "username": username,
                            "visit_date": "2026-06-22T10:00:00Z",
                            "entity_name": "Child A",
                        }
                    ]
                },
            },
        }
    )


def test_bulk_primary_flw_name_resolves_via_flw_names(labs_client, monkeypatch):
    from connect_labs.audit import views

    username = "26a4b2fb1c4d2f260c5e"
    session = _make_session(username)

    class FakeDataAccess:
        def __init__(self, *a, **k):
            pass

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "EHA-PRE-RCT Connect-CHC 2026"}

        def get_flw_names(self, opportunity_id):
            return {username: "Jane Doe"}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {}

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            return self.get_prior_audited_images(opportunity_id, exclude_session_id)

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)

    response = labs_client.get(f"/audit/api/{session.id}/bulk-data/")
    data = response.json()

    assert data["bulk_primary_username"] == username
    assert data["bulk_primary_flw_name"] == "Jane Doe"


def test_response_includes_visit_clusters_for_client_side_duplicate_tagging(labs_client, monkeypatch):
    """The bulk assessment page pre-tags images in a duplicate grouping as
    'Duplicate/Fake' on load (client-side) -- it needs visit_clusters in the
    same response as the assessments to do that without a second fetch."""
    from connect_labs.audit import views

    username = "flw1"
    session = _make_session(username)
    session.data["visit_clusters"] = [{"group_id": "g1", "visit_ids": [111, 112], "image_count": 2}]

    class FakeDataAccess:
        def __init__(self, *a, **k):
            pass

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "EHA-PRE-RCT Connect-CHC 2026"}

        def get_flw_names(self, opportunity_id):
            return {}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {}

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            return self.get_prior_audited_images(opportunity_id, exclude_session_id)

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)

    response = labs_client.get(f"/audit/api/{session.id}/bulk-data/")
    data = response.json()

    assert data["visit_clusters"] == [{"group_id": "g1", "visit_ids": [111, 112], "image_count": 2}]


def test_response_defaults_visit_clusters_to_empty_list_when_absent(labs_client, monkeypatch):
    from connect_labs.audit import views

    session = _make_session("flw1")

    class FakeDataAccess:
        def __init__(self, *a, **k):
            pass

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "EHA-PRE-RCT Connect-CHC 2026"}

        def get_flw_names(self, opportunity_id):
            return {}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {}

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            return self.get_prior_audited_images(opportunity_id, exclude_session_id)

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)

    response = labs_client.get(f"/audit/api/{session.id}/bulk-data/")
    assert response.json()["visit_clusters"] == []


def test_assessment_case_info_passes_through_when_already_stored(labs_client, monkeypatch):
    """New audit sessions store child_name/childs_dob/household_name directly on
    each visit_images entry — they should reach the assessment unchanged, no
    backfill needed."""
    from connect_labs.audit import views

    username = "26a4b2fb1c4d2f260c5e"
    session = _make_session(username)
    session.data["visit_images"]["111"][0]["child_name"] = "Aliyu Musa"
    session.data["visit_images"]["111"][0]["childs_dob"] = "2024-06-10"
    session.data["visit_images"]["111"][0]["household_name"] = "Musa Household"

    class FakeDataAccess:
        def __init__(self, *a, **k):
            pass

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "EHA-PRE-RCT Connect-CHC 2026"}

        def get_flw_names(self, opportunity_id):
            return {}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {}

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            return self.get_prior_audited_images(opportunity_id, exclude_session_id)

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)

    response = labs_client.get(f"/audit/api/{session.id}/bulk-data/")
    data = response.json()

    assert data["assessments"][0]["child_name"] == "Aliyu Musa"
    assert data["assessments"][0]["childs_dob"] == "2024-06-10"
    assert data["assessments"][0]["household_name"] == "Musa Household"
    assert data["assessments"][0]["prior_audited"] is False


def test_assessment_case_info_backfills_for_legacy_sessions(labs_client, monkeypatch):
    """Sessions created before additional_case_info was captured have none
    stored on visit_images. The view should backfill via a bulk visit fetch
    that INCLUDES form_json (unlike entity_id's skip_form_json=True backfill --
    these fields live inside the form, not a base RawVisitCache column), matching
    on visit_id even though the cache backend returns it as a string (CharField)
    while the assessment's visit_id is an int."""
    from connect_labs.audit import views

    username = "26a4b2fb1c4d2f260c5e"
    session = _make_session(username)  # no case info on the stored image

    class FakePipeline:
        def visits_for_display(self, opportunity_id, visit_ids, skip_form_json=False):
            assert 111 in visit_ids
            assert skip_form_json is False
            return [
                {
                    "id": "111",  # string id, like RawVisitCache
                    "form_json": {
                        "form": {
                            "additional_case_info": {
                                "child_name": "Aliyu Musa",
                                "childs_dob": "2024-06-10",
                                "household_name": "Musa Household",
                            }
                        }
                    },
                }
            ]

    class FakeDataAccess:
        def __init__(self, *a, **k):
            self.pipeline = FakePipeline()

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "EHA-PRE-RCT Connect-CHC 2026"}

        def get_flw_names(self, opportunity_id):
            return {}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {}

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            return self.get_prior_audited_images(opportunity_id, exclude_session_id)

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)

    response = labs_client.get(f"/audit/api/{session.id}/bulk-data/")
    data = response.json()

    assert data["assessments"][0]["child_name"] == "Aliyu Musa"
    assert data["assessments"][0]["childs_dob"] == "2024-06-10"
    assert data["assessments"][0]["household_name"] == "Musa Household"


def test_bulk_primary_flw_name_falls_back_to_username_when_unresolved(labs_client, monkeypatch):
    """If the FLW name lookup doesn't have an entry, fall back to the raw
    username — same behavior as the per-assessment flw_name field."""
    from connect_labs.audit import views

    username = "26a4b2fb1c4d2f260c5e"
    session = _make_session(username)

    class FakeDataAccess:
        def __init__(self, *a, **k):
            pass

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "EHA-PRE-RCT Connect-CHC 2026"}

        def get_flw_names(self, opportunity_id):
            return {}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {}

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            return self.get_prior_audited_images(opportunity_id, exclude_session_id)

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)

    response = labs_client.get(f"/audit/api/{session.id}/bulk-data/")
    data = response.json()

    assert data["bulk_primary_flw_name"] == username


def test_prior_audited_fields_present(labs_client, monkeypatch):
    from connect_labs.audit import views

    username = "26a4b2fb1c4d2f260c5e"
    session = _make_session(username)

    class FakeDataAccess:
        def __init__(self, *a, **k):
            pass

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "Readers"}

        def get_flw_names(self, opportunity_id):
            return {}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {
                "111:b1": {
                    "result": "fail",
                    "session_id": 9,
                    "session_title": "Old",
                    "completed_at": "2026-05-01T00:00:00Z",
                }
            }

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            # Honour `pairs` rather than ignoring it: the view now asks only about
            # its own images, so a stub that returned everything regardless would
            # pass even if the view stopped requesting the key it then renders.
            wanted = {f"{v}:{b}" for v, b in pairs}
            full = self.get_prior_audited_images(opportunity_id, exclude_session_id)
            return {k: val for k, val in full.items() if k in wanted}

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)

    response = labs_client.get(f"/audit/api/{session.id}/bulk-data/")
    a = response.json()["assessments"][0]
    assert a["prior_audited"] is True
    assert a["prior_result"] == "fail"
    assert a["prior_session_date"] == "2026-05-01"


def test_csv_export_resolves_xform_id_when_visit_batch_returns_string_ids(labs_client, monkeypatch):
    """ExperimentBulkAssessmentExportCSVView builds xform_id_by_visit from
    get_visits_batch's results and looks it up by assessment["visit_id"] (an int).
    On a warm SQL cache, get_visits_batch returns visits with str ids
    (RawVisitCache.visit_id is a CharField) -- the lookup must normalize to str
    on both sides or it silently blanks the CommCareHQ Form URL column."""
    from connect_labs.audit import link_helpers, views

    username = "26a4b2fb1c4d2f260c5e"
    session = _make_session(username)

    class FakeDataAccess:
        def __init__(self, *a, **k):
            self.access_token = "test-token-abc"

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "EHA-PRE-RCT Connect-CHC 2026"}

        def get_flw_names(self, opportunity_id):
            return {}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {}

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            return self.get_prior_audited_images(opportunity_id, exclude_session_id)

        def get_visits_batch(self, visit_ids, opportunity_id):
            assert 111 in visit_ids
            # String id, like a warm RawVisitCache hit, while visit_ids (above) are ints.
            return [{"id": "111", "xform_id": "xform-abc-123"}]

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)
    monkeypatch.setattr(
        link_helpers,
        "fetch_opportunity_metadata",
        lambda access_token, opportunity_id: {
            "cc_domain": "eha-clinics-reach",
            "raw": {"deliver_app": {"hq_server": {"url": "https://www.commcarehq.org"}}},
        },
    )

    response = labs_client.get(f"/audit/api/{session.id}/bulk-data/export/")
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv"

    rows = list(csv.reader(io.StringIO(response.content.decode())))
    assert rows[0] == ["Filename", "Visit Date", "#", "CommCareHQ Form URL"]
    assert rows[1][0] == "img1.jpg"
    assert rows[1][3] == "https://www.commcarehq.org/a/eha-clinics-reach/reports/form_data/xform-abc-123/"


def test_visit_results_returns_complete_stored_structure_not_a_flattened_view(labs_client, monkeypatch):
    """Regression: prior per-image assessments must survive the next save.

    The page hydrates its `visitResults` from this key and POSTs that object
    straight back, and both save endpoints assign it over
    session.data["visit_results"] wholesale. So whatever is omitted here is
    destroyed on the next Save Progress / Complete Review.

    This used to send {visit_id: "<visit-level result>"}, which is both the
    wrong shape (the page reads .result / .assessments off each entry) and
    empty in practice for image audits — per-image saves never set a
    visit-level result. Every save therefore started from {} and wiped every
    previously assessed image on the session.
    """
    from connect_labs.audit import views

    username = "flw1"
    session = _make_session(username)
    # Two images already assessed in an earlier sitting, one with notes.
    stored = {
        "111": {
            "assessments": {
                "b1": {
                    "question_id": "form/photo",
                    "result": "pass",
                    "notes": "looks fine",
                    "ai_result": "",
                    "ai_notes": "",
                },
                "b2": {
                    "question_id": "form/photo2",
                    "result": "fail",
                    "notes": "",
                    "ai_result": "",
                    "ai_notes": "",
                },
            }
        }
    }
    session.data["visit_results"] = stored

    class FakeDataAccess:
        def __init__(self, *a, **k):
            pass

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "EHA-PRE-RCT Connect-CHC 2026"}

        def get_flw_names(self, opportunity_id):
            return {}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {}

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            return self.get_prior_audited_images(opportunity_id, exclude_session_id)

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)

    data = labs_client.get(f"/audit/api/{session.id}/bulk-data/").json()

    # Round-trip safe: what the page will POST back still contains every
    # prior assessment, including ones whose image is not currently displayed.
    assert data["visit_results"] == stored

    entry = data["visit_results"]["111"]
    assert entry["assessments"]["b1"]["result"] == "pass"
    assert entry["assessments"]["b1"]["notes"] == "looks fine"
    assert entry["assessments"]["b2"]["result"] == "fail"


def test_visit_results_preserves_visit_level_result_alongside_assessments(labs_client, monkeypatch):
    """The page reads `visitResults[id]?.result` for the visit-level verdict,
    so that must survive as a field on the entry — not replace the entry."""
    from connect_labs.audit import views

    session = _make_session("flw1")
    session.data["visit_results"] = {
        "111": {
            "xform_id": "xform-abc-123",
            "result": "pass",
            "notes": "visit level note",
            "assessments": {"b1": {"question_id": "form/photo", "result": "pass", "notes": ""}},
        }
    }

    class FakeDataAccess:
        def __init__(self, *a, **k):
            pass

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "EHA"}

        def get_flw_names(self, opportunity_id):
            return {}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {}

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            return self.get_prior_audited_images(opportunity_id, exclude_session_id)

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)

    entry = labs_client.get(f"/audit/api/{session.id}/bulk-data/").json()["visit_results"]["111"]

    assert entry["result"] == "pass"
    assert entry["xform_id"] == "xform-abc-123"
    assert entry["assessments"]["b1"]["result"] == "pass"


def _bulk_image_urls(labs_client, monkeypatch, entry_extra):
    from connect_labs.audit import views

    session = _make_session("worker1")
    session.data["visit_images"]["111"][0].update(entry_extra)

    class FakeDataAccess:
        def __init__(self, *a, **k):
            pass

        def get_audit_session(self, session_id, opportunity_id=None):
            return session

        def get_opportunity_details(self, opportunity_id):
            return {"name": "Opp"}

        def get_flw_names(self, opportunity_id):
            return {}

        def get_prior_audited_images(self, opportunity_id, exclude_session_id=None):
            return {}

        def get_prior_audited_images_for(self, opportunity_id, pairs, exclude_session_id=None):
            return {}

        def close(self):
            pass

    monkeypatch.setattr(views, "AuditDataAccess", FakeDataAccess)
    data = labs_client.get(f"/audit/api/{session.id}/bulk-data/").json()
    return [a["image_url"] for a in data["assessments"]]


def test_image_url_is_the_connect_proxy_by_default(labs_client, monkeypatch):
    assert _bulk_image_urls(labs_client, monkeypatch, {}) == ["/audit/image/1973/b1/"]


def test_image_url_is_the_hq_proxy_for_an_hq_entry_and_keeps_blob_id(labs_client, monkeypatch):
    entry = {
        "image_source": "commcare_hq",
        "hq_xform_id": "0a1b2c3d-0000-4000-8000-000000000001",
        "hq_attachment_name": "img1.jpg",
        "hq_domain": "demo-domain",
    }
    (url,) = _bulk_image_urls(labs_client, monkeypatch, entry)
    assert url == "/audit/image/hq/1973/0a1b2c3d-0000-4000-8000-000000000001/img1.jpg/?domain=demo-domain"
