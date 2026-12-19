"""Version history for render code (workflow/render_code_versions.py, WorkflowDataAccess.save_render_code).

Every save appends an immutable version and moves the head the runner reads; a stale save is
refused, not applied; a rollback is a new version that copies an old one; the number never goes
backwards (the web editor used to write version=1 on every save).
"""

from types import SimpleNamespace
from unittest import mock

import pytest

from connect_labs.labs.models import LocalLabsRecord
from connect_labs.workflow import render_code_versions as rcv

DEF = 4644


class FakeLabsApi:
    """In-memory LabsRecords: enough of LabsRecordAPIClient for render code."""

    def __init__(self, *, refuse_filters=False):
        self.records: dict[int, dict] = {}
        self.next_id = 100
        self.refuse_filters = refuse_filters
        self.get_calls = []

    def _wrap(self, row, model_class=None):
        return (model_class or LocalLabsRecord)(dict(row))

    def get_records(self, experiment=None, type=None, model_class=None, **filters):
        self.get_calls.append({"type": type, **filters})
        if filters and self.refuse_filters:
            raise RuntimeError("lookup refused")
        rows = [r for r in self.records.values() if r["experiment"] == experiment and r["type"] == type]
        if "definition_id__iexact" in filters:
            rows = [r for r in rows if str(r["data"].get("definition_id")) == filters["definition_id__iexact"]]
        return [self._wrap(r, model_class) for r in rows]

    def create_record(self, experiment, type, data, **kwargs):
        self.next_id += 1
        row = {"id": self.next_id, "experiment": experiment, "type": type, "data": dict(data), "opportunity_id": 1973}
        self.records[self.next_id] = row
        return self._wrap(row)

    def update_record(self, record_id, experiment, type, data, **kwargs):
        row = self.records[record_id]
        row["data"] = dict(data)
        return self._wrap(row)

    def of_type(self, type_):
        return [r for r in self.records.values() if r["type"] == type_]


def _wda(api=None):
    from connect_labs.workflow.data_access import WorkflowDataAccess

    wda = WorkflowDataAccess(access_token="tok", opportunity_id=1973)
    wda.labs_api = api or FakeLabsApi()
    wda.user = SimpleNamespace(username="amina")
    # The definition's render_code_id pointer is repointed after a save; not under test here.
    wda.get_definition = mock.Mock(return_value=None)
    return wda


def test_every_save_appends_a_version_and_moves_the_head():
    wda = _wda()
    first = wda.save_render_code(DEF, "function WorkflowUI(){return 1}", note="first", source="web")
    second = wda.save_render_code(DEF, "function WorkflowUI(){return 2}", expected_version=1, source="web")

    assert (first.version, second.version) == (1, 2)
    head = wda.get_render_code(DEF)
    assert head.component_code == "function WorkflowUI(){return 2}" and head.version == 2
    assert head.data["sha256"] == rcv.sha256_of("function WorkflowUI(){return 2}")
    versions = wda.list_render_code_versions(DEF)
    assert [v.number for v in versions] == [2, 1]
    v1 = rcv.describe(versions[1], with_code=True)
    assert v1["author"] == "amina" and v1["note"] == "first" and v1["source"] == "web"
    assert v1["component_code"] == "function WorkflowUI(){return 1}"
    assert len(wda.labs_api.of_type("workflow_render_code")) == 1, "the head is updated, never duplicated"


def test_a_stale_save_is_refused_and_writes_nothing():
    wda = _wda()
    wda.save_render_code(DEF, "a")
    wda.save_render_code(DEF, "b", expected_version=1)
    before = {k: dict(v["data"]) for k, v in wda.labs_api.records.items()}

    with pytest.raises(rcv.RenderCodeVersionConflict) as exc:
        wda.save_render_code(DEF, "c", expected_version=1)

    assert (exc.value.current, exc.value.expected) == (2, 1)
    assert {k: v["data"] for k, v in wda.labs_api.records.items()} == before


def test_the_live_code_before_history_began_is_kept_as_a_baseline():
    api = FakeLabsApi()
    api.create_record(
        "workflow", "workflow_render_code", {"definition_id": DEF, "component_code": "OLD", "version": 3}
    )
    wda = _wda(api)

    saved = wda.save_render_code(DEF, "NEW")

    assert saved.version == 4
    by_number = {v.number: v for v in wda.list_render_code_versions(DEF)}
    assert by_number[3].component_code == "OLD" and by_number[3].data["source"] == "baseline"
    assert by_number[4].component_code == "NEW"


def test_the_number_never_goes_backwards_after_the_old_reset_to_one():
    """The web editor wrote version=1 on every save; a head reset that way must not reuse numbers."""
    wda = _wda()
    for code in ("a", "b", "c"):
        wda.save_render_code(DEF, code)
    head = wda.get_render_code(DEF)
    wda.labs_api.records[head.id]["data"]["version"] = 1  # what the old endpoint left behind

    assert wda.save_render_code(DEF, "d").version == 4


def test_an_explicit_version_from_an_old_caller_is_ignored():
    wda = _wda()
    wda.save_render_code(DEF, "a", version=1)
    assert wda.save_render_code(DEF, "b", version=1).version == 2


def test_rollback_is_a_new_version_that_copies_the_old_one():
    wda = _wda()
    wda.save_render_code(DEF, "good")
    wda.save_render_code(DEF, "broken", expected_version=1)

    restored = wda.rollback_render_code(DEF, 1, expected_version=2)

    assert restored.version == 3
    assert wda.get_render_code(DEF).component_code == "good"
    v3 = wda.get_render_code_version(DEF, 3)
    assert v3.data["source"] == "rollback" and v3.data["restores_version"] == 1
    assert [v.number for v in wda.list_render_code_versions(DEF)] == [3, 2, 1], "history only grows"


def test_rollback_to_a_missing_version_or_from_a_stale_one_is_refused():
    wda = _wda()
    wda.save_render_code(DEF, "a")
    with pytest.raises(rcv.RenderCodeVersionNotFound):
        wda.rollback_render_code(DEF, 9)
    wda.save_render_code(DEF, "b")
    with pytest.raises(rcv.RenderCodeVersionConflict):
        wda.rollback_render_code(DEF, 1, expected_version=1)


def test_render_code_is_looked_up_by_the_server_not_scanned():
    wda = _wda()
    wda.save_render_code(DEF, "mine")
    wda.labs_api.create_record("workflow", "workflow_render_code", {"definition_id": 9, "component_code": "other"})
    wda.labs_api.get_calls.clear()

    assert wda.get_render_code(DEF).component_code == "mine"
    assert wda.labs_api.get_calls == [{"type": "workflow_render_code", "definition_id__iexact": str(DEF)}]


def test_a_refused_server_filter_falls_back_to_the_full_list_filtered_here():
    api = FakeLabsApi(refuse_filters=True)
    api.create_record("workflow", "workflow_render_code", {"definition_id": 9, "component_code": "other"})
    api.create_record("workflow", "workflow_render_code", {"definition_id": DEF, "component_code": "mine"})
    wda = _wda(api)

    assert wda.get_render_code(DEF).component_code == "mine"


def test_versions_of_other_workflows_are_not_listed():
    wda = _wda()
    wda.save_render_code(DEF, "mine")
    wda.save_render_code(9, "other")
    assert [v.component_code for v in wda.list_render_code_versions(DEF)] == ["mine"]


def test_next_number_and_describe():
    assert rcv.next_number(None, []) == 1
    assert rcv.next_number(1, [5, 2]) == 6
    record = SimpleNamespace(id=7, data={"number": 2, "component_code": "x", "note": "why"})
    out = rcv.describe(record)
    assert out["number"] == 2 and out["sha256"] == rcv.sha256_of("x") and "component_code" not in out
    assert rcv.clean_note("y" * 900) == "y" * rcv.MAX_NOTE
