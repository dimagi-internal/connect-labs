"""Compact storage format for a saved workflow run's snapshot.

A completed run's `data["snapshot"]` is mostly long lists of records that all
share one shape -- a programme snapshot's `cases` is ~9k dicts carrying the same
~14 keys, and the byFLW / monthly series repeat the pattern. Stored as plain JSON,
every element spells out every field name again, so most of the bytes are keys.

This module stores such a list COLUMNAR -- field names once, then rows of values:

    [{"a": 1, "b": 2}, {"a": 3, "b": 4}]  ->  {"$cols": ["a", "b"], "$rows": [[1, 2], [3, 4]]}

It is applied at exactly two places, so nothing above the storage layer ever sees
it: `LabsRecordAPIClient.create_record` / `update_record` encode a `workflow_run`'s
snapshot on the way out (`encode_record_data`), and `LocalLabsRecord.__init__`
decodes it on the way in (`decode_record_data`). Every reader -- the DAO, views,
MCP tools, hand-down, benchmarks, the browser -- keeps getting the exact shape the
snapshot builder produced. Putting the write side in the client rather than the
DAO is deliberate: several writers (synthetic seeders, the mbw session adapter)
call `labs_api.create_record` / `update_record` directly, and every DAO write
spreads `**run.data` back out of a decoded record -- any writer that forgot to
re-encode would silently re-inflate the run.

Only `snapshot` is encoded. The rest of `data` (definition_id, period_*, status,
state.generated_by, state.hand_down_key, ...) stays plain JSON because the labs
API filters on it server-side (`data__state__hand_down_key=...`, see
`hand_down.hand_down_key`), and a filter cannot see inside an encoded value.

The encoded snapshot is wrapped in a versioned envelope, `{"$codec": "columnar/1",
"value": ...}`. That makes decoding opt-in by marker rather than by guessing:
legacy runs (plain JSON) and already-decoded data pass through unchanged, and a
second decode of decoded data is a no-op. Inside the envelope the transform is
exact and lossless -- `decode(encode(x)) == x` for any JSON value -- including a
user dict that happens to look like a marker, which is escaped as `{"$esc": {...}}`.

A long list often repeats one value in a whole column -- a single-opportunity report's
`cases` spells out the same `opportunity_id` and `llo` on every one of ~32k rows. In a
list of `CONST_MIN_ROWS` or more, such a column is stored once, beside the rows:

    {"$cols": ["id", "llo"], "$const": {"llo": "x"}, "$rows": [["a"], ["b"], ...]}

That is columnar/3. A snapshot with no such column is still written as columnar/2,
which any code since November 2026 reads.

columnar/3 is READ here but not yet written (`PACK_CONSTANTS`). Code that does not know
an envelope's version returns the raw envelope as the snapshot, and re-saving the run
then wraps it a second time, for good. So a new version ships in two deploys: every
running task must read it before any task writes it. The same holds for a rollback past
the release that reads it.
"""

from __future__ import annotations

from typing import Any

CODEC_ID = "columnar/2"
# Written instead of CODEC_ID when, and only when, a constant column was packed.
CODEC_ID_CONST = "columnar/3"
# Versions this module can read. columnar/2 adds MAP packing and columnar/3 constant
# columns (below); an older envelope is decoded exactly as before, so runs stored
# before each bump still read.
_READABLE = frozenset(("columnar/1", CODEC_ID, CODEC_ID_CONST))
# Shorter lists keep every column in their rows: there is little to save, and it keeps
# small snapshots on columnar/2.
CONST_MIN_ROWS = 100
# Whether constant columns are packed on write. Turn on only once a release that reads
# columnar/3 is running everywhere (web and workers).
PACK_CONSTANTS = False
RUN_RECORD_TYPE = "workflow_run"

_COLS = "$cols"
_MAP = "$map"
_ROWS = "$rows"
_CONST = "$const"
_ESC = "$esc"
_CODEC = "$codec"
_VALUE = "value"

# Key sets a decoder reads as a marker rather than as a user dict. A user dict
# with EXACTLY one of these key sets must be escaped by the encoder; any other
# dict -- including one with a "$cols" key among others -- is unambiguous.
_COLUMNAR_KEYS = frozenset((_COLS, _ROWS))
_MAP_KEYS = frozenset((_MAP, _COLS, _ROWS))
_CONST_KEYS = frozenset((_COLS, _CONST, _ROWS))
_ESC_KEYS = frozenset((_ESC,))


def _constant_columns(items: list[dict], cols: list) -> dict:
    """{column: value} for each column holding one and the same scalar in every item.

    The type is compared as well as the value: `1 == True == 1.0` in Python, and
    collapsing those would change what is read back. Floats are left in the rows
    (`-0.0 == 0.0`), as are containers.
    """
    first = items[0]
    out = {}
    for c in cols:
        value = first[c]
        kind = type(value)
        if value is not None and kind not in (str, int, bool):
            continue
        if all(type(item[c]) is kind and item[c] == value for item in items):
            out[c] = value
    return out


def encode(obj: Any) -> Any:
    """Columnar-encode every list of >= 2 same-keyed dicts inside `obj`.

    "Same-keyed" means the identical key SET, in any order; `$cols` takes the first
    element's order. A list that is shorter, mixed, or has differing keys stays a
    list (its elements are still encoded). Non-container values pass through.

    With `PACK_CONSTANTS`, in a list of `CONST_MIN_ROWS` or more, a column with one
    value throughout is stored once (columnar/3, see the module docstring).
    """
    if isinstance(obj, dict):
        # columnar/2: a map of >= 2 same-keyed dicts (a worker's indicator cells,
        # {"pct_x": {"id", "n", "value", "band"}, ...}) stores its keys once and the
        # values as columns, exactly as a list of same-keyed dicts does.
        values = list(obj.values())
        if len(values) >= 2 and isinstance(values[0], dict) and values[0]:
            first_keys = values[0].keys()
            if all(isinstance(v, dict) and v.keys() == first_keys for v in values):
                cols = list(first_keys)
                return {_MAP: list(obj.keys()), _COLS: cols, _ROWS: [[encode(v[c]) for c in cols] for v in values]}
        encoded = {k: encode(v) for k, v in obj.items()}
        if obj.keys() in (_COLUMNAR_KEYS, _ESC_KEYS, _MAP_KEYS, _CONST_KEYS):
            return {_ESC: encoded}
        return encoded
    if isinstance(obj, list):
        if len(obj) >= 2 and isinstance(obj[0], dict):
            first_keys = obj[0].keys()
            if all(isinstance(item, dict) and item.keys() == first_keys for item in obj):
                cols = list(first_keys)
                const = _constant_columns(obj, cols) if PACK_CONSTANTS and len(obj) >= CONST_MIN_ROWS else {}
                if const:
                    varying = [c for c in cols if c not in const]
                    return {_COLS: cols, _CONST: const, _ROWS: [[encode(item[c]) for c in varying] for item in obj]}
                return {_COLS: cols, _ROWS: [[encode(item[c]) for c in cols] for item in obj]}
        return [encode(item) for item in obj]
    return obj


def decode(obj: Any, maps: bool = True, consts: bool = True) -> Any:
    """Inverse of `encode`. Rows are rebuilt directly from `$cols`, so a decoded
    element is never itself re-read as a marker. `maps=False` reads a columnar/1
    value, which never packed maps (a user dict shaped like a map marker was not
    escaped then, so it must stay a plain dict); `consts=False` does the same for
    constant columns, which only columnar/3 packs."""
    if isinstance(obj, dict):
        keys = obj.keys()
        if keys == _COLUMNAR_KEYS and isinstance(obj[_COLS], list) and isinstance(obj[_ROWS], list):
            cols = obj[_COLS]
            return [{c: decode(v, maps, consts) for c, v in zip(cols, row)} for row in obj[_ROWS]]
        if (
            consts
            and keys == _CONST_KEYS
            and isinstance(obj[_COLS], list)
            and isinstance(obj[_CONST], dict)
            and isinstance(obj[_ROWS], list)
        ):
            const = obj[_CONST]
            out = []
            for row in obj[_ROWS]:
                values = iter(row)
                # In `$cols` order, so the keys come back in the order they were written.
                out.append({c: const[c] if c in const else decode(next(values), maps, consts) for c in obj[_COLS]})
            return out
        if (
            maps
            and keys == _MAP_KEYS
            and isinstance(obj[_MAP], list)
            and isinstance(obj[_COLS], list)
            and isinstance(obj[_ROWS], list)
        ):
            cols = obj[_COLS]
            return {
                k: {c: decode(v, maps, consts) for c, v in zip(cols, row)} for k, row in zip(obj[_MAP], obj[_ROWS])
            }
        if keys == _ESC_KEYS and isinstance(obj[_ESC], dict):
            return {k: decode(v, maps, consts) for k, v in obj[_ESC].items()}
        return {k: decode(v, maps, consts) for k, v in obj.items()}
    if isinstance(obj, list):
        return [decode(item, maps, consts) for item in obj]
    return obj


def _is_envelope(value: Any) -> bool:
    return isinstance(value, dict) and value.keys() == {_CODEC, _VALUE} and value[_CODEC] in _READABLE


def _packs_constants(encoded: Any) -> bool:
    """Whether an ENCODED value holds a constant-column marker anywhere.

    A user dict shaped like the marker sits directly inside `$esc`, so its own keys are
    not one; what it contains still is looked at.
    """
    if isinstance(encoded, dict):
        if encoded.keys() == _CONST_KEYS:
            return True
        if encoded.keys() == _ESC_KEYS:
            encoded = encoded[_ESC]
        return any(_packs_constants(v) for v in encoded.values())
    if isinstance(encoded, list):
        return any(_packs_constants(v) for v in encoded)
    return False


def encode_snapshot(snapshot: Any) -> Any:
    """The stored form of a snapshot: the encoded value in a versioned envelope.

    Idempotent -- an already-encoded snapshot is returned as is -- and `None`
    (an in-progress run has no snapshot) stays `None`.
    """
    if snapshot is None or _is_envelope(snapshot):
        return snapshot
    value = encode(snapshot)
    return {_CODEC: CODEC_ID_CONST if _packs_constants(value) else CODEC_ID, _VALUE: value}


def decode_snapshot(snapshot: Any) -> Any:
    """The snapshot as readers expect it. Anything without the envelope -- a legacy
    plain-JSON run, or data that is already decoded -- is returned unchanged."""
    if _is_envelope(snapshot):
        codec = snapshot[_CODEC]
        return decode(snapshot[_VALUE], maps=codec != "columnar/1", consts=codec == CODEC_ID_CONST)
    return snapshot


def encode_record_data(record_type: str, data: Any) -> Any:
    """Write boundary: a labs record's `data` as it should be stored."""
    if record_type != RUN_RECORD_TYPE or not isinstance(data, dict) or data.get("snapshot") is None:
        return data
    return {**data, "snapshot": encode_snapshot(data["snapshot"])}


def decode_record_data(record_type: str, data: Any) -> Any:
    """Read boundary: a labs record's `data` as callers expect to see it."""
    if record_type != RUN_RECORD_TYPE or not isinstance(data, dict) or not _is_envelope(data.get("snapshot")):
        return data
    return {**data, "snapshot": decode_snapshot(data["snapshot"])}
