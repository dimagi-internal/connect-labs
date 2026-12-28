"""CommCare HQ forms and cases kept up to date in place (cchq_feed.py, ``data_source.incremental``).

A plain cchq_forms / cchq_cases slot expires hourly and the next reader downloads it whole again, so every
row gets a new ``changed_at`` and a live preview keyed on the cache is rebuilt hourly whether or not HQ
changed (MBW opp 765, 7 Dec 2026). These pin the feed that replaces that for an opted-in pipeline: one
whole read, then only what HQ re-indexed, rows untouched when nothing changed, archived and deleted rows
removed, and rows identical to the whole fetch's in every field a pipeline reads.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql import cchq_feed, incremental
from connect_labs.labs.analysis.backends.sql.cache import raw_row
from connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher import (
    fetch_cchq_cases_as_visit_dicts,
    normalize_cchq_case_to_visit_dict,
)
from connect_labs.labs.analysis.backends.sql.cchq_fetcher import (
    fetch_cchq_forms_as_visit_dicts,
    normalize_cchq_form_to_visit_dict,
)
from connect_labs.labs.analysis.backends.sql.models import RawSlotState, RawVisitCache
from connect_labs.labs.analysis.config import DataSourceConfig, raw_cache_slot
from connect_labs.workflow import preview_build

OPP = 765
FORMS_PIPELINE = 26665
CASES_PIPELINE = 26666
BASE = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
XMLNS = "http://openrosa.org/formdesigner/register-mother"


def stamp(minutes: int) -> str:
    return (BASE + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def form(i, *, minutes=None, answer="yes", archived=False):
    return {
        "id": f"f{i}",
        "received_on": stamp(i),
        "indexed_on": stamp(i if minutes is None else minutes),
        "archived": archived,
        "form": {"meta": {"username": f"flw{i % 3}"}, "eligible_full_intervention_bonus": answer, "@name": "Reg"},
    }


def case(i, *, minutes=None, visit_type="ANC Visit", closed=False):
    return {
        "case_id": f"c{i}",
        "case_name": f"Case {i}",
        "case_type": "visit",
        "owner_id": "o1",
        "date_opened": stamp(i),
        "closed": closed,
        "indexed_on": stamp(i if minutes is None else minutes),
        "properties": {"mother_case_id": f"m{i}", "visit_type": visit_type},
        "indices": {},
    }


class FakeHQ:
    """CommCare HQ's form and case APIs as the incremental readers use them: ordered by indexed_on, forms from
    ``indexed_on_start`` (inclusive), cases after ``indexed_on.gt``. Archived forms only when asked for."""

    def __init__(self, forms=(), cases=()):
        self.forms = {f["id"]: dict(f) for f in forms}
        self.cases = {c["case_id"]: dict(c) for c in cases}
        self.calls = []
        self.fail_after = None

    @staticmethod
    def _at(text):
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).replace(tzinfo=None)

    def _serve(self, rows, since, inclusive):
        out = sorted(rows, key=lambda r: self._at(r["indexed_on"]))
        if since:
            cut = datetime.fromisoformat(since)
            out = [
                r for r in out if (self._at(r["indexed_on"]) >= cut if inclusive else self._at(r["indexed_on"]) > cut)
            ]
        for n, row in enumerate(out):
            if self.fail_after is not None and n >= self.fail_after:
                raise RuntimeError("HQ answered 502")
            yield dict(row)

    def iter_forms_since(self, indexed_on_start=None, *, xmlns=None, app_id=None, include_archived=True):
        self.calls.append(("forms", indexed_on_start, xmlns, app_id, include_archived))
        rows = [f for f in self.forms.values() if include_archived or not f.get("archived")]
        return self._serve(rows, indexed_on_start, True)

    def iter_cases_since(self, indexed_on_start=None, *, case_type=None):
        self.calls.append(("cases", indexed_on_start, case_type))
        return self._serve(self.cases.values(), indexed_on_start, False)

    # The whole fetch's reads (fetch_forms never asks for archived forms).
    def fetch_forms(self, xmlns=None, app_id=None, received_on_start=None, raise_on_http_error=False):
        return [dict(f) for f in sorted(self.forms.values(), key=lambda f: f["received_on"]) if not f["archived"]]

    def fetch_cases(self, case_type=None, raise_on_http_error=False):
        return [dict(c) for c in self.cases.values()]

    def check_token_valid(self):
        return True

    def verify_hq_access(self):
        return True

    def get_form_xmlns(self, app_id, form_name):
        return XMLNS


@pytest.fixture
def hq(monkeypatch):
    holder = SimpleNamespace(
        hq=FakeHQ([form(i) for i in range(1, 8)], [case(i) for i in range(1, 6)]),
        target={"domain": "ccc-mbw", "xmlns": XMLNS, "app_id": "app1"},
        case_target={"domain": "ccc-mbw", "case_type": "visit"},
    )
    monkeypatch.setattr(
        "connect_labs.labs.analysis.backends.sql.cchq_fetcher.resolve_cchq_form_target",
        lambda *a, **k: (holder.hq, holder.target),
    )
    monkeypatch.setattr(
        "connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher.resolve_cchq_case_target",
        lambda *a, **k: (holder.hq, holder.case_target),
    )
    monkeypatch.setattr(cchq_feed._CchqFeed, "_client", lambda self, target: holder.hq)
    monkeypatch.setattr(cchq_feed, "PAGE", 3)
    # Every catch-up asks HQ here; the gap has its own tests.
    monkeypatch.setattr(cchq_feed, "MIN_GAP_MINUTES", 0)
    return holder


def forms_config(**extra):
    ds = DataSourceConfig(
        type="cchq_forms", form_name="Register Mother", app_id_source="opportunity", incremental=True, **extra
    )
    return SimpleNamespace(data_source=ds, raw_slot_id=raw_cache_slot(FORMS_PIPELINE, "cchq_forms"))


def cases_config():
    ds = DataSourceConfig(type="cchq_cases", case_type="visit", incremental=True)
    return SimpleNamespace(data_source=ds, raw_slot_id=raw_cache_slot(CASES_PIPELINE, "cchq_cases"))


def catch_up(config=None, token="hq-tok"):
    return incremental.maintain_raw(config or forms_config(), OPP, access_token="connect-tok", cchq={"token": token})


def rows(slot=FORMS_PIPELINE):
    return RawVisitCache.objects.filter(opportunity_id=OPP, pipeline_id=slot)


def state(slot=FORMS_PIPELINE):
    return RawSlotState.objects.get(opportunity_id=OPP, slot_id=slot)


def age(slot=FORMS_PIPELINE, **stamps):
    s = state(slot)
    c = dict(s.source_cursor)
    for key, delta in stamps.items():
        c[key] = (timezone.now() - delta).isoformat()
    s.source_cursor = c
    s.save()


def stamps(slot=FORMS_PIPELINE):
    return dict(rows(slot).values_list("visit_id", "changed_at"))


# -- configuration and routing ----------------------------------------------------------------


def test_only_an_opted_in_cchq_source_is_a_feed_and_it_keeps_its_own_slot():
    plain = SimpleNamespace(data_source=DataSourceConfig(type="cchq_forms", form_name="Register Mother"))
    assert not incremental.maintains_in_place(plain), "a plain cchq_forms source is fetched whole, as before"
    assert incremental.maintains_in_place(forms_config())
    assert incremental.maintains_in_place(cases_config())
    assert forms_config().raw_slot_id == FORMS_PIPELINE, "the pipeline's own slot under the opportunity, unchanged"
    assert incremental.source_rows_cte(forms_config()) == "", "the slot holds the contents: the table is the source"


def test_incremental_is_refused_where_it_cannot_mean_anything():
    with pytest.raises(ValueError, match="only valid for type='cchq_forms' or 'cchq_cases'"):
        DataSourceConfig(type="connect_csv", incremental=True)
    with pytest.raises(ValueError, match="form_lookback_days"):
        DataSourceConfig(type="cchq_forms", form_name="X", incremental=True, form_lookback_days=30)


def test_a_stored_schema_opts_in_only_with_a_real_true():
    from connect_labs.workflow.data_access import PipelineDataAccess

    def parsed(value):
        pda = PipelineDataAccess.__new__(PipelineDataAccess)
        pda.request = None
        source = {"type": "cchq_forms", "form_name": "Register Mother"}
        if value is not None:
            source["incremental"] = value
        schema = {"fields": [{"name": "x", "path": "form.x"}], "data_source": source}
        return pda._schema_to_config(schema, 1).data_source.incremental

    assert parsed(True) is True
    assert parsed(False) is False and parsed(None) is False
    for wrong in ("true", 1, "yes"):
        with pytest.raises(ValueError, match="must be true or false"):
            parsed(wrong)


# -- forms ------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_first_catch_up_reads_every_form_into_the_pipelines_slot(hq):
    assert catch_up() == 7
    assert rows().count() == 7
    assert set(rows().values_list("visit_count", flat=True)) == {incremental.MAINTAINED_LABEL}
    s = state()
    assert s.source_cursor["target"] == hq.target and s.source_cursor["full_checked_at"]
    assert hq.hq.calls[0] == ("forms", None, XMLNS, "app1", True), "the whole history, archived included"


@pytest.mark.django_db
def test_a_later_catch_up_reads_from_the_watermark_less_the_overlap_and_writes_nothing_unchanged(hq):
    catch_up()
    before = stamps()
    updated = state().updated_at
    catch_up()
    since = hq.hq.calls[-1][1]
    assert since == (BASE + timedelta(minutes=7) - timedelta(minutes=10)).replace(tzinfo=None).isoformat()
    assert stamps() == before, "rows read again with the same contents are not rewritten"
    assert state().updated_at > updated, "but the slot is marked caught up"


@pytest.mark.django_db
def test_a_form_hq_makes_visible_late_still_arrives(hq):
    """HQ indexes asynchronously: a form can appear with an indexed_on a little before the newest one seen."""
    catch_up()
    hq.hq.forms["f8"] = form(8, minutes=7 - 5)  # indexed 5 minutes before the watermark, seen only now
    catch_up()
    assert rows().filter(visit_id="f8").exists()


@pytest.mark.django_db
def test_a_page_whose_write_fails_leaves_the_watermark_at_the_page_before(hq, monkeypatch):
    calls = {"n": 0}
    real = cchq_feed._CchqFeed._write

    def failing(self, *a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("database went away")
        return real(self, *a, **k)

    monkeypatch.setattr(cchq_feed._CchqFeed, "_write", failing)
    with pytest.raises(RuntimeError):
        catch_up()
    s = state()
    assert rows().count() == 3
    assert (s.source_cursor or {}).get("watermark", "").startswith("2026-12-01T08:03:00"), "not the unwritten page's"


@pytest.mark.django_db
def test_an_edited_form_is_the_only_row_rewritten(hq):
    catch_up()
    before, generation = stamps(), state().generation
    hq.hq.forms["f2"] = form(2, minutes=60, answer="no")
    catch_up()
    after = stamps()
    assert [k for k in after if after[k] != before[k]] == ["f2"]
    assert rows().get(visit_id="f2").form_json["form"]["eligible_full_intervention_bonus"] == "no"
    assert state().generation == generation + 1


@pytest.mark.django_db
def test_a_reindex_with_no_change_is_not_a_change(hq):
    catch_up()
    before = stamps()
    hq.hq.forms["f3"] = form(3, minutes=90)
    catch_up()
    assert stamps() == before


@pytest.mark.django_db
def test_an_archived_form_leaves_and_the_fingerprint_moves(hq):
    catch_up()
    fp = preview_build.data_fingerprint([OPP], [FORMS_PIPELINE])
    hq.hq.forms["f4"] = form(4, minutes=60, archived=True)
    catch_up()
    assert not rows().filter(visit_id="f4").exists()
    preview_build.forget_fingerprint([OPP], [FORMS_PIPELINE])
    assert preview_build.data_fingerprint([OPP], [FORMS_PIPELINE]) != fp


@pytest.mark.django_db
def test_the_full_check_removes_a_form_hq_no_longer_has_and_the_fingerprint_moves(hq):
    catch_up()
    del hq.hq.forms["f1"]  # f1 is the OLDEST row: removing it moves no row's changed_at
    catch_up()
    assert rows().filter(visit_id="f1").exists(), "a delta cannot see a deletion"
    fp = preview_build.data_fingerprint([OPP], [FORMS_PIPELINE])
    age(full_checked_at=timedelta(hours=cchq_feed.FULL_CHECK_HOURS + 1))
    catch_up()
    assert not rows().filter(visit_id="f1").exists()
    assert rows().count() == 6
    preview_build.forget_fingerprint([OPP], [FORMS_PIPELINE])
    assert preview_build.data_fingerprint([OPP], [FORMS_PIPELINE]) != fp, "a removal alone moves the fingerprint"


@pytest.mark.django_db
def test_with_no_commcare_access_a_recent_slot_is_served_then_refused_as_the_whole_fetch_was(hq):
    from connect_labs.labs.integrations.commcare.api_client import CCHQ_HEADLESS_MARK, CCHQHeadlessError

    def headless(cchq):
        return incremental.maintain_raw(forms_config(), OPP, access_token="connect-tok", cchq=cchq)

    with pytest.raises(CCHQHeadlessError, match=CCHQ_HEADLESS_MARK):
        headless(None)  # never filled: no silent empty slot
    catch_up()
    before, calls = stamps(), len(hq.hq.calls)
    assert headless(None) == 0 and headless({"token": None}) == 0
    assert stamps() == before and len(hq.hq.calls) == calls, "served as it is, HQ not asked"
    age(caught_up_at=timedelta(hours=cchq_feed.HELD_WITHOUT_ACCESS_HOURS, minutes=1))
    with pytest.raises(CCHQHeadlessError):
        headless(None)
    assert stamps() == before, "refused, rows kept for the next reader with access"


@pytest.mark.django_db
def test_a_walk_that_fails_part_way_resumes_after_the_last_page_written(hq):
    hq.hq.fail_after = 4  # pages of 3: the first page is written, then HQ fails inside the second
    with pytest.raises(RuntimeError):
        catch_up()
    assert rows().count() == 3
    mark = state().source_cursor["watermark"]
    assert mark.startswith("2026-12-01T08:03:00"), "the watermark is the last row WRITTEN"
    assert not state().source_cursor.get("full_checked_at"), "the first read is not finished"
    hq.hq.fail_after = None
    catch_up()
    assert rows().count() == 7, "resumed: nothing lost"
    assert state().source_cursor.get("full_checked_at")


@pytest.mark.django_db
def test_a_moved_target_at_the_full_check_starts_the_slot_over(hq):
    catch_up()
    hq.target = {"domain": "ccc-mbw", "xmlns": "http://other", "app_id": "app2"}
    hq.hq.forms = {f["id"]: f for f in [form(i) for i in (20, 21)]}
    age(full_checked_at=timedelta(hours=cchq_feed.FULL_CHECK_HOURS + 1))
    seen = len(hq.hq.calls)
    catch_up()
    assert sorted(rows().values_list("visit_id", flat=True)) == ["f20", "f21"]
    assert hq.hq.calls[seen:] == [("forms", None, "http://other", "app2", True)], "one whole read of the new target"
    assert state().source_cursor["target"] == hq.target


@pytest.mark.django_db
def test_no_form_namespace_found_empties_the_slot_as_the_whole_fetch_returns_none(hq, monkeypatch):
    hq.target = None
    assert catch_up() == 0
    assert rows().count() == 0
    hq.target = {"domain": "ccc-mbw", "xmlns": XMLNS, "app_id": "app1"}
    catch_up()
    assert rows().count() == 7
    hq.target = None
    age(full_checked_at=timedelta(hours=cchq_feed.FULL_CHECK_HOURS + 1))
    catch_up()
    assert rows().count() == 0, "the form went away in HQ: so do its rows"
    s = state()
    generation, fresh = s.generation, s.updated_at
    age(full_checked_at=timedelta(hours=cchq_feed.FULL_CHECK_HOURS + 1))
    catch_up()
    assert state().generation == generation, "emptying an empty slot is not a change"
    assert state().updated_at > fresh, "but it counts as caught up (no refresh loop)"
    monkeypatch.setattr(cchq_feed, "MIN_GAP_MINUTES", 5)
    resolved = []
    monkeypatch.setattr(
        "connect_labs.labs.analysis.backends.sql.cchq_fetcher.resolve_cchq_form_target",
        lambda *a, **k: resolved.append(1) or (hq.hq, hq.target),
    )
    catch_up()
    assert resolved == [], "a source with nothing to read is not asked again within the gap"
    monkeypatch.setattr(cchq_feed, "MIN_GAP_MINUTES", 0)
    hq.target = {"domain": "ccc-mbw", "xmlns": XMLNS, "app_id": "app1"}
    age(full_checked_at=timedelta(hours=cchq_feed.FULL_CHECK_HOURS + 1))
    catch_up()
    assert rows().count() == 7, "found again: read whole again"


@pytest.mark.django_db
def test_a_slot_caught_up_minutes_ago_is_served_without_asking_hq(hq, monkeypatch):
    monkeypatch.setattr(cchq_feed, "MIN_GAP_MINUTES", 5)
    catch_up()
    calls = len(hq.hq.calls)
    hq.hq.forms["f9"] = form(9, minutes=60)
    assert catch_up() == 0 and len(hq.hq.calls) == calls, "within the gap HQ is not asked"
    age(caught_up_at=timedelta(minutes=5))
    catch_up()
    assert len(hq.hq.calls) > calls and rows().filter(visit_id="f9").exists(), "after it, the delta runs"
    calls = len(hq.hq.calls)
    age(full_checked_at=timedelta(hours=cchq_feed.FULL_CHECK_HOURS + 1))
    catch_up()
    assert len(hq.hq.calls) > calls, "a full check that is due is never held back by the gap"


@pytest.mark.django_db
def test_rows_a_whole_fetch_left_in_the_slot_are_dropped_before_the_first_read(hq):
    from connect_labs.labs.analysis.backends.sql.cchq_fetcher import normalize_cchq_form_to_visit_dict

    now = timezone.now()
    incremental.slot_state(OPP, FORMS_PIPELINE)  # the state exists; then a whole fetch still running finishes
    stale = [normalize_cchq_form_to_visit_dict(form(i), i) for i in (1, 2, 50)]
    RawVisitCache.objects.bulk_create(
        [raw_row(OPP, FORMS_PIPELINE, v, 3, now + timedelta(hours=1), False, now) for v in stale]
    )
    assert rows().count() == 3
    catch_up()
    assert rows().count() == 7 and not rows().exclude(visit_count=incremental.MAINTAINED_LABEL).exists()
    assert not rows().filter(visit_id="f50").exists()


@pytest.mark.django_db
def test_switching_incremental_off_drops_the_feed_slot_so_the_whole_fetch_reads_hq_again(hq):
    catch_up()
    assert rows().count() == 7
    assert incremental.drop_switched_off_feed(forms_config(), OPP) is False, "a feed keeps its slot"
    assert rows().count() == 7
    off = forms_config()
    off.data_source.incremental = False
    assert incremental.drop_switched_off_feed(off, OPP) is True
    assert rows().count() == 0
    assert not RawSlotState.objects.filter(opportunity_id=OPP, slot_id=FORMS_PIPELINE).exists()
    assert incremental.drop_switched_off_feed(off, OPP) is False, "nothing left to drop"
    csv = SimpleNamespace(data_source=DataSourceConfig(type="connect_csv"), raw_slot_id=-1)
    assert incremental.drop_switched_off_feed(csv, OPP) is False


def test_the_whole_fetch_branch_drops_a_switched_off_feed_slot_and_refetches():
    import inspect

    from connect_labs.labs.analysis import pipeline

    src = inspect.getsource(pipeline)
    at = src.index("if drop_switched_off_feed(config, opp_id):")
    assert "force_refresh = True" in src[at : at + 120]
    assert (
        src.index("if maintains_in_place(config):")
        < at
        < src.index("cached_result = _get_cached_for_stage(expected_count)")
    )


@pytest.mark.django_db
def test_a_row_with_no_id_is_skipped_and_a_row_seen_twice_keeps_the_later_copy(hq):
    hq.hq.forms["x"] = {**form(9), "id": ""}
    catch_up()
    assert not rows().filter(visit_id="").exists() and rows().count() == 7
    page = [form(5, answer="first"), form(5, minutes=6, answer="second")]
    feed = incremental.feed_for(forms_config(), "connect-tok", cchq={"token": "t"})
    s = state()
    cursor = dict(s.source_cursor)
    hq.hq.forms = {}
    monkey_iter = iter(page)
    feed._iter = lambda client, target, since: monkey_iter
    feed._walk(hq.hq, OPP, FORMS_PIPELINE, s, cursor, None, None, lambda m: None, None)
    assert rows().get(visit_id="f5").form_json["form"]["eligible_full_intervention_bonus"] == "second"


# -- cases ------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_cases_first_read_then_a_closed_case_is_an_update_and_a_purged_one_leaves_at_the_full_check(hq):
    assert catch_up(cases_config()) == 5
    assert rows(CASES_PIPELINE).count() == 5
    assert hq.hq.calls[-1] == ("cases", None, "visit")
    hq.hq.cases["c2"] = case(2, minutes=60, closed=True)
    catch_up(cases_config())
    assert hq.hq.calls[-1][1] is not None, "a delta after the first read"
    assert rows(CASES_PIPELINE).get(visit_id="c2").form_json["case"]["closed"] is True
    del hq.hq.cases["c1"]
    age(CASES_PIPELINE, full_checked_at=timedelta(hours=cchq_feed.FULL_CHECK_HOURS + 1))
    catch_up(cases_config())
    assert sorted(rows(CASES_PIPELINE).values_list("visit_id", flat=True)) == ["c2", "c3", "c4", "c5"]


# -- the rows are the whole fetch's ----------------------------------------------------------------

READ = ("visit_id", "username", "entity_id", "entity_name", "visit_date", "form_json", "status", "date_created")


def _columns(row):
    return {name: getattr(row, name) for name in READ}


@pytest.mark.django_db
def test_form_rows_equal_the_whole_fetchs_in_every_column_a_pipeline_reads(hq, monkeypatch):
    hq.hq.forms["f6"] = form(6, minutes=50, archived=True)
    monkeypatch.setattr(
        "connect_labs.labs.analysis.backends.sql.cchq_fetcher.fetch_opportunity_metadata",
        lambda token, opp: {"cc_domain": "ccc-mbw", "cc_app_id": "app1"},
    )
    monkeypatch.setattr(
        "connect_labs.labs.analysis.backends.sql.cchq_fetcher.CommCareDataAccess", lambda *a, **k: hq.hq
    )
    whole = fetch_cchq_forms_as_visit_dicts(
        None, forms_config().data_source, "connect-tok", OPP, cchq_access_token="t"
    )
    now = timezone.now()
    expected = {
        str(v["id"]): _columns(raw_row(OPP, 1, v, len(whole), now + timedelta(hours=1), False, now)) for v in whole
    }
    catch_up()
    got = {r.visit_id: _columns(r) for r in rows()}
    assert got == expected, "same rows, same values; the archived form is in neither"
    assert "f6" not in got


@pytest.mark.django_db
def test_case_rows_equal_the_whole_fetchs_in_every_column_a_pipeline_reads(hq, monkeypatch):
    monkeypatch.setattr(
        "connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher.fetch_opportunity_metadata",
        lambda token, opp: {"cc_domain": "ccc-mbw"},
    )
    monkeypatch.setattr(
        "connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher.CommCareDataAccess", lambda *a, **k: hq.hq
    )
    whole = fetch_cchq_cases_as_visit_dicts(
        None, cases_config().data_source, "connect-tok", OPP, cchq_access_token="t"
    )
    now = timezone.now()
    expected = {
        str(v["id"]): _columns(raw_row(OPP, 1, v, len(whole), now + timedelta(hours=1), False, now)) for v in whole
    }
    catch_up(cases_config())
    assert {r.visit_id: _columns(r) for r in rows(CASES_PIPELINE)} == expected


def test_the_feed_normalises_with_the_whole_fetchs_own_functions():
    f, c = form(1), case(1)
    feed_f = incremental.feed_for(forms_config(), "x", cchq={"token": "t"})
    feed_c = incremental.feed_for(cases_config(), "x", cchq={"token": "t"})
    assert feed_f._normalise(f, OPP) == normalize_cchq_form_to_visit_dict(f, 0)
    assert feed_c._normalise(c, OPP) == normalize_cchq_case_to_visit_dict(c, OPP, 0)


# -- who reads it, and when it is refreshed --------------------------------------------------------


def test_the_feed_is_handed_the_readers_commcare_access():
    feed = incremental.feed_for(forms_config(), "connect-tok", cchq={"request": "req", "token": "hq"})
    assert (feed.access_token, feed.request, feed.cchq_token) == ("connect-tok", "req", "hq")
    connect = SimpleNamespace(data_source=SimpleNamespace(type="connect_visits_feed"))
    assert not hasattr(incremental.feed_for(connect, "connect-tok", cchq={"token": "hq"}), "cchq_token")


@pytest.mark.django_db
def test_a_reports_cchq_feed_slot_asks_for_a_refresh_once_it_is_an_hour_old(hq):
    catch_up()
    assert preview_build.feed_needs_refresh([OPP], [FORMS_PIPELINE]) is False
    RawSlotState.objects.filter(opportunity_id=OPP, slot_id=FORMS_PIPELINE).update(
        updated_at=timezone.now() - timedelta(minutes=preview_build.FRESH_MINUTES + 1)
    )
    assert preview_build.feed_needs_refresh([OPP], [FORMS_PIPELINE]) is True
    assert preview_build.feed_needs_refresh([OPP]) is False, "without slots: the Connect feed only, as before"
    assert preview_build.feed_needs_refresh([OPP], [99999]) is False, "another report's stale slot is not this one's"


def test_the_visit_cache_treats_a_cchq_feed_as_maintained_but_not_as_the_visits_feed():
    from connect_labs.workflow.visit_cache import _feed_only, _is_feed

    feed_mgr = SimpleNamespace(config=forms_config())
    plain_mgr = SimpleNamespace(config=SimpleNamespace(data_source=DataSourceConfig(type="cchq_forms", form_name="X")))
    assert _is_feed(feed_mgr) and not _is_feed(plain_mgr)
    assert _feed_only([feed_mgr]) is False, "a CommCare feed says nothing about where Connect visits come from"


@pytest.mark.django_db
def test_a_changed_source_on_the_same_slot_starts_over(hq):
    catch_up()
    assert rows().count() == 7
    hq.target = {"domain": "ccc-mbw", "xmlns": "http://other", "app_id": "app1"}
    hq.hq.forms = {f["id"]: f for f in [form(i) for i in (30, 31)]}
    calls = len(hq.hq.calls)
    other = SimpleNamespace(
        data_source=DataSourceConfig(
            type="cchq_forms", form_name="Other Form", app_id_source="opportunity", incremental=True
        ),
        raw_slot_id=raw_cache_slot(FORMS_PIPELINE, "cchq_forms"),
    )
    catch_up(other)  # not due for a full check: the held target must not be reused
    assert sorted(rows().values_list("visit_id", flat=True)) == ["f30", "f31"]
    assert hq.hq.calls[calls:] == [("forms", None, "http://other", "app1", True)], "resolved again, read whole"


@pytest.mark.django_db
def test_whole_fetch_rows_found_after_the_first_read_start_the_slot_over(hq):
    from connect_labs.labs.analysis.backends.sql.cchq_fetcher import normalize_cchq_form_to_visit_dict

    catch_up()
    now = timezone.now()
    RawVisitCache.objects.bulk_create(
        [raw_row(OPP, FORMS_PIPELINE, normalize_cchq_form_to_visit_dict(form(50), 0), 9, now, False, now)]
    )
    catch_up()
    assert rows().count() == 7 and not rows().filter(visit_id="f50").exists()
    assert not rows().exclude(visit_count=incremental.MAINTAINED_LABEL).exists()


@pytest.mark.django_db
def test_a_whole_fetch_landing_during_the_walk_is_not_marked_complete(hq, monkeypatch):
    from connect_labs.labs.analysis.backends.sql.cchq_fetcher import normalize_cchq_form_to_visit_dict

    real = cchq_feed._CchqFeed._walk

    def walk_then_whole_fetch(self, *a, **k):
        read = real(self, *a, **k)
        now = timezone.now()
        RawVisitCache.objects.filter(opportunity_id=OPP, pipeline_id=FORMS_PIPELINE).delete()
        RawVisitCache.objects.bulk_create(
            [raw_row(OPP, FORMS_PIPELINE, normalize_cchq_form_to_visit_dict(form(60), 0), 9, now, False, now)]
        )
        return read

    monkeypatch.setattr(cchq_feed._CchqFeed, "_walk", walk_then_whole_fetch)
    catch_up()
    assert rows().count() == 0 and not state().source_cursor.get("full_checked_at"), "not saved as complete"
    monkeypatch.setattr(cchq_feed._CchqFeed, "_walk", real)
    catch_up()
    assert rows().count() == 7 and state().source_cursor.get("full_checked_at"), "the next read starts over"


@pytest.mark.django_db
def test_cache_only_reads_miss_while_a_switched_off_feed_holds_the_slot(hq):
    import inspect

    from connect_labs.labs.analysis import pipeline

    catch_up()
    off = forms_config()
    off.data_source.incremental = False
    assert incremental.switched_off_feed_holds(off, OPP) is True
    assert incremental.switched_off_feed_holds(forms_config(), OPP) is False
    for name in ("read_cached", "get_cached_result_only"):
        src = inspect.getsource(getattr(pipeline.AnalysisPipeline, name))
        at = src.index("switched_off_feed_holds(config, opp_id)")
        assert "return None" in src[at : at + 300], name
        assert at < src.index("self.backend.get_cached_"), f"{name} checks before reading the cache"
    incremental.drop_switched_off_feed(off, OPP)
    assert incremental.switched_off_feed_holds(off, OPP) is False


@pytest.mark.django_db
def test_a_whole_fetch_config_is_never_held_back_as_an_unfinished_stage():
    whole = SimpleNamespace(data_source=DataSourceConfig(type="cchq_forms", form_name="Register Mother"))
    assert incremental.visits_stage_unfinished(whole, OPP) is False
    assert incremental.visits_stage_unfinished(SimpleNamespace(), OPP) is False
    assert incremental.visits_stage_unfinished(None, OPP) is False
