"""Regression tests for get_config_hash cache-invalidation coverage.

Guards issue #957: the entity-result cache key must change when the entity
grouping key (`linking_field`) changes, and when a field/histogram defined via
the multi-path `paths` list changes. Previously the hash read only the singular
`field.path` and omitted `linking_field`, so those edits silently served a
stale cached result.
"""

from connect_labs.labs.analysis.config import (
    AnalysisPipelineConfig,
    CacheStage,
    FieldComputation,
    HistogramComputation,
)
from connect_labs.labs.analysis.utils import get_config_hash


def _entity_config(**overrides):
    base = dict(
        grouping_key="username",
        terminal_stage=CacheStage.ENTITY,
        linking_field="child_case_id",
        fields=[
            FieldComputation(name="muac", path="form.case.update.soliciter_muac_cm", aggregation="max"),
        ],
    )
    base.update(overrides)
    return AnalysisPipelineConfig(**base)


def test_linking_field_change_invalidates_hash():
    """Changing the entity GROUP BY key must produce a different hash (#957)."""
    a = _entity_config(linking_field="child_case_id")
    b = _entity_config(linking_field="entity_name")
    assert get_config_hash(a) != get_config_hash(b)


def test_identical_configs_hash_equal():
    """Sanity: same config → same hash (hash is deterministic)."""
    assert get_config_hash(_entity_config()) == get_config_hash(_entity_config())


def test_field_paths_list_change_invalidates_hash():
    """A field defined only via `paths` must perturb the hash when `paths` change (#957)."""
    a = _entity_config(
        fields=[FieldComputation(name="muac", paths=["form.a", "form.b"], aggregation="max")],
    )
    b = _entity_config(
        fields=[FieldComputation(name="muac", paths=["form.a", "form.c"], aggregation="max")],
    )
    assert get_config_hash(a) != get_config_hash(b)


def test_histogram_paths_list_change_invalidates_hash():
    """A histogram's `paths` change must perturb the hash (#957)."""
    common = dict(name="dist", path="", lower_bound=9.5, upper_bound=21.5, num_bins=12)
    a = _entity_config(histograms=[HistogramComputation(paths=["form.a", "form.b"], **common)])
    b = _entity_config(histograms=[HistogramComputation(paths=["form.a", "form.c"], **common)])
    assert get_config_hash(a) != get_config_hash(b)


def _hash_of(**field):
    from connect_labs.workflow.data_access import PipelineDataAccess

    schema = {"grouping_key": "username", "fields": [{"name": "f", "path": "form.f", **field}]}
    return get_config_hash(PipelineDataAccess(access_token="t")._schema_to_config(schema, 1))


def test_every_transform_and_extractor_has_its_own_hash():
    """Lambdas of one shape share their bytecode: `int` and `round` differ in a name, `gps_lat` and
    `gps_lon` in a constant. Told apart by neither, switching served the old transform's rows."""
    transforms = ["kg_to_g", "float", "int", "round", "string", "gps_lat", "gps_lon", "person_name_key"]
    hashes = {_hash_of(transform=t) for t in transforms}
    hashes |= {_hash_of(), _hash_of(extractor="v1_mbw_age"), _hash_of(extractor="mbw_visit_schedules")}
    assert len(hashes) == len(transforms) + 3


def test_a_fields_own_condition_and_inner_aggregation_change_the_hash():
    """Both are worked into the stored value: left out, an edit kept serving the old rows."""
    filtered = {"filter_path": "form.kind", "filter_value": "a"}
    inner = {"pre_aggregate_by": "form.mother", "aggregation": "count"}
    variants = [
        {},
        filtered,
        {**filtered, "filter_value": "b"},
        {**filtered, "filter_op": "contains_word"},
        {"filter_paths": ["form.kind", "form.type"], "filter_value": "a"},
        {"aggregation": "count"},
        inner,
        {**inner, "pre_aggregation": "last"},
        {**inner, "pre_aggregate_attribute_to": "last_username"},
    ]
    hashes = {
        get_config_hash(_entity_config(fields=[FieldComputation(**{"name": "f", "path": "form.f", **v})]))
        for v in variants
    }
    assert len(hashes) == len(variants)


def test_a_functions_identity_is_the_same_in_every_process():
    """No address and no hash-seeded order: web and worker must name the same rows."""
    import os
    import subprocess
    import sys

    code = """
import django, functools
django.setup()
from connect_labs.labs.analysis.utils import function_identity
def made():
    flags = {"a": 1}
    def inner(x):
        return [y for y in x if y in {"p", "q", "r", "s"} and flags.get(y)] or inner
    return inner
told = [function_identity(f) for f in (made(), str.lower, functools.partial(int, base=2))]
print(told)
"""
    here: dict = {}
    exec(code, here)
    elsewhere = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONHASHSEED": "1"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert elsewhere.strip().splitlines()[-1] == str(here["told"]) and " at 0x" not in elsewhere
