"""What is in ``form_json``, so a person or an agent can find the field they mean.

A question like "hospital vs home births by LLO" lives in a form field nobody
remembers the path of. This samples recent visits from each opportunity, walks
every form, and reports each leaf path with how often it is filled and the SQL
that reads it.

Values are shown ONLY for categorical fields, and only when every value was
seen at least ``MIN_VALUE_COUNT`` times among at most ``MAX_CATEGORIES``
distinct ones. That admits "hospital / home / clinic" and suppresses names,
phone numbers, ids, free text and coordinates by construction -- they are
high-cardinality or rare -- without a list of field names to keep current.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from django.db.models import Count, Max, Min

from connect_labs.labs.analysis.backends.sql.cache import visits_last_read, visits_read_empty
from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
from connect_labs.labs.analysis.backends.sql.single_flight import being_rebuilt
from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
from connect_labs.labs.deid import fieldscan

from .scope import Opportunity

SAMPLE_PER_OPPORTUNITY = 300
MAX_CATEGORIES = 12
MIN_VALUE_COUNT = 5
MAX_VALUE_LENGTH = 60


def _current_rows(opp_id: int):
    base = RawVisitCache.objects.filter(opportunity_id=opp_id, pipeline_id=USER_VISITS_RAW_SLOT, visit_count__gt=0)
    generation = base.aggregate(v=Max("visit_count"))["v"]
    if generation is None:
        return RawVisitCache.objects.none()
    return base.filter(visit_count=generation)


def cache_status(opps: list[Opportunity]) -> list[dict]:
    """How much of each opportunity is in the cache right now."""
    out = []
    for o in opps:
        rows = _current_rows(o.id)
        stats = rows.aggregate(
            cached_at=Max("created_at"),
            expires_at=Max("expires_at"),
            latest_visit=Max("visit_date"),
            label=Max("visit_count"),
        )
        count = rows.count()
        out.append(
            {
                "opportunity_id": o.id,
                "opportunity_name": o.name,
                "llo": o.llo,
                "cached_visits": count,
                # A copy holding fewer rows than its own label lost rows after it was
                # written; it is not a complete load, and warming replaces it.
                "complete": not count or count >= (stats["label"] or 0),
                "cached_at": stats["cached_at"].isoformat() if stats["cached_at"] else None,
                "latest_visit_date": stats["latest_visit"].isoformat() if stats["latest_visit"] else None,
            }
        )
    return out


def cached_at(opps: list[Opportunity]) -> dict[int, str | None]:
    """When each opportunity's cached visits were loaded (ISO), or None when nothing is:
    how fresh a query over them is. ``cache_status`` without the counts."""
    out = {}
    for o in opps:
        when = _current_rows(o.id).aggregate(at=Max("created_at"))["at"]
        out[o.id] = when.isoformat() if when else None
    return out


def reads(opps: list[Opportunity]) -> list[dict]:
    """What a query over each opportunity's ``visits`` would read, in the shape the follow-up tools' ``reads`` has:
    ``read_at``, when the stored copy was read (its oldest row; None with no copy), and

    ``state``: ``loaded`` (a load that found no visits too);
    ``partial`` (rows were lost after the copy was stored); ``reloading`` (no copy, and one is
    being read now) or ``not_loaded`` (no copy: cleared, expired or never read). Without a whole copy, also
    ``last_read_at``: when the visits were last stored, if that was in the last 30 days."""
    ids = [o.id for o in opps]
    held: dict[int, dict] = {}
    rows = (
        RawVisitCache.objects.filter(opportunity_id__in=ids, pipeline_id=USER_VISITS_RAW_SLOT, visit_count__gt=0)
        .values("opportunity_id", "visit_count")
        .annotate(n=Count("id"), at=Min("created_at"))
        .order_by("visit_count")
    )
    for r in rows:  # the largest label last: the one generation ``engine.visits_cte`` serves
        held[r["opportunity_id"]] = r
    short = [i for i in ids if i not in held or held[i]["n"] < held[i]["visit_count"]]
    empty = visits_read_empty([i for i in short if i not in held]) if short else {}
    short = [i for i in short if i not in empty]
    loading = being_rebuilt([i for i in short if i not in held], USER_VISITS_RAW_SLOT)
    last = visits_last_read(short) if short else {}
    out = []
    for i in ids:
        copy = held.get(i)
        entry = {"opportunity_id": i, "read_at": copy["at"].isoformat() if copy else empty.get(i), "state": "loaded"}
        if i in short:
            entry["state"] = "partial" if copy else "reloading" if i in loading else "not_loaded"
            entry["last_read_at"] = last.get(i)
        out.append(entry)
    return out


def reads_during(before: list[dict], after: list[dict]) -> list[dict]:
    """``reads`` for a query that ran between the two. It chose its rows at some moment in between, so an opportunity
    is ``loaded`` only when the same copy stood at both ends: one cleared, or replaced, meanwhile is not vouched for.
    """
    out = []
    for was, now in zip(before, after):
        if was["state"] != "loaded" or now == was:
            out.append(was)
        elif now["state"] != "loaded":
            out.append(now)
        else:
            out.append({**was, "state": "reloading", "last_read_at": now["read_at"]})
    return out


def _accessor(path: tuple) -> str:
    if "[]" in path:
        head = path[: path.index("[]")]
        rest = path[path.index("[]") + 1 :]
        tail = f" ->> '{rest[-1]}'" if len(rest) == 1 else f" #>> '{{{','.join(rest)}}}'" if rest else ""
        return f"jsonb_array_elements(form_json #> '{{{','.join(head)}}}') AS item -- repeat group; then item{tail}"
    return f"form_json #>> '{{{','.join(path)}}}'"


def _kind(values: Counter) -> str:
    kinds = set()
    for v in values:
        if isinstance(v, bool):
            kinds.add("boolean")
        elif isinstance(v, int | float):
            kinds.add("number")
        elif isinstance(v, str):
            s = v.strip()
            if len(s) == 10 and s[4:5] == "-" and s[7:8] == "-":
                kinds.add("date")
            else:
                try:
                    float(s)
                    kinds.add("number")
                except ValueError:
                    kinds.add("text")
        elif v is None:
            continue
        else:
            kinds.add("other")
    return kinds.pop() if len(kinds) == 1 else "mixed" if kinds else "empty"


def describe_fields(opps: list[Opportunity], sample: int = SAMPLE_PER_OPPORTUNITY) -> dict:
    """Every form field across a recent sample of ``opps``' visits."""
    filled: dict[tuple, int] = defaultdict(int)
    values: dict[tuple, Counter] = defaultdict(Counter)
    per_form: dict[tuple, set] = defaultdict(set)
    sampled = 0
    for o in opps:
        forms = _current_rows(o.id).order_by("-visit_date", "-id").values_list("form_json", "deliver_unit")[:sample]
        for form_json, deliver_unit in forms:
            sampled += 1
            leaves = fieldscan.walk(form_json or {})
            seen = set()
            seen_values = set()
            for path, value in leaves:
                if value in (None, ""):
                    continue
                if path not in seen:
                    filled[path] += 1
                    seen.add(path)
                    if deliver_unit:
                        per_form[path].add(deliver_unit)
                # Count VISITS per value, not leaves: a repeat group can carry one
                # visit's value many times, and one submission must never be enough
                # to clear MIN_VALUE_COUNT.
                key = (path, value if not isinstance(value, str) else value[:MAX_VALUE_LENGTH])
                if key not in seen_values:
                    seen_values.add(key)
                    values[path][key[1]] += 1

    fields = []
    for path, count in filled.items():
        counter = values[path]
        categorical = len(counter) <= MAX_CATEGORIES and min(counter.values()) >= MIN_VALUE_COUNT
        entry = {
            "path": ".".join(path),
            "sql": _accessor(path),
            "type": _kind(counter),
            "filled_pct": round(100 * count / sampled, 1) if sampled else 0.0,
            "distinct_in_sample": len(counter),
            "deliver_units": sorted(per_form[path])[:5],
        }
        if categorical:
            entry["values"] = [{"value": v, "count": n} for v, n in counter.most_common()]
        fields.append(entry)
    fields.sort(key=lambda f: (f["path"].startswith("form.meta"), f["path"]))
    return {"sampled_visits": sampled, "fields": fields}


def search_fields(described: dict, text: str | None) -> dict:
    """Narrow a description to fields whose path, or one of whose values, contains ``text`` -- or, for
    several texts separated by commas, any of them."""
    needles = [t.strip().lower() for t in (text or "").split(",") if t.strip()]
    if not needles:
        return described

    def matches(f: dict) -> bool:
        said = [f["path"].lower(), *(str(v["value"]).lower() for v in f.get("values") or [])]
        return any(n in s for n in needles for s in said)

    return {**described, "fields": [f for f in described["fields"] if matches(f)], "search": text}


#: The most characters of ``fields`` an agent is sent. A programme's forms can hold a thousand fields
#: (over 400,000 characters), and an answer too long to receive hides everything else in it.
AGENT_FIELDS_CHARS = 12_000


def fit_for_agent(
    fields: list[dict], *, searched: bool, room: int = AGENT_FIELDS_CHARS
) -> tuple[list[dict], str | None]:
    """``fields`` within ``room`` characters, and a note saying what was left out (None: nothing).

    After a search, whole entries, the most often filled first. Without one, only the paths, so the agent
    sees what the forms hold and searches for the one it needs."""
    if len(json.dumps(fields, default=str)) <= room:
        return fields, None
    # The sort is stable: with fill rates withheld, the order stays by path.
    ranked = sorted(fields, key=lambda f: (f["path"].startswith("form.meta"), -(f.get("filled_pct") or 0)))
    kept, used = [], 0
    for f in ranked:
        entry = f if searched else {k: f[k] for k in ("path", "filled_pct") if k in f}
        size = len(json.dumps(entry, default=str)) + 2
        if used + size > room:
            break
        kept.append(entry)
        used += size
    order = "the most often filled" if any("filled_pct" in f for f in ranked) else "the first"
    if searched:
        return kept, f"{len(kept)} of the {len(fields)} fields that match, {order}. Search for something narrower."
    return kept, (
        f"Only the paths of {len(kept)} of {len(fields)} form fields, {order}. For a field's SQL, type and values, "
        "or one not listed, call data_describe again with `field_search`: several words separated by commas find "
        "any of them ('weight, birth, discharge')."
    )
