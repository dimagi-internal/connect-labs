"""Field discovery, scoping, the service + audit trail, the MCP gates, the page."""

import hashlib
import json
from datetime import date, timedelta
from unittest import mock

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.labs.access import scopes
from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
from connect_labs.labsdata import engine, fields, scope, service, spaces
from connect_labs.labsdata.scope import Opportunity, ScopeError

pytestmark = pytest.mark.django_db

OPP = Opportunity(id=911, name="Opp F", llo="LLO F")


def _visit(n, form):
    return RawVisitCache(
        opportunity_id=OPP.id,
        pipeline_id=USER_VISITS_RAW_SLOT,
        visit_count=50,
        expires_at=timezone.now() + timedelta(hours=1),
        visit_id=f"v{n}",
        username="flw",
        visit_date=date(2026, 9, 1) + timedelta(days=n % 20),
        deliver_unit="Follow-up",
        form_json=form,
    )


@built_once
def forms():
    rows = []
    for n in range(40):
        rows.append(
            _visit(
                n,
                {
                    "@xmlns": "http://openrosa.org/formdesigner/x",
                    "form": {
                        "birth": {"place": ["hospital", "home", "clinic"][n % 3]},
                        "mother_name": f"Person {n}",  # unique per visit: never shown
                        "rare": "once" if n == 0 else "usual",  # one value seen once: never shown
                        "weights": [{"w": 1000 + n}, {"w": 1100 + n}],
                        "note": "" if n % 2 else "x",
                    },
                    "meta": {"instanceID": f"uuid-{n}"},
                },
            )
        )
    RawVisitCache.objects.bulk_create(rows)


def _field(described, path):
    return next(f for f in described["fields"] if f["path"] == path)


def test_categorical_values_shown_identifiers_suppressed(forms):
    d = fields.describe_fields([OPP])
    assert d["sampled_visits"] == 40
    place = _field(d, "form.birth.place")
    assert {v["value"] for v in place["values"]} == {"hospital", "home", "clinic"}
    assert place["sql"] == "form_json #>> '{form,birth,place}'"
    assert place["filled_pct"] == 100.0
    assert "values" not in _field(d, "form.mother_name")
    assert "values" not in _field(d, "form.rare")
    assert _field(d, "form.note")["filled_pct"] == 50.0
    assert "jsonb_array_elements" in _field(d, "form.weights.[].w")["sql"]
    assert not any(f["path"].startswith("@") for f in d["fields"])


def test_one_visit_repeating_a_value_cannot_reveal_it():
    # Visit 0 repeats a rare value six times in a repeat group; every other visit
    # carries the common one. Counted per leaf, "Rare" would clear MIN_VALUE_COUNT.
    rows = [_visit(0, {"form": {"kids": [{"surname": "Rare"}] * 6}})]
    rows += [_visit(n, {"form": {"kids": [{"surname": "Common"}]}}) for n in range(1, 10)]
    RawVisitCache.objects.bulk_create(rows)
    field = _field(fields.describe_fields([OPP]), "form.kids.[].surname")
    assert "values" not in field
    assert field["distinct_in_sample"] == 2


def test_field_search_matches_paths_and_values(forms):
    d = fields.search_fields(fields.describe_fields([OPP]), "hospital")
    assert [f["path"] for f in d["fields"]] == ["form.birth.place"]


def test_an_agent_without_clearance_searches_structure_only(forms):
    from connect_labs.labs import canopy_panel

    def paths(text, cleared):
        clearance = canopy_panel.Clearance(cleared, "")
        with (
            mock.patch.object(scope, "resolve", return_value=[OPP]),
            mock.patch.object(canopy_panel, "call_sensitive_data_clearance", return_value=clearance),
            mock.patch("connect_labs.labsdata.worker_names.refresh"),
        ):
            space = spaces.generate(_caller(), [OPP.id])
            out = service.describe(_caller(), space, field_search=text, for_agent=True, include_registries=False)
        return [f["path"] for f in out["fields"]]

    assert paths("hospital", cleared=True) == ["form.birth.place"]
    assert paths("hospital", cleared=False) == []
    assert paths("place", cleared=False) == ["form.birth.place"]


def test_cache_status(forms):
    [s] = fields.cache_status([OPP])
    assert s["cached_visits"] == 40 and s["llo"] == "LLO F"
    # 40 rows under a label of 50: a copy that lost rows after it was written.
    assert s["complete"] is False


def test_warming_replaces_a_short_copy(forms):
    """A short slot reads as cached, so warming used to skip it and the space kept
    querying the partial copy for as long as it lived."""
    analysis = mock.MagicMock()
    analysis.backend.fetch_raw_visits.return_value = [{}] * 50
    with (
        mock.patch.object(service, "_token", return_value="t"),
        mock.patch("connect_labs.labs.analysis.pipeline.AnalysisPipeline", return_value=analysis),
    ):
        assert service.missing_visits([OPP]) == [OPP.id]
        report = []
        service.warm(scopes.Caller(access_token="t"), [OPP], budget_seconds=60, on_done=report.append)
    assert report == [{"opportunity_id": OPP.id, "loaded_visits": 50}]


def _caller():
    return scopes.Caller(access_token="t")


def test_resolve_refuses_an_unheld_opportunity():
    with (
        mock.patch.object(scopes, "opportunity_ids", return_value={1, 2}),
        mock.patch.object(scope, "directory", return_value={}),
    ):
        assert [o.id for o in scope.resolve(_caller(), [2, 1])] == [1, 2]
        with pytest.raises(ScopeError) as e:
            scope.resolve(_caller(), [1, 3])
    assert e.value.code == "not_held" and "3" in e.value.message


def test_resolve_unknowable_is_not_empty():
    with mock.patch.object(scopes, "opportunity_ids", side_effect=scopes.ScopesUnavailable()):
        with pytest.raises(ScopeError) as e:
            scope.resolve(_caller(), [1])
    assert e.value.code == "scopes_unavailable"


def test_resolve_bounds():
    with pytest.raises(ScopeError) as nothing:
        scope.resolve(_caller(), [])
    assert nothing.value.code == "no_opportunities"
    with pytest.raises(ScopeError) as too_many:
        scope.resolve(_caller(), list(range(scope.MAX_OPPORTUNITIES + 1)))
    assert too_many.value.code == "too_many_opportunities"


def test_directory_names_and_llo():
    tree = {
        "organizations": [{"slug": "llo-f", "name": "LLO F"}],
        "opportunities": [{"id": 911, "name": "Opp F", "organization": "llo-f"}],
    }
    with mock.patch.object(scope, "_org_tree", return_value=tree):
        assert scope.directory(_caller()) == {911: OPP}


def test_query_writes_the_audit_trail(forms):
    from connect_labs.audit_trail.models import AuditEvent

    with mock.patch.object(scope, "resolve", return_value=[OPP]):
        out = service.query(_caller(), spaces.generate(_caller(), [OPP.id]), "SELECT COUNT(*) FROM visits")
    assert out["rows"] == [[40]]
    event = AuditEvent.objects.filter(resource_type=service.RESOURCE_TYPE).latest("id")
    assert event.opportunity_id == OPP.id and event.record_count == 1
    # A hash, never the SQL: a query can hold a name or an answer as a literal.
    assert "sql" not in event.metadata
    assert event.metadata["sql_sha256"] == hashlib.sha256(b"SELECT COUNT(*) FROM visits").hexdigest()
    # What a slow query needs to be explained later, when the SQL is only a hash.
    assert event.metadata["elapsed_ms"] >= 0
    assert event.metadata["form_unpacks"] == 0 and event.metadata["relations"] == ["visits"]
    assert event.metadata["semantic"] == "none" and "refused_relations" not in event.metadata


def test_a_query_that_breaks_is_in_the_audit_trail_too(forms):
    """Whatever stopped it, the statement may have read visits: no way out goes unrecorded."""
    from connect_labs.audit_trail.models import AuditEvent

    with (
        mock.patch.object(scope, "resolve", return_value=[OPP]),
        mock.patch.object(engine, "_read", side_effect=RuntimeError("Jane Invented")),
    ):
        space = spaces.generate(_caller(), [OPP.id])
        for call in (service.query, service.explain):
            before = AuditEvent.objects.filter(resource_type=service.RESOURCE_TYPE).count()
            with pytest.raises(RuntimeError):
                call(_caller(), space, "SELECT COUNT(*) FROM visits")
            events = AuditEvent.objects.filter(resource_type=service.RESOURCE_TYPE)
            assert events.count() == before + 1
            event = events.latest("id")
            assert event.outcome == "failure" and event.metadata["error"] == "internal"
            assert "Jane" not in str(event.metadata)


def test_a_refused_relation_is_recorded_as_its_family_never_its_name(forms):
    """`table_not_allowed` alone cannot say whether an agent reached for the semantic layer. The
    family says so; the name itself is the caller's text, even behind one of labs' prefixes."""
    from connect_labs.audit_trail.models import AuditEvent

    sql = (
        "SELECT form_json #>> '{form,a}' FROM visits JOIN sem_indicators ON true JOIN t_jane ON true JOIN doe ON true"
    )
    with mock.patch.object(scope, "resolve", return_value=[OPP]):
        with pytest.raises(engine.QueryError) as e:
            service.query(_caller(), spaces.generate(_caller(), [OPP.id]), sql)
    assert e.value.code == "table_not_allowed"
    meta = AuditEvent.objects.filter(resource_type=service.RESOURCE_TYPE).latest("id").metadata
    assert meta["refused_relations"] == ["other", "sem_*", "t_*"] and meta["relations"] == ["visits"]
    assert meta["form_unpacks"] == 1 and meta["elapsed_ms"] >= 0
    assert "jane" not in str(meta) and "doe" not in str(meta)


@pytest.mark.parametrize(
    "semantic, not_offered, expected",
    [
        (mock.Mock(names=("sem_baby", "sem_indicators")), [], "offered"),
        (None, [{"semantic_registry": True, "reason": "x"}], "not_offered"),
        (None, [{"alias": "p", "reason": "x"}], "none"),
    ],
)
def test_the_audit_row_says_whether_the_governed_measures_were_there(semantic, not_offered, expected):
    selection = mock.Mock(semantic=semantic, not_offered=not_offered, relations=[])
    assert service._cost_signal("SELECT 1 FROM visits", selection)["semantic"] == expected


def test_tools_are_registered_gated_and_resolved():
    from connect_labs.labs.canopy import PAGE_SCOPES, SCOPE_TOOLS
    from connect_labs.mcp import token_scopes, visit_access
    from connect_labs.mcp.tool_registry import _REGISTRY

    for name in ("explorer_describe", "explorer_query", "data_describe", "data_query", "data_visits"):
        assert name in _REGISTRY
        assert name in token_scopes.USERVISIT_DATA_TOOLS
        assert name in token_scopes.GENERATED_ONLY_TOOLS
        assert visit_access.RESOLVERS[name](None, {"opportunity_ids": [5, "6"]}) == [5, 6]
    for name in ("data_describe", "data_query", "data_visits", "data_validate", "data_workflow_context"):
        assert name in SCOPE_TOOLS["data:read"]
    # scout-queries' names stay registered but are not handed to canopy agents.
    assert not {"explorer_describe", "explorer_query", "explorer_validate"} & SCOPE_TOOLS["data:read"]
    assert visit_access.RESOLVERS["data_query"](None, {}) is None
    assert PAGE_SCOPES["labsdata:index"] == ("data:read",)
    assert "data:read" in PAGE_SCOPES["labs:workflow:run"]


def test_page_and_api(client, django_user_model, forms):
    user = django_user_model.objects.create_user(username="explorer-test", password="x")
    client.force_login(user)
    with mock.patch.object(scope, "directory", return_value={OPP.id: OPP}):
        page = client.get(f"/labs/data/?opps={OPP.id}")
        old = client.get(f"/labs/explorer/?opps={OPP.id}")
    assert page.status_code == 200
    assert b"<h1" in page.content and b">Data</h1>" in page.content and b"Opp F" in page.content
    assert old.status_code == 302 and old["Location"] == f"/labs/data/?opps={OPP.id}"

    with mock.patch.object(scope, "resolve", return_value=[OPP]):
        ok = client.post(
            "/labs/data/api/query/",
            json.dumps({"opportunity_ids": [OPP.id], "sql": "SELECT COUNT(*) AS n FROM visits"}),
            content_type="application/json",
        )
        bad = client.post(
            "/labs/data/api/query/",
            json.dumps({"opportunity_ids": [OPP.id], "sql": "SELECT * FROM users_user"}),
            content_type="application/json",
        )
    assert ok.status_code == 200 and ok.json()["rows"] == [[40]]
    assert bad.status_code == 400 and bad.json()["error"] == "table_not_allowed"
    assert bad.json()["recovery_action"] == "use_allowed_relations"

    with mock.patch.object(scope, "resolve", side_effect=ScopeError("not_held", "no")):
        denied = client.post(
            "/labs/data/api/describe/", json.dumps({"opportunity_ids": [1]}), content_type="application/json"
        )
    assert denied.status_code == 403


@pytest.mark.parametrize("route, field", [("query", "max_rows"), ("explain", "max_rows"), ("drill", "column")])
@pytest.mark.parametrize("value", ["abc", [1]])
def test_a_number_that_is_not_one_is_refused(client, django_user_model, route, field, value):
    client.force_login(django_user_model.objects.create_user(username="number-test", password="x"))
    body = {"opportunity_ids": [OPP.id], "sql": "SELECT COUNT(*) FROM visits", field: value}
    with mock.patch.object(scope, "resolve", return_value=[OPP]):
        answer = client.post(f"/labs/data/api/{route}/", json.dumps(body), content_type="application/json")
    assert answer.status_code == 400
    assert answer.json()["error"] == "bad_number" and field in answer.json()["message"]


class TestTheHeaderOnTheDataPage:
    """The labs context selector says honestly whether this page used it (labs/chrome.py)."""

    def _request(self, query="", context=None):
        from django.test import RequestFactory

        request = RequestFactory().get(f"/labs/data/{query}")
        request.labs_context = context or {}
        return request

    def test_a_space_does_not_use_the_context(self):
        from connect_labs.labs.chrome import NOT_USED
        from connect_labs.labsdata.views import header_chrome

        chrome = header_chrome(self._request(context={"opportunity_id": 2166}), space=True)
        assert chrome.labs_context == NOT_USED

    def test_a_url_selection_does_not_use_the_context(self):
        from connect_labs.labs.chrome import NOT_USED
        from connect_labs.labsdata.views import header_chrome

        chrome = header_chrome(self._request("?opps=911", context={"opportunity_id": 2166}), space=False)
        assert chrome.labs_context == NOT_USED

    def test_no_url_selection_starts_from_the_context(self):
        from connect_labs.labs.chrome import NOT_USED, STARTED_FROM
        from connect_labs.labsdata.views import header_chrome

        assert header_chrome(self._request(context={"program_id": 7}), space=False).labs_context == STARTED_FROM
        assert header_chrome(self._request(), space=False).labs_context == NOT_USED

    def test_the_page_renders_the_muted_header(self, client, django_user_model):
        client.force_login(django_user_model.objects.create_user(username="header-test", password="x"))
        with mock.patch.object(scope, "directory", return_value={OPP.id: OPP}):
            page = client.get(f"/labs/data/?opps={OPP.id}")
        assert page.status_code == 200
        assert b'data-testid="context-not-used"' in page.content


def _count(*opps):
    space = spaces.generate(_caller(), [o.id for o in opps])
    return service.query(_caller(), space, "SELECT COUNT(*) FROM visits")


@pytest.fixture
def two_held():
    other = Opportunity(id=912, name="Opp G", llo="LLO G")
    names = {o.id: o for o in (OPP, other)}
    with (
        mock.patch.object(scopes, "opportunity_ids", return_value=set(names)),
        mock.patch.object(scope, "directory", return_value=names),
    ):
        yield OPP, other


def _store(opp, n, django_capture_on_commit_callbacks):
    """Store ``n`` visits as a load from Connect does."""
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager
    from connect_labs.labs.analysis.config import AnalysisPipelineConfig

    manager = SQLCacheManager(opp.id, AnalysisPipelineConfig(grouping_key="username", fields=[]))
    with django_capture_on_commit_callbacks(execute=True):
        manager.store_raw_visits([{"id": i, "username": "flw"} for i in range(n)], n)


def test_a_query_says_when_the_visits_it_read_are_not_there(two_held, django_capture_on_commit_callbacks):
    """Editing generated visits clears the stored copy: the 0 that follows is not a count."""
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager

    for opp in two_held:
        _store(opp, 3, django_capture_on_commit_callbacks)
    whole = _count(*two_held)
    assert whole["rows"] == [[6]] and [r["state"] for r in whole["reads"]] == ["loaded", "loaded"]
    assert not any("INCOMPLETE" in n for n in whole.get("notes", []))
    loaded_at = whole["reads"][0]["read_at"]

    SQLCacheManager.delete_all_cache(OPP.id)
    part = _count(*two_held)
    assert part["rows"] == [[3]]
    gone, held = part["reads"]
    assert gone["opportunity_id"] == OPP.id and gone["state"] == "not_loaded" and gone["read_at"] is None
    assert gone["last_read_at"][:16] == loaded_at[:16]
    assert held["state"] == "loaded"
    note = part["notes"][0]
    assert note.startswith("INCOMPLETE") and "1 of 2" in note and str(OPP.id) in note and gone["last_read_at"] in note
    assert "load_missing" in note


def test_a_query_that_reads_no_visits_is_not_called_incomplete(two_held):
    out = service.query(_caller(), spaces.generate(_caller(), [OPP.id]), "SELECT 1")
    assert out["reads"][0]["state"] == "not_loaded" and out["reads"][0]["last_read_at"] is None
    assert not any("INCOMPLETE" in n for n in out.get("notes", []))


def test_a_copy_that_lost_rows_is_partial(forms, two_held):
    out = _count(OPP)
    assert out["reads"][0]["state"] == "partial" and "stored only in part" in out["notes"][0]


def test_an_opportunity_loaded_with_no_visits_is_whole_until_that_is_cleared(
    two_held, django_capture_on_commit_callbacks
):
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager

    _store(OPP, 0, django_capture_on_commit_callbacks)
    out = _count(OPP)
    assert out["rows"] == [[0]] and out["reads"][0]["state"] == "loaded" and out["reads"][0]["read_at"]
    assert not any("INCOMPLETE" in n for n in out.get("notes", []))
    SQLCacheManager.delete_all_cache(OPP.id)
    assert _count(OPP)["reads"][0]["state"] == "not_loaded"


@pytest.mark.parametrize("reloaded, state", [(False, "not_loaded"), (True, "reloading")])
def test_a_copy_cleared_while_the_query_runs_is_not_called_loaded(
    two_held, django_capture_on_commit_callbacks, reloaded, state
):
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager

    _store(OPP, 3, django_capture_on_commit_callbacks)
    run = service.engine.run_query

    def cleared_first(*args, **kwargs):
        SQLCacheManager.delete_all_cache(OPP.id)
        result = run(*args, **kwargs)
        if reloaded:
            _store(OPP, 3, django_capture_on_commit_callbacks)
        return result

    with mock.patch.object(service.engine, "run_query", cleared_first):
        out = _count(OPP)
    assert out["rows"] == [[0]] and out["reads"][0]["state"] == state
    assert out["notes"][0].startswith("INCOMPLETE")


def test_a_cte_named_visits_still_reads_visits(two_held):
    sql = "WITH visits AS (SELECT * FROM visits WHERE username = 'flw') SELECT COUNT(*) FROM visits"
    out = service.query(_caller(), spaces.generate(_caller(), [OPP.id]), sql)
    assert out["notes"][0].startswith("INCOMPLETE")


def test_the_missing_note_stays_short_over_many_opportunities():
    reads = [{"opportunity_id": i, "state": "not_loaded", "last_read_at": None} for i in range(100)]
    note = service._visits_missing_note(reads, ["visits"])
    assert "100 of 100" in note and "and 90 more" in note and "load_missing" in note and len(note) < 2_000


def test_a_copy_being_read_now_is_reloading(two_held):
    from django.db import connection

    from connect_labs.labs.analysis.backends.sql.single_flight import raw_rebuild_lock_key

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [raw_rebuild_lock_key(OPP.id, USER_VISITS_RAW_SLOT)])
    out = _count(*two_held)
    assert [r["state"] for r in out["reads"]] == ["reloading", "not_loaded"]
    assert "being reloaded now" in out["notes"][0]
