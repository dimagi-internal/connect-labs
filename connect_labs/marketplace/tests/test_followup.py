"""The CHP RFI's follow-up form columns, read from its tracker tab. All values invented."""

import datetime as dt

import pytest
from django.urls import reverse

from connect_labs.marketplace import directory, followup, importer
from connect_labs.marketplace.testing import make_partner
from connect_labs.solicitations.local_models import Solicitation, SolicitationResponse
from connect_labs.supply_chain.runner import dimagi_org

HEADER = [
    "Timestamp",
    "Email Address",
    "Organization name",
    "Follow-up Form sent",
    "Date that Follow-up Form was sent",
    "Country",
    "Flags",
    "Recommended follow-up form",
    "Why",
    "Proposed location location and need sent",
]


def _line(stamp, email, name, sent, on="12/11/26", form=None, why="a reason", location=""):
    return [stamp, email, name, sent, on, "", "", sent if form is None else form, why, location]


# Sorted by name, not in the order of the form's own rows, as people keep it.
TRACKER = [
    HEADER,
    _line("11/9/2026 6:00:02", "o2@x.example", "Org 2", "Mother Baby Wellness"),
    _line("11/9/2026 6:00:01", "o1@x.example", "Org 1", "Child Health Campaigns", location="11/24/26"),
    _line("11/9/2026 6:00:00", "o0@x.example", "Org 0", "Kangaroo Care", on="11/23/26"),
    # Added by hand: no timestamp, a second form to somebody already sent one.
    _line("", "o1@x.example", "Org 1", "Kangaroo Care", on="12/15/26", form="", why=""),
    _line("", "nobody@x.example", "Nobody We Know", "Kangaroo Care", on="12/15/26", form=""),
]


class TestParse:
    def test_dates_are_month_first(self):
        assert followup.parse_date("12/11/26") == dt.date(2026, 12, 11)
        assert followup.parse_date("11/23/2026") == dt.date(2026, 11, 23)
        assert followup.parse_date("soon") is None and followup.parse_date("23/11/26") is None

    def test_columns_are_found_by_header_not_place(self):
        moved = [row[::-1] for row in TRACKER]
        assert followup.parse_tracker(moved) == followup.parse_tracker(TRACKER)

    def test_a_missing_column_is_refused(self):
        with pytest.raises(ValueError, match="follow-up form sent"):
            followup.parse_tracker([["Timestamp", "Email Address", "Organization name"]])
        with pytest.raises(ValueError):
            followup.parse_tracker([])

    def test_says_what_it_could_not_read(self):
        rows, problems = followup.parse_tracker([HEADER, _line("", "a@x.example", "A", "Something else", on="soon")])
        assert len(rows) == 1
        assert any("Something else" in p for p in problems) and any("soon" in p for p in problems)


@pytest.fixture
def user(db, django_user_model):
    return django_user_model.objects.create_user(username="staff", password="x", email="staff@dimagi.com")


@pytest.fixture
def chp_round(db):
    """Three applicants: the second applied in French, and the tracker has a different form for each."""
    round_ = Solicitation.objects.create(
        owner_org=dimagi_org(),
        slug=followup.ROUND_SLUG,
        title="Community Health RFI 2026",
        solicitation_type="eoi",
        status="closed",
        sa_access_state="ok",
        published_on=dt.date(2026, 10, 1),
        forms=[{"key": followup.TRACKER_FORM, "label": "English", "response_spreadsheet_id": "sheet-1"}],
    )
    for n in range(3):
        org = make_partner(f"Org {n}", f"O{n}", countries=["Nigeria"])
        SolicitationResponse.objects.create(
            solicitation=round_,
            llo_entity=org,
            source_form="chp-rfi-2026-fr" if n == 1 else "chp-rfi-2026-en",
            source_row=n + 2,
            org_name=org.name,
            submitted_by_email=f"o{n}@x.example",
            submission_date=dt.datetime(2026, 11, 9, 6, 0, n, tzinfo=dt.UTC),
            match_state="email",
            responses={"timestamp": f"11/9/2026 6:00:0{n}"},
        )
    return round_


def _applicants(round_):
    from connect_labs.marketplace import queries

    rows = queries.round_applicants(round_, {})
    followup.attach(round_, rows)
    return {a["name"]: a for a in rows}


@pytest.mark.django_db
class TestIngest:
    def test_each_row_goes_to_its_own_submission_whatever_the_sort(self, chp_round):
        stats = followup.ingest(chp_round, TRACKER)
        assert (stats["rows"], stats["linked"], stats["not_linked"], stats["problems"]) == (5, 4, 1, [])
        got = _applicants(chp_round)
        assert got["Org 0"]["followup"]["label"] == "Kangaroo Care"
        assert got["Org 0"]["followup"]["sent"] == [{"label": "Kangaroo Care", "date": dt.date(2026, 11, 23)}]
        assert got["Org 2"]["followup"]["label"] == "Mother Baby Wellness"

    def test_every_form_sent_is_listed_by_date(self, chp_round):
        followup.ingest(chp_round, TRACKER)
        got = _applicants(chp_round)["Org 1"]["followup"]
        assert got["label"] == "Child Health Campaigns"
        assert [(s["label"], s["date"].day) for s in got["sent"]] == [
            (followup.LOCATION_LABEL, 24),
            ("Child Health Campaigns", 11),
            ("Kangaroo Care", 15),
        ]
        assert got["others"] == []

    def test_a_later_read_replaces_the_earlier(self, chp_round):
        followup.ingest(chp_round, TRACKER)
        followup.ingest(chp_round, [HEADER, _line("11/9/2026 6:00:00", "o0@x.example", "Org 0", "Lead exposure")])
        got = _applicants(chp_round)
        assert got["Org 0"]["followup"]["label"] == "Lead exposure"
        assert got["Org 2"]["followup"] is None

    def test_a_timestamp_alone_is_not_enough(self, chp_round):
        followup.ingest(chp_round, [HEADER, _line("11/9/2026 6:00:00", "z@x.example", "Somebody", "Lead exposure")])
        assert _applicants(chp_round)["Org 0"]["followup"] is None
        assert [r["name"] for r in followup.not_linked(chp_round)] == ["Somebody"]

    def test_an_organisation_that_applied_twice_keeps_what_its_first_application_was_sent(self, chp_round):
        first = chp_round.responses.get(source_row=2)
        SolicitationResponse.objects.create(
            solicitation=chp_round,
            llo_entity=first.llo_entity,
            source_form="chp-rfi-2026-en",
            source_row=50,
            org_name=first.org_name,
            submitted_by_email="o0@x.example",
            submission_date=dt.datetime(2026, 12, 16, tzinfo=dt.UTC),
            match_state="email",
            responses={"timestamp": "12/16/2026 0:00:00"},
        )
        followup.ingest(chp_round, TRACKER)
        got = _applicants(chp_round)["Org 0"]
        assert got["response"].source_row == 50
        assert [s["label"] for s in got["followup"]["sent"]] == ["Kangaroo Care"]


@pytest.mark.django_db
class TestTheImport:
    def test_reads_the_tab_beside_the_english_forms_responses(self, chp_round, monkeypatch):
        asked = []
        monkeypatch.setattr(directory, "read_tab", lambda *a: asked.append(a) or TRACKER)
        out = importer._import_followups_sent(None, lambda *a: None, [])
        assert asked == [("sheet-1", followup.TRACKER_TAB)]
        assert out["linked"] == 4

    def test_an_unreadable_tab_leaves_what_was_read(self, chp_round, monkeypatch):
        followup.ingest(chp_round, TRACKER)
        monkeypatch.setattr(directory, "read_tab", lambda *a: [["Timestamp"]])
        problems = []
        assert importer._import_followups_sent(None, lambda *a: None, problems) is None
        assert problems == [{"slug": followup.ROUND_SLUG, "form": "followups-sent", "state": "unreadable"}]
        chp_round.refresh_from_db()
        assert len(chp_round.followup_sent["rows"]) == 4

    def test_an_import_of_other_rounds_leaves_it(self, chp_round, monkeypatch):
        monkeypatch.setattr(directory, "read_tab", lambda *a: pytest.fail("read"))
        assert importer._import_followups_sent({"another"}, lambda *a: None, []) is None


@pytest.mark.django_db
class TestFilter:
    @pytest.fixture
    def rows(self, chp_round):
        followup.ingest(chp_round, TRACKER[:3] + TRACKER[4:5])
        return list(_applicants(chp_round).values())

    def test_by_form_finds_one_sent_it_second(self, rows):
        assert [a["name"] for a in followup.filter_rows(rows, form="kc")] == ["Org 1"]
        assert [a["name"] for a in followup.filter_rows(rows, form="chc")] == ["Org 1"]

    def test_by_language_includes_those_not_on_the_tracker(self, rows):
        assert [a["name"] for a in followup.filter_rows(rows, french="yes")] == ["Org 1"]
        assert {a["name"] for a in followup.filter_rows(rows, french="no")} == {"Org 0", "Org 2"}

    def test_the_rows_with_no_form(self, rows):
        assert [a["name"] for a in followup.filter_rows(rows, form="none")] == ["Org 0"]

    def test_an_unrecognised_value_filters_nothing(self, rows):
        assert len(followup.filter_rows(rows, form="bogus", french="maybe")) == 3

    def test_counts_every_form_even_when_zero(self, rows):
        counts = {c["key"]: c["count"] for c in followup.form_counts(rows)}
        assert (counts["kc"], counts["chc"], counts["mbw"], counts["povgrad"]) == (1, 1, 1, 0)
        assert list(counts) == list(followup.FORMS)


@pytest.mark.django_db
class TestRoundPage:
    @pytest.fixture(autouse=True)
    def _read(self, chp_round):
        followup.ingest(chp_round, TRACKER)

    def _get(self, client, user, **params):
        client.force_login(user)
        return client.get(reverse("marketplace:round", args=[followup.ROUND_SLUG]), params)

    def test_shows_what_was_sent_and_when(self, client, user, chp_round):
        body = self._get(client, user).content.decode()
        assert "Follow-up form sent" in body and "Date sent" in body
        assert "23 Nov 2026" in body and "15 Dec 2026" in body
        assert 'data-testid="sent-not-linked"' in body and "Nobody We Know" in body

    def test_filters_by_form(self, client, user, chp_round):
        response = self._get(client, user, form="mbw")
        assert len(response.context["table_rows"]) == 1
        assert "1 of 3 shown" in response.content.decode()

    def test_filters_by_language(self, client, user, chp_round):
        assert len(self._get(client, user, french="yes").context["table_rows"]) == 1

    def test_a_filter_that_matches_nobody_says_so(self, client, user, chp_round):
        body = self._get(client, user, form="lead").content.decode()
        assert "No applicants match this filter" in body

    def test_the_header_counts_ignore_the_filter(self, client, user, chp_round):
        response = self._get(client, user, form="kc")
        assert len(response.context["applicants"]) == 3

    def test_another_round_has_none_of_it(self, client, user, chp_round):
        other = Solicitation.objects.create(
            owner_org=dimagi_org(), slug="other-2026", title="Other", status="closed", sa_access_state="ok"
        )
        org = make_partner("Elsewhere", "EW", countries=["Kenya"])
        SolicitationResponse.objects.create(
            solicitation=other, llo_entity=org, source_row=2, org_name=org.name, match_state="email"
        )
        client.force_login(user)
        body = client.get(reverse("marketplace:round", args=["other-2026"]), {"form": "kc"}).content.decode()
        assert "Follow-up form" not in body
        assert "followup-filters" not in body
