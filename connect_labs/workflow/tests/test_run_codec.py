"""The columnar storage format for a saved run's snapshot (workflow/run_codec.py).

Two halves: the codec itself must be exact (every JSON value round-trips, marker
look-alikes included, legacy runs read unchanged), and the boundaries must hold --
every write of a workflow_run through the labs client stores the encoded form,
every record built from storage exposes the decoded form, and a read-modify-write
(rename, state merge) never silently re-inflates a run.
"""

from __future__ import annotations

import json
import random
from unittest.mock import MagicMock, patch

import httpx
import pytest

from connect_labs.labs.integrations.connect.api_client import LabsRecordAPIClient
from connect_labs.labs.models import LocalLabsRecord
from connect_labs.workflow.data_access import WorkflowDataAccess, WorkflowRunRecord
from connect_labs.workflow.run_codec import (
    CODEC_ID,
    CODEC_ID_CONST,
    CONST_MIN_ROWS,
    decode,
    decode_record_data,
    decode_snapshot,
    encode,
    encode_record_data,
    encode_snapshot,
)
from connect_labs.workflow.snapshot_builders import wrap_for_runner


def _realistic_snapshot(n_cases: int = 9000) -> dict:
    """A programme-snapshot-shaped payload: a long same-keyed case list (~14 keys),
    a per-FLW roll-up and a monthly series, wrapped exactly as a saved run stores it."""
    rng = random.Random(7)
    cases = [
        {
            "case_id": f"c-{i:06d}",
            "flw_id": f"flw-{i % 120:03d}",
            "opportunity_id": 1000 + i % 4,
            "registered_on": f"2026-0{1 + i % 9}-{1 + i % 28:02d}",
            "birth_weight_g": rng.randint(900, 2500),
            "gestation_weeks": rng.randint(28, 40),
            "kmc_hours_day1": round(rng.uniform(0, 24), 1),
            "discharged": rng.random() < 0.8,
            "discharge_weight_g": rng.randint(1200, 3000) if rng.random() < 0.8 else None,
            "visits": rng.randint(0, 8),
            "last_visit": None if i % 11 == 0 else "2026-09-30",
            "district": rng.choice(["North", "South", "East", "West"]),
            "status": rng.choice(["active", "closed", "lost"]),
            "flag": "",
        }
        for i in range(n_cases)
    ]
    by_flw = [{"flw_id": f"flw-{i:03d}", "cases": 75, "visits": 300, "pct_on_time": 0.81} for i in range(120)]
    monthly = [{"month": f"2026-{m:02d}", "registered": 1000, "discharged": 800} for m in range(1, 10)]
    return wrap_for_runner({"cases": cases, "byFLW": by_flw, "monthly": monthly}, "snapshot")


# ─── The codec ─────────────────────────────────────────────────────────────


def _random_json(rng: random.Random, depth: int = 0):
    """Arbitrary JSON, biased toward the shapes the codec rewrites: lists of dicts
    that share a key set, nearly share one, or look like markers."""
    leaves = [None, True, False, 0, -3, 2.5, "", "x", "$cols", "$rows"]
    if depth > 3:
        return rng.choice(leaves)
    kind = rng.choice(["leaf", "dict", "list", "records", "marker"])
    if kind == "leaf":
        return rng.choice(leaves)
    if kind == "dict":
        return {rng.choice(["a", "b", "$cols", "$rows", "$esc", "c"]): _random_json(rng, depth + 1) for _ in range(3)}
    if kind == "list":
        return [_random_json(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    if kind == "records":
        keys = rng.sample(["a", "b", "c", "$cols", "$rows"], rng.randint(0, 3))
        rows = [
            {k: _random_json(rng, depth + 1) for k in rng.sample(keys, len(keys))} for _ in range(rng.randint(0, 4))
        ]
        if rows and rng.random() < 0.3:
            rows[-1]["extra"] = 1  # one differing key set: must stay a plain list
        return rows
    return rng.choice(
        [
            {"$cols": ["a"], "$rows": [[1]]},
            {"$esc": {"a": 1}},
            {"$esc": 5},
            {"$cols": "not-a-list", "$rows": []},
            {"$codec": CODEC_ID, "value": [1]},
        ]
    )


class TestCodec:
    def test_round_trip_is_exact_over_arbitrary_json(self):
        rng = random.Random(1234)
        for _ in range(3000):
            value = _random_json(rng)
            assert decode(encode(value)) == value
            # And it survives the actual storage medium.
            assert decode(json.loads(json.dumps(encode(value)))) == value

    def test_same_keyed_list_becomes_columnar(self):
        value = [{"a": 1, "b": None}, {"b": 2, "a": 3}]
        assert encode(value) == {"$cols": ["a", "b"], "$rows": [[1, None], [3, 2]]}
        assert decode(encode(value)) == value

    @pytest.mark.parametrize(
        "value",
        [
            [],
            [{"a": 1}],  # a single dict is not worth a header
            [{"a": 1}, {"b": 1}],  # differing key sets
            [{"a": 1}, {"a": 1, "b": 2}],
            [{"a": 1}, 5],  # mixed
            [1, 2, 3],
        ],
    )
    def test_ineligible_lists_stay_lists(self, value):
        assert isinstance(encode(value), list)
        assert decode(encode(value)) == value

    def test_nested_record_lists_are_encoded_recursively(self):
        value = [{"id": 1, "kids": [{"x": 1}, {"x": 2}]}, {"id": 2, "kids": []}]
        encoded = encode(value)
        assert encoded["$rows"][0][1] == {"$cols": ["x"], "$rows": [[1], [2]]}
        assert decode(encoded) == value

    @pytest.mark.parametrize(
        "user_dict",
        [{"$cols": ["a"], "$rows": [[1]]}, {"$esc": {"a": 1}}, {"$esc": 3}],
    )
    def test_user_dict_shaped_like_a_marker_is_escaped(self, user_dict):
        encoded = encode({"payload": user_dict})
        assert encoded["payload"] == {"$esc": user_dict}
        assert decode(encoded) == {"payload": user_dict}

    def test_dict_with_marker_key_among_others_needs_no_escape(self):
        value = {"$cols": 1, "other": 2}
        assert encode(value) == value

    def test_list_of_marker_shaped_dicts_round_trips(self):
        # Rows are rebuilt from $cols directly, so a decoded element is never
        # re-read as a marker.
        value = [{"$cols": [], "$rows": []}, {"$cols": ["z"], "$rows": [[1]]}]
        assert decode(encode(value)) == value


class TestSnapshotEnvelope:
    def test_legacy_plain_snapshot_reads_unchanged(self):
        legacy = _realistic_snapshot(50)
        assert decode_snapshot(legacy) is legacy

    def test_decode_is_idempotent_on_decoded_data(self):
        snap = _realistic_snapshot(50)
        once = decode_snapshot(encode_snapshot(snap))
        assert decode_snapshot(once) == snap

    def test_encode_is_idempotent(self):
        stored = encode_snapshot(_realistic_snapshot(50))
        assert encode_snapshot(stored) is stored

    def test_none_snapshot_stays_none(self):
        assert encode_snapshot(None) is None
        assert encode_record_data("workflow_run", {"state": {}}) == {"state": {}}

    def test_only_workflow_runs_are_touched(self):
        data = {"snapshot": [{"a": 1}, {"a": 2}]}
        assert encode_record_data("workflow_definition", data) is data
        assert decode_record_data("workflow_definition", {"snapshot": encode_snapshot([1])})["snapshot"] != [1]

    def test_run_metadata_stays_plain_for_server_side_filters(self):
        data = {
            "definition_id": 7,
            "status": "completed",
            "period_end": "2026-09-30",
            "state": {"generated_by": "hand_down", "hand_down_key": "7|2026-09-30", "rows": [{"a": 1}, {"a": 2}]},
            "snapshot": _realistic_snapshot(10),
        }
        stored = encode_record_data("workflow_run", data)
        assert {k: v for k, v in stored.items() if k != "snapshot"} == {
            k: v for k, v in data.items() if k != "snapshot"
        }
        assert stored["snapshot"]["$codec"] == CODEC_ID
        assert decode_record_data("workflow_run", stored) == data

    def test_realistic_case_list_shrinks(self):
        snap = _realistic_snapshot()
        plain = len(json.dumps(snap).encode("utf-8"))
        stored = len(json.dumps(encode_snapshot(snap)).encode("utf-8"))
        assert decode_snapshot(json.loads(json.dumps(encode_snapshot(snap)))) == snap
        # Measured: 2.82 MB -> 1.00 MB (64% smaller) for 9k cases x 14 keys.
        assert stored < plain * 0.5, (plain, stored)


# ─── The size cap measures what is stored ──────────────────────────────────


class TestSizeCapMeasuresStoredBytes:
    def test_snapshot_over_cap_as_plain_json_but_under_it_stored_passes(self):
        from connect_labs.workflow.templates import _SNAPSHOT_SIZE_HARD_BYTES, _check_snapshot_size

        row = {f"a_rather_long_field_name_{i:02d}": i for i in range(12)}
        snap = {"state": {"rows": [dict(row) for _ in range(20000)]}}
        assert len(json.dumps(snap)) >= _SNAPSHOT_SIZE_HARD_BYTES
        assert len(json.dumps(encode_snapshot(snap))) < _SNAPSHOT_SIZE_HARD_BYTES
        _check_snapshot_size("columnar", snap)  # no raise

    def test_incompressible_snapshot_still_rejected(self):
        from connect_labs.workflow.templates import SnapshotTooLargeError, _check_snapshot_size

        with pytest.raises(SnapshotTooLargeError):
            _check_snapshot_size("huge", {"blob": "x" * (6 * 1024 * 1024)})


# ─── The boundaries: client writes encoded, records read decoded ───────────


class _FakeLabsServer:
    """Stands in for POST /export/labs_record/: stores what it is sent, echoes it back."""

    def __init__(self):
        self.stored: dict[int, dict] = {}

    def post(self, url, json=None, **kwargs):
        (payload,) = json
        record = {
            "id": payload.get("id", 900 + len(self.stored)),
            "opportunity_id": payload.get("opportunity_id"),
            **payload,
        }
        self.stored[record["id"]] = record
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        resp.json.return_value = [record]
        return resp


@pytest.fixture
def wda_and_server():
    server = _FakeLabsServer()
    wda = WorkflowDataAccess(opportunity_id=700, access_token="fake")
    assert isinstance(wda.labs_api, LabsRecordAPIClient)
    with patch.object(wda.labs_api.http_client, "post", side_effect=server.post):
        yield wda, server
    wda.close()


def _stored_run(server, wda, **data) -> WorkflowRunRecord:
    """A run as a read would return it: created through the client, rebuilt from storage."""
    created = wda.labs_api.create_record(experiment="workflow", type="workflow_run", data=data)
    return WorkflowRunRecord(server.stored[created.id])


class TestWriteAndReadBoundaries:
    def test_complete_run_stores_encoded_and_exposes_decoded(self, wda_and_server):
        wda, server = wda_and_server
        run = _stored_run(server, wda, definition_id=7, status="in_progress", state={})
        snap = _realistic_snapshot(200)

        completed = wda.complete_run(run.id, snap, run=run)

        stored = server.stored[run.id]["data"]
        assert stored["snapshot"]["$codec"] == CODEC_ID
        assert stored["status"] == "completed"
        assert completed.snapshot == snap
        assert WorkflowRunRecord(server.stored[run.id]).snapshot == snap

    def test_rename_does_not_reinflate_a_completed_run(self, wda_and_server):
        wda, server = wda_and_server
        snap = _realistic_snapshot(200)
        run = _stored_run(server, wda, definition_id=7, status="completed", state={}, snapshot=snap)
        stored_before = server.stored[run.id]["data"]["snapshot"]
        assert run.snapshot == snap  # decoded on read

        renamed = wda.rename_run(run.id, "Week 39", run=run)

        assert server.stored[run.id]["data"]["snapshot"] == stored_before
        assert server.stored[run.id]["data"]["name"] == "Week 39"
        assert renamed.snapshot == snap

    def test_update_run_state_keeps_snapshot_encoded_and_state_plain(self, wda_and_server):
        wda, server = wda_and_server
        snap = _realistic_snapshot(50)
        run = _stored_run(server, wda, definition_id=7, status="in_progress", state={"a": 1}, snapshot=snap)

        updated = wda.update_run_state(run.id, {"rows": [{"x": 1}, {"x": 2}]}, run=run)

        stored = server.stored[run.id]["data"]
        assert stored["snapshot"]["$codec"] == CODEC_ID
        assert stored["state"] == {"a": 1, "rows": [{"x": 1}, {"x": 2}]}
        assert updated.snapshot == snap

    def test_direct_client_writers_are_encoded_too(self, wda_and_server):
        # Synthetic seeders and the mbw adapter bypass the DAO and call the client.
        wda, server = wda_and_server
        snap = _realistic_snapshot(20)
        rec = wda.labs_api.create_record(experiment="workflow", type="workflow_run", data={"snapshot": snap})
        assert server.stored[rec.id]["data"]["snapshot"]["$codec"] == CODEC_ID
        assert rec.data["snapshot"] == snap

    def test_legacy_plain_run_reads_unchanged(self):
        snap = _realistic_snapshot(20)
        legacy = {"id": 1, "experiment": "workflow", "type": "workflow_run", "opportunity_id": 1, "data": {}}
        legacy["data"] = {"definition_id": 7, "snapshot": snap}
        assert WorkflowRunRecord(legacy).snapshot == snap
        assert LocalLabsRecord(legacy).data["snapshot"] == snap


class TestColumnarV2Maps:
    """columnar/2 packs a MAP of same-keyed dicts (a worker's indicator cells) the way
    columnar/1 packs a list of them, and still reads every columnar/1 run."""

    CELLS = {
        "pct_a": {"id": "pct_a", "n": 445, "value": 0.42, "band": "red"},
        "pct_b": {"id": "pct_b", "n": 12, "value": None, "band": "insufficient"},
        "adj": {"id": "adj", "n": 32, "value": 16.8, "band": "green"},
    }

    def test_a_map_of_same_keyed_dicts_is_packed_and_round_trips(self):
        from connect_labs.workflow.run_codec import decode, encode

        enc = encode({"ind": self.CELLS})
        assert enc["ind"]["$map"] == ["pct_a", "pct_b", "adj"]
        assert decode(enc) == {"ind": self.CELLS}

    def test_byflw_shaped_snapshot_round_trips_and_shrinks(self):
        import json

        from connect_labs.workflow.run_codec import decode_snapshot, encode_snapshot

        snap = {
            "byFLW": [
                {
                    "key": f"1::u{i}",
                    "flw": f"w{i}",
                    "ind": {f"m{j}": {"id": f"m{j}", "n": i + j, "value": j / 7, "band": "green"} for j in range(40)},
                }
                for i in range(50)
            ],
            "series": {
                "WINDOW": {
                    "programme": {
                        f"m{j}_28d": {"id": f"m{j}_28d", "n": j, "value": None, "band": "nodata"} for j in range(40)
                    }
                }
            },
        }
        stored = encode_snapshot(snap)
        assert stored["$codec"] == "columnar/2"
        assert decode_snapshot(stored) == snap
        assert len(json.dumps(stored)) < 0.75 * len(json.dumps(snap))

    def test_maps_that_do_not_qualify_stay_dicts(self):
        from connect_labs.workflow.run_codec import decode, encode

        for value in (
            {"a": {"x": 1}},  # one entry
            {"a": {"x": 1}, "b": {"y": 1}},  # different keys
            {"a": {"x": 1}, "b": 2},  # mixed
            {"a": {}, "b": {}},  # empty records
        ):
            assert decode(encode(value)) == value
            assert "$map" not in json_dumps(encode(value))

    def test_user_dict_shaped_like_a_map_marker_is_escaped(self):
        from connect_labs.workflow.run_codec import decode, encode

        user = {"$map": ["k"], "$cols": ["c"], "$rows": [[1]]}
        assert decode(encode(user)) == user
        assert decode(encode({"x": user})) == {"x": user}

    def test_a_columnar_1_run_still_decodes_exactly(self):
        from connect_labs.workflow.run_codec import decode_snapshot

        v1_value = {
            "cases": {"$cols": ["a", "b"], "$rows": [[1, 2], [3, 4]]},
            "odd": {"$map": ["k"], "$cols": ["c"], "$rows": [[1]]},
        }
        out = decode_snapshot({"$codec": "columnar/1", "value": v1_value})
        assert out["cases"] == [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
        # columnar/1 never packed maps, so a map-shaped dict in a v1 value stays a dict
        assert out["odd"] == {"$map": ["k"], "$cols": ["c"], "$rows": [[1]]}

    def test_round_trip_is_exact_with_maps_over_arbitrary_json(self):
        import random

        from connect_labs.workflow.run_codec import decode, encode

        rng = random.Random(7)

        def gen(depth=0):
            r = rng.random()
            if depth > 3 or r < 0.3:
                return rng.choice([None, True, 0, 1.5, "s", "$map", "$cols"])
            if r < 0.6:
                keys = rng.sample(["a", "b", "c", "$map", "$cols", "$rows", "$esc"], rng.randint(0, 3))
                return {
                    k: {kk: gen(depth + 1) for kk in keys} for k in rng.sample(["p", "q", "r", "s"], rng.randint(0, 4))
                }
            return [gen(depth + 1) for _ in range(rng.randint(0, 3))]

        for _ in range(3000):
            v = gen()
            assert decode(encode(v)) == v


class TestConstantColumns:
    """columnar/3 stores a column with one value throughout a long list once."""

    @pytest.fixture(autouse=True)
    def pack_constants(self, monkeypatch):
        monkeypatch.setattr("connect_labs.workflow.run_codec.PACK_CONSTANTS", True)

    def _cases(self, n=CONST_MIN_ROWS):
        return [{"id": f"c{i}", "opportunity_id": 765, "llo": "Partner", "visits": i % 7} for i in range(n)]

    def test_packs_only_the_constant_columns(self):
        encoded = encode(self._cases())
        assert encoded["$cols"] == ["id", "opportunity_id", "llo", "visits"]
        assert encoded["$const"] == {"opportunity_id": 765, "llo": "Partner"}
        assert encoded["$rows"][1] == ["c1", 1]

    def test_reads_back_identical_text_so_key_order_and_types_survive(self):
        snap = {"state": {"snapshot": {"cases": self._cases()}}}
        stored = encode_snapshot(snap)
        assert stored["$codec"] == CODEC_ID_CONST
        # Through JSON, as the store does; compared as text, where 1 and true differ.
        assert json.dumps(decode_snapshot(json.loads(json.dumps(stored)))) == json.dumps(snap)
        assert encode_snapshot(stored) is stored

    def test_a_snapshot_with_nothing_to_pack_stays_columnar_2(self):
        # What the previous release can read, so a deploy or rollback leaves it readable.
        short = {"cases": self._cases(CONST_MIN_ROWS - 1)}
        varying = {"cases": [{"id": i, "n": i % 2} for i in range(CONST_MIN_ROWS)]}
        shaped = {"user": {"$cols": ["a"], "$const": {"a": 1}, "$rows": [[]]}}
        for snap in (short, varying, shaped):
            stored = encode_snapshot(snap)
            assert stored["$codec"] == CODEC_ID == "columnar/2"
            assert decode_snapshot(stored) == snap

    def test_switched_off_it_writes_columnar_2_and_still_reads_columnar_3(self, monkeypatch):
        snap = {"cases": self._cases(), "user": {"$cols": ["a"], "$const": {"a": 1}, "$rows": [[]]}}
        packed = encode_snapshot(snap)
        monkeypatch.setattr("connect_labs.workflow.run_codec.PACK_CONSTANTS", False)
        plain = encode_snapshot(snap)
        assert (packed["$codec"], plain["$codec"]) == (CODEC_ID_CONST, CODEC_ID)
        assert decode_snapshot(packed) == decode_snapshot(plain) == snap
        # A run read and saved again is not wrapped a second time.
        assert encode_snapshot(packed) is packed

    @pytest.mark.parametrize("values", [(1, True), (0, False), (1, 1.0), (0.0, -0.0), ("", None), (0, None)])
    def test_values_python_calls_equal_are_not_collapsed(self, values):
        rows = [{"id": i, "v": values[i % 2]} for i in range(CONST_MIN_ROWS)]
        assert "$const" not in encode(rows)
        assert json.dumps(decode(encode(rows))) == json.dumps(rows)

    @pytest.mark.parametrize("value", [None, True, False, 0, "", "$cols", "x"])
    def test_every_kind_of_constant_reads_back(self, value):
        rows = [{"v": value, "id": i, "deep": [{"a": 1}, {"a": i}]} for i in range(CONST_MIN_ROWS)]
        assert encode(rows)["$const"] == {"v": value}
        assert json.dumps(decode(encode(rows))) == json.dumps(rows)

    def test_a_list_whose_every_column_is_constant_keeps_its_length(self):
        rows = [{"a": 1, "b": None}] * CONST_MIN_ROWS
        assert decode(encode(rows)) == rows

    def test_older_envelopes_leave_a_marker_shaped_dict_alone(self):
        shaped = {"$cols": ["a"], "$const": {"a": 1}, "$rows": [[]]}
        for codec in ("columnar/1", "columnar/2"):
            assert decode_snapshot({"$codec": codec, "value": {"odd": shaped}}) == {"odd": shaped}

    def test_round_trip_over_random_long_lists(self):
        rng = random.Random(24)
        names = ["a", "b", "$cols", "$rows", "$const", "$esc", "$map"]
        marker = {"$cols": ["a"], "$const": {"a": 1}, "$rows": [[]]}
        packed = 0
        for _ in range(400):
            cols = rng.sample(names, rng.randint(1, 5))
            fixed = {c: rng.choice([None, True, 0, 1, 1.0, "s", "$const", marker]) for c in cols}
            loose = {c for c in cols if rng.random() < 0.4}
            rows = [
                {c: rng.choice([0, 1, True, "t", marker, None]) if c in loose else fixed[c] for c in cols}
                for _ in range(CONST_MIN_ROWS + rng.randint(-2, 3))
            ]
            snap = {"rows": rows, "odd": marker, "m": {"x": {"rows": rows}, "y": {"rows": []}}}
            stored = encode_snapshot(snap)
            packed += stored["$codec"] == CODEC_ID_CONST
            assert json.dumps(decode_snapshot(json.loads(json.dumps(stored)))) == json.dumps(snap)
        assert 100 < packed < 400  # both forms were exercised

    def test_a_single_opportunity_case_list_over_the_cap_as_columnar_2_now_fits(self):
        from connect_labs.workflow.templates import _SNAPSHOT_SIZE_HARD_BYTES, _check_snapshot_size

        cases = [
            {"entity_id": f"{i:036d}", "username": f"{i % 99:020d}", "opportunity_id": 765}
            | {"first": "2026-10-01", "last": "2026-12-01", "visits": i % 9, "name": f"m{i:09d}", "llo": "Partner"}
            for i in range(42_000)
        ]
        rows_only = {"$cols": list(cases[0]), "$rows": [list(c.values()) for c in cases]}
        assert len(json.dumps(rows_only)) > _SNAPSHOT_SIZE_HARD_BYTES
        _check_snapshot_size("indicator_opp_report", {"cases": cases})  # no raise


def json_dumps(v):
    import json

    return json.dumps(v)
