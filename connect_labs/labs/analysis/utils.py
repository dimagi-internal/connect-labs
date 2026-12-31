"""
Utility functions for analysis framework.

Provides JSON path extraction, type coercion, aggregation helpers,
and shared cache utilities.
"""

import functools
import hashlib
import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# =============================================================================
# Cache Constants and Utilities
# =============================================================================

# TTL for Django cache backend (1 hour)
DJANGO_CACHE_TTL = 3600


def function_identity(fn, _seen: tuple = ()) -> str:
    """What a function computes, as text that is the same in every process and changes with its code.

    Bytecode alone is not enough: it numbers names and constants, so lambdas of one shape
    (``int(float(x))`` and ``round(float(x))``, or ``[0]`` and ``[1]``) share it. No repr of an object
    goes in, since that may carry an address. A function it calls by a global name counts by that name.
    """
    if getattr(fn, "__code__", None) is None:
        named = fn if hasattr(fn, "__qualname__") else type(fn)
        parts = [f"{getattr(named, '__module__', '')}.{named.__qualname__}"]
        if isinstance(fn, functools.partial):
            parts += [function_identity(fn.func, _seen), _value(fn.args, _seen), _value(fn.keywords, _seen)]
        return "|".join(parts)
    if any(fn is f for f in _seen):
        return "itself"
    seen = (*_seen, fn)
    held = []
    for cell in fn.__closure__ or ():
        try:
            held.append(cell.cell_contents)
        except ValueError:  # named but not assigned yet
            held.append(None)
    given = [held, fn.__defaults__, fn.__kwdefaults__]
    return f"{fn.__name__}|{_value(fn.__code__, seen)}|{_value(given, seen)}"


def _value(value, seen: tuple) -> str:
    """A constant, or a value a function holds, as text without addresses or hash order."""
    if hasattr(value, "co_code"):
        return "|".join((value.co_code.hex(), ",".join(value.co_names), _value(value.co_consts, seen)))
    if isinstance(value, dict):
        return "{" + ",".join(f"{_value(k, seen)}:{_value(v, seen)}" for k, v in value.items()) + "}"
    if isinstance(value, set | frozenset):
        return "{" + ",".join(sorted(_value(v, seen) for v in value)) + "}"
    if isinstance(value, list | tuple):
        return "(" + ",".join(_value(v, seen) for v in value) + ")"
    if value is None or isinstance(value, bool | int | float | complex | str | bytes):
        return repr(value)
    return function_identity(value, seen) if callable(value) else type(value).__qualname__


def get_config_hash(config) -> str:
    """
    Generate a hash of the analysis config to detect changes.

    Includes field paths, aggregations, histograms, and grouping.
    EXCLUDES filters - filters are applied at query time, not cache time.
    This allows a single cache to serve all filtered queries efficiently.

    Args:
        config: AnalysisPipelineConfig instance

    Returns:
        12-character hash string
    """
    # Build a string representation of the config
    parts = []

    # Add field computations. Use get_paths() (not the singular `path`) so a
    # field defined only via `paths` — or one whose fallback path list changes —
    # still perturbs the hash. Reading `field.path` alone missed both cases.
    for field in config.fields:
        parts.append(f"field:{field.name}:{','.join(field.get_paths())}:{field.aggregation}")
        # A conditional path changes which value a row yields exactly as a path does.
        # Left out of the hash, editing a condition would keep serving rows computed
        # under the old one for the life of the cache.
        for when_path, values, cond_paths in field.conditional_entries():
            parts.append(f"cond:{field.name}:{when_path}={'|'.join(values)}:{','.join(cond_paths)}")
        # The functions that make the value, so switching or editing one is a change.
        if field.transform:
            parts.append(f"transform:{function_identity(field.transform)}")
        if field.extractor:
            parts.append(f"extractor:{function_identity(field.extractor)}")
        # A field's own condition and its inner aggregation are part of the stored value, unlike the
        # pipeline's `filters` below. Appended only when declared, so other pipelines keep their hash.
        if field.filter_path or field.filter_paths:
            on = [field.filter_path, field.filter_paths, field.filter_op, field.filter_value]
            parts.append(f"field_filter:{json.dumps(on, default=str)}")
        if field.pre_aggregate_by:
            inner = [field.pre_aggregate_by, field.pre_aggregation, field.pre_aggregate_attribute_to]
            parts.append(f"pre_aggregate:{json.dumps(inner)}")

    # Add histogram computations (same path/paths reasoning as fields above)
    for hist in config.histograms:
        parts.append(
            f"hist:{hist.name}:{','.join(hist.get_paths())}:{hist.lower_bound}:{hist.upper_bound}:{hist.num_bins}"
        )
        if hist.transform:
            parts.append(f"hist_transform:{function_identity(hist.transform)}")

    # OPTIMIZATION: Filters are NOT included in hash - they're applied at query time
    # This allows timeline views to share the same cache and just filter by entity_id
    # So visit/FLW rows must be built from an UNFILTERED config (AnalysisPipeline does):
    # a filtered build would be reused by queries with other filters.
    #
    # EXCEPT at entity stage: its cached rows are aggregates, which no read-time
    # filter can narrow, so the aggregation runs WITH the filters and a differently
    # filtered config must not share its rows.
    from connect_labs.labs.analysis.config import CacheStage

    if getattr(config, "terminal_stage", None) == CacheStage.ENTITY and getattr(config, "filters", None):
        parts.append(f"entity_filters:{json.dumps(config.filters, sort_keys=True, default=str)}")

    # Add grouping key
    parts.append(f"grouping:{config.grouping_key}")

    # Add the entity linking key. For terminal_stage=ENTITY this is the GROUP BY
    # key, so changing it changes the grouping of the cached entity result — it
    # MUST invalidate the cache. Omitting it let a linking_field edit silently
    # keep serving the pre-edit grouping.
    parts.append(f"linking_field:{getattr(config, 'linking_field', '')}")

    # Composite / multiple groupings decide the cached rows exactly as linking_field
    # does. Appended only when declared, so every pipeline without them keeps the
    # hash its caches were written under.
    groupings = config.effective_groupings() if hasattr(config, "effective_groupings") else []
    if groupings:
        spec = [{"name": g.name, "group_by": g.group_by, "filters": g.filters, "fields": g.fields} for g in groupings]
        parts.append(f"groupings:{json.dumps(spec, sort_keys=True, default=str)}")

    # Joins: changing the join graph or the joined fields must invalidate cache
    # because join inputs feed into per-row aggregations. We do NOT include
    # resolved_config_hash here — the joined pipeline's hash is structural
    # (its own fields/grouping change), and including it would create circular
    # dependency on hash order between sibling pipelines.
    for j in getattr(config, "joins", []) or []:
        parts.append(f"join:{j.from_alias}:{j.local_key}:{j.remote_key_field}")
        for jf in j.fields:
            parts.append(f"join_field:{jf.get('name')}:{jf.get('from')}")

    # A Drive source names WHICH files a row came from, so repointing it is a data
    # change the field list cannot see: left out, a pipeline moved to another file
    # would keep serving the old file's rows for the life of the cache. Scoped to
    # gdrive so every other source keeps the hash its caches were written under.
    ds = getattr(config, "data_source", None)
    if ds is not None and ds.type == "gdrive":
        identity = (
            f"{ds.file_id}:{ds.folder_id}:{ds.file_pattern}:{ds.username_column}:"
            f"{ds.date_column}:{','.join(map(str, ds.null_values))}"
        )
        # Which cells a row keeps is part of what the rows ARE. Appended only when
        # set, so a source without `columns` keeps the hash its caches were written under.
        if ds.columns is not None:
            identity += f":columns={json.dumps(sorted(set(ds.columns)))}"
        parts.append(f"gdrive:{hashlib.sha256(identity.encode()).hexdigest()}")

    # An Open Chat Studio participants source names WHICH chatbot its rows come from.
    # Scoped to that type so every other source keeps the hash its caches were written under.
    if ds is not None and ds.type == "ocs_participants":
        parts.append(f"ocs_participants:{ds.experiment_id}")

    # A CommCare project's stored rows are narrowed by project, kind, app, form namespace
    # and case type, none of which the field list sees: left out, two pipelines over one
    # project with the same fields would share a cache key, and re-narrowing one would keep
    # serving the old rows. Scoped to hq_store so every other source keeps its hash.
    if ds is not None and ds.type == "hq_store":
        identity = f"{ds.project_id}:{ds.store_kind}:{ds.app_id}:{ds.xmlns}:{ds.case_type}"
        parts.append(f"hq_store:{hashlib.sha256(identity.encode()).hexdigest()}")

    # An OCS read with session_detail fetches each session's detail (participant data
    # and all), which a list-only read never has: left out, turning it on would keep
    # serving the cached list rows, with no participant data. Appended only when on,
    # so every other OCS pipeline keeps the hash its caches were written under.
    if ds is not None and ds.type == "ocs_sessions" and getattr(ds, "session_detail", False):
        parts.append("ocs_session_detail")

    # Generate hash
    config_str = "|".join(parts)
    return hashlib.md5(config_str.encode()).hexdigest()[:12]


def resolve_join_hashes(configs_by_alias: dict) -> None:
    """Populate `resolved_config_hash` on every JoinConfig in `configs_by_alias`.

    The orchestration layer holds a mapping `{alias: AnalysisPipelineConfig}`
    for sibling pipelines in a workflow. JOIN SQL needs the joined pipeline's
    `config_hash` so it can read the right rows from `labs_computed_visit_cache`.

    This walker iterates each config's `joins`, looks up the sibling by alias,
    computes its hash, and patches `resolved_config_hash` in place. Joined
    pipelines must already be present in the dict — a missing alias is a hard
    error (no silent fallback that would produce wrong data).

    Args:
        configs_by_alias: Mapping of pipeline alias to AnalysisPipelineConfig.

    Raises:
        ValueError: If a join references an unknown alias.
    """
    # Pre-compute hashes once per config (dedupe across multiple joins of same alias).
    hashes_by_alias = {alias: get_config_hash(cfg) for alias, cfg in configs_by_alias.items()}
    for alias, cfg in configs_by_alias.items():
        for j in getattr(cfg, "joins", None) or []:
            if j.from_alias not in hashes_by_alias:
                raise ValueError(
                    f"Pipeline {alias!r} declares JOIN from_alias={j.from_alias!r}, "
                    f"but no sibling pipeline with that alias was supplied. "
                    f"Known aliases: {sorted(hashes_by_alias)}"
                )
            j.resolved_config_hash = hashes_by_alias[j.from_alias]
            # The target's per-visit rows are what this JOIN reads: keep them.
            configs_by_alias[j.from_alias].feeds_joins = True


# =============================================================================
# JSON Path Extraction
# =============================================================================


def extract_json_path(json_obj: dict | Any, path: str) -> Any:
    """
    Extract value from nested JSON using dot-notation path.

    Supports paths like:
        "form.building_count" -> json_obj["form"]["building_count"]
        "form.additional_case_info.childs_age_in_month"
        "metadata.location"

    Args:
        json_obj: JSON object (dict) or any object
        path: Dot-separated path string

    Returns:
        Extracted value or None if path doesn't exist

    Examples:
        >>> data = {"form": {"building_count": 5}}
        >>> extract_json_path(data, "form.building_count")
        5

        >>> data = {"form": {"case": {"update": {"MUAC_consent": "yes"}}}}
        >>> extract_json_path(data, "form.case.update.MUAC_consent")
        'yes'

        >>> extract_json_path(data, "form.missing.path")
        None
    """
    if not isinstance(json_obj, dict):
        return None

    if not path:
        return None

    parts = path.split(".")
    current = json_obj

    for part in parts:
        if not isinstance(current, dict):
            return None
        match = parse_list_match(part)
        if match:
            name, key, value = match
            items = current.get(name)
            if not isinstance(items, list):
                return None
            current = next(
                (it for it in items if isinstance(it, dict) and list_item_matches(it.get(key), value)), None
            )
        else:
            current = current.get(part)
        if current is None:
            return None

    return current


# One path segment that picks an item out of a LIST by a key's value:
# `claim_limits[payment_unit=994]` -> the first item of `claim_limits` whose
# `payment_unit` is 994. Connect's user_data carries a worker's visit limits as such a
# list, one item per payment unit in no fixed order, so a positional read is wrong
# for some workers. The key is an identifier and the value a number or a plain word,
# so the SQL backend can embed both in a jsonpath literal safely. A segment that does
# not match this exactly is an ordinary key, as it always was.
LIST_MATCH_SEGMENT = re.compile(
    r"(?P<name>[A-Za-z0-9_@#$-]+)\[(?P<key>[A-Za-z_][A-Za-z0-9_]*)=(?P<value>[A-Za-z0-9_-]+)\]\Z"
)


def parse_list_match(part: str) -> tuple[str, str, str] | None:
    """`name[key=value]` -> (name, key, value); anything else -> None."""
    m = LIST_MATCH_SEGMENT.match(part or "")
    return (m.group("name"), m.group("key"), m.group("value")) if m else None


def list_item_matches(actual: Any, wanted: str) -> bool:
    """Does an item's key value equal the segment's value? Exactly what the SQL
    backend's jsonpath matches: an integer value matches that number or the same
    digits as a string; any other value matches a string only."""
    if actual is None or isinstance(actual, (bool, dict, list)):
        return False
    if isinstance(actual, (int, float)):
        # Compared exactly, as jsonb's numeric does: through float, 2**53 + 1 and 2**53
        # would be equal. Python compares an int with a float exactly (994.0 == 994).
        return bool(re.fullmatch(r"-?[0-9]+", wanted)) and actual == int(wanted)
    return str(actual) == wanted


def extract_json_path_multi(json_obj: dict | Any, paths: list[str]) -> Any:
    """
    Extract value from nested JSON, trying multiple paths in order.

    Tries each path in order and returns the first non-None value found.
    Useful for handling different form structures across opportunities.

    Args:
        json_obj: JSON object (dict) or any object
        paths: List of dot-separated path strings to try in order

    Returns:
        First non-None value found, or None if all paths fail

    Examples:
        >>> data = {"form": {"case": {"update": {"muac_cm": 12.5}}}}
        >>> extract_json_path_multi(data, ["form.old_path", "form.case.update.muac_cm"])
        12.5

        >>> data = {"form": {"subcase_0": {"case": {"update": {"muac": 11.0}}}}}
        >>> extract_json_path_multi(data, [
        ...     "form.case.update.muac_cm",  # Doesn't exist
        ...     "form.subcase_0.case.update.muac",  # Found!
        ... ])
        11.0
    """
    for path in paths:
        value = extract_json_path(json_obj, path)
        if value is not None:
            return value
    return None


def safe_int(value: Any, default: int = 0) -> int:
    """
    Safely convert value to integer.

    Args:
        value: Value to convert
        default: Default value if conversion fails

    Returns:
        Integer value or default

    Examples:
        >>> safe_int("5")
        5
        >>> safe_int("5.7")
        5
        >>> safe_int(None)
        0
        >>> safe_int("invalid", default=-1)
        -1
    """
    if value is None:
        return default

    try:
        if isinstance(value, str):
            # Try to handle decimal strings
            return int(float(value))
        return int(value)
    except (ValueError, TypeError):
        return default


def safe_float(value: Any, default: float = 0.0) -> float:
    """
    Safely convert value to float.

    Args:
        value: Value to convert
        default: Default value if conversion fails

    Returns:
        Float value or default

    Examples:
        >>> safe_float("5.5")
        5.5
        >>> safe_float("5")
        5.0
        >>> safe_float(None)
        0.0
        >>> safe_float("invalid", default=-1.0)
        -1.0
    """
    if value is None:
        return default

    try:
        return float(value)
    except (ValueError, TypeError):
        return default


def safe_bool(value: Any, default: bool = False) -> bool:
    """
    Safely convert value to boolean.

    Args:
        value: Value to convert
        default: Default value if value is None

    Returns:
        Boolean value

    Examples:
        >>> safe_bool("yes")
        True
        >>> safe_bool("no")
        False
        >>> safe_bool("1")
        True
        >>> safe_bool(None)
        False
    """
    if value is None:
        return default

    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        return value.lower() in ("yes", "true", "1", "y")

    return bool(value)


def aggregate_sum(values: list[Any]) -> float:
    """
    Sum numeric values, ignoring None and non-numeric.

    Args:
        values: List of values to sum

    Returns:
        Sum of numeric values

    Examples:
        >>> aggregate_sum([1, 2, 3])
        6.0
        >>> aggregate_sum([1, None, 3])
        4.0
        >>> aggregate_sum([1, "2", 3])
        6.0
        >>> aggregate_sum([])
        0.0
    """
    total = 0.0
    for value in values:
        if value is not None:
            try:
                total += float(value)
            except (ValueError, TypeError):
                continue
    return total


def aggregate_avg(values: list[Any]) -> float | None:
    """
    Average numeric values, ignoring None and non-numeric.

    Args:
        values: List of values to average

    Returns:
        Average of numeric values, or None if no valid values

    Examples:
        >>> aggregate_avg([1, 2, 3])
        2.0
        >>> aggregate_avg([1, None, 3])
        2.0
        >>> aggregate_avg([])
        None
    """
    numeric_values = []
    for value in values:
        if value is not None:
            try:
                numeric_values.append(float(value))
            except (ValueError, TypeError):
                continue

    if not numeric_values:
        return None

    return sum(numeric_values) / len(numeric_values)


def aggregate_count(values: list[Any]) -> int:
    """
    Count non-None values.

    Args:
        values: List of values to count

    Returns:
        Count of non-None values

    Examples:
        >>> aggregate_count([1, 2, 3])
        3
        >>> aggregate_count([1, None, 3])
        2
        >>> aggregate_count([])
        0
    """
    return sum(1 for v in values if v is not None)


def aggregate_min(values: list[Any]) -> float | None:
    """
    Find minimum numeric value, ignoring None and non-numeric.

    Args:
        values: List of values

    Returns:
        Minimum value or None if no valid values

    Examples:
        >>> aggregate_min([1, 2, 3])
        1.0
        >>> aggregate_min([1, None, 3])
        1.0
        >>> aggregate_min([])
        None
    """
    numeric_values = []
    for value in values:
        if value is not None:
            try:
                numeric_values.append(float(value))
            except (ValueError, TypeError):
                continue

    if not numeric_values:
        return None

    return min(numeric_values)


def aggregate_max(values: list[Any]) -> float | None:
    """
    Find maximum numeric value, ignoring None and non-numeric.

    Args:
        values: List of values

    Returns:
        Maximum value or None if no valid values

    Examples:
        >>> aggregate_max([1, 2, 3])
        3.0
        >>> aggregate_max([1, None, 3])
        3.0
        >>> aggregate_max([])
        None
    """
    numeric_values = []
    for value in values:
        if value is not None:
            try:
                numeric_values.append(float(value))
            except (ValueError, TypeError):
                continue

    if not numeric_values:
        return None

    return max(numeric_values)


def aggregate_list(values: list[Any]) -> list[Any]:
    """
    Collect unique non-None values.

    Args:
        values: List of values

    Returns:
        List of unique non-None values

    Examples:
        >>> aggregate_list([1, 2, 2, 3])
        [1, 2, 3]
        >>> aggregate_list([1, None, 2])
        [1, 2]
        >>> aggregate_list([])
        []
    """
    seen = set()
    result = []
    for value in values:
        if value is not None and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def aggregate_first(values: list[Any]) -> Any | None:
    """
    Get first non-None value.

    Args:
        values: List of values

    Returns:
        First non-None value or None if all None

    Examples:
        >>> aggregate_first([None, 2, 3])
        2
        >>> aggregate_first([1, 2, 3])
        1
        >>> aggregate_first([None, None])
        None
    """
    for value in values:
        if value is not None:
            return value
    return None


def aggregate_last(values: list[Any]) -> Any | None:
    """
    Get last non-None value.

    Args:
        values: List of values

    Returns:
        Last non-None value or None if all None

    Examples:
        >>> aggregate_last([1, 2, None])
        2
        >>> aggregate_last([1, 2, 3])
        3
        >>> aggregate_last([None, None])
        None
    """
    for value in reversed(values):
        if value is not None:
            return value
    return None


def aggregate_count_unique(values: list[Any]) -> int:
    """
    Count unique non-None values.

    Args:
        values: List of values

    Returns:
        Count of unique non-None values

    Examples:
        >>> aggregate_count_unique([1, 2, 2, 3])
        3
        >>> aggregate_count_unique([1, None, 2])
        2
        >>> aggregate_count_unique([])
        0
    """
    return len({v for v in values if v is not None})


def apply_aggregation(aggregation_type: str, values: list[Any]) -> Any:
    """
    Apply aggregation function based on type string.

    Args:
        aggregation_type: Type of aggregation ("sum", "avg", "count", etc.)
        values: List of values to aggregate

    Returns:
        Aggregated result

    Raises:
        ValueError: If aggregation type is unknown

    Examples:
        >>> apply_aggregation("sum", [1, 2, 3])
        6.0
        >>> apply_aggregation("avg", [1, 2, 3])
        2.0
        >>> apply_aggregation("count", [1, None, 3])
        2
    """
    aggregation_map = {
        "sum": aggregate_sum,
        "avg": aggregate_avg,
        "count": aggregate_count,
        "min": aggregate_min,
        "max": aggregate_max,
        "list": aggregate_list,
        "first": aggregate_first,
        "last": aggregate_last,
        "count_unique": aggregate_count_unique,
    }

    if aggregation_type not in aggregation_map:
        raise ValueError(f"Unknown aggregation type: {aggregation_type}")

    return aggregation_map[aggregation_type](values)
