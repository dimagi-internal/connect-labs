"""Exporting "Who applied": the filters on screen, the whole application, duplicates included. All data invented."""

import datetime as dt
import io

import openpyxl
import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse
from django.utils import timezone

from connect_labs.audit_trail.models import AuditEvent
from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import applications_export, followup, screen
from connect_labs.solicitations.local_models import Solicitation, SolicitationFollowup, SolicitationResponse
from connect_labs.supply_chain.runner import dimagi_org

pytestmark = pytest.mark.django_db

SLUG = followup.ROUND_SLUG
QUESTIONS = [
    {"id": "timestamp", "text": "Timestamp", "forms": ["en", "fr"]},
    {"id": "email", "text": "Email address", "forms": ["en"]},
    {"id": "how", "text": "How would you start?", "forms": ["en"]},
    {"id": "comment", "text": "Comment commencer ?", "forms": ["fr"]},
]


def _day(n):
    return timezone.make_aware(dt.datetime(2026, 11, n, 9, 30))


@built_once
def call():
    call = Solicitation.objects.create(
        owner_org=dimagi_org(),
        slug=SLUG,
        title="Invented round",
        solicitation_type="eoi",
        status="active",
        questions=QUESTIONS,
        forms=[{"key": "en", "label": "English"}, {"key": "fr", "label": "French"}],
        followup_forms=[
            {
                "key": "kc",
                "label": "Kangaroo/Care",
                "questions": [{"id": "timestamp", "text": "Timestamp"}, {"id": "beds", "text": "How many beds?"}],
            }
        ],
    )
    alder = LabsOrg.objects.create(slug="alder", name="Alder Health")
    birch = LabsOrg.objects.create(slug="birch", name="Birch Health")

    def submit(row, name, org=None, form="en", day=1, **answers):
        return SolicitationResponse.objects.create(
            solicitation=call,
            llo_entity=org,
            org_name=name,
            source_form=form,
            source_row=row,
            submission_date=_day(day),
            match_state="email" if org else "unmatched",
            responses={"timestamp": "x", **answers},
        )

    # Alder applied twice: labs lists the later one and folds the first away.
    submit(2, "Alder Hlth", alder, day=1, how="The first answer", email="first@alder.example")
    latest = submit(3, "Alder Health", alder, day=5, how='=HYPERLINK("http://x.invalid")', email="lead@alder.example")
    submit(2, "Birch Health", birch, form="fr", day=3, comment=["Un", "Deux"])
    submit(4, "Cypress Group", day=2, how="b\x0bad", dropped_question="Still here")
    SolicitationFollowup.objects.create(
        solicitation=call, response=latest, form_key="kc", source_row=2, org_name="Alder", answers={"beds": "12"}
    )
    SolicitationFollowup.objects.create(
        solicitation=call, form_key="kc", source_row=3, org_name="Nobody", answers={"beds": "5"}
    )
    call.followup_sent = {
        "rows": [
            {
                "source_form": form,
                "source_row": row,
                "form": key,
                "why": "r",
                "sent": followup.FORMS[key],
                "sent_on": "2026-12-11",
                "also_sent": [],
            }
            for form, row, key in (("en", 3, "kc"), ("fr", 2, "chc"))
        ]
    }
    call.save()
    return call


def _export(client, user, **params):
    client.force_login(user)
    response = client.post(reverse("marketplace:round_applications_export", args=[SLUG]), params)
    assert response.status_code == 200
    return openpyxl.load_workbook(io.BytesIO(response.content))


def _rows(sheet):
    head, *rows = sheet.iter_rows(values_only=True)
    return [dict(zip(head, row)) for row in rows]


class TestWhatIsInIt:
    def test_every_submission_with_the_folded_one_marked(self, client, member, call):
        rows = _rows(_export(client, member)["Applications"])
        assert len(rows) == 4
        alder = [r for r in rows if r["Organization"] == "Alder Health"]
        assert [(r["Name on the application"], r["Duplicate"]) for r in alder] == [
            ("Alder Health", "No"),
            ("Alder Hlth", "Yes"),
        ]
        assert alder[1]["How would you start?"] == "The first answer"
        assert {r["Times this organization applied"] for r in alder} == {2}

    def test_the_whole_application_whichever_form_it_was_on(self, client, member, call):
        rows = {r["Name on the application"]: r for r in _rows(_export(client, member)["Applications"])}
        assert rows["Alder Health"]["Email address"] == "lead@alder.example"
        assert rows["Alder Health"]["Application form"] == "English"
        assert rows["Birch Health"]["Comment commencer ?"] == "Un; Deux"
        assert rows["Birch Health"]["How would you start?"] is None
        assert rows["Alder Health"]["Submitted"] == dt.datetime(2026, 11, 5, 9, 30)
        assert "Timestamp" not in rows["Alder Health"]
        # An answer to a question the form has since dropped, and a character Excel refuses.
        assert rows["Cypress Group"]["dropped_question"] == "Still here"
        assert rows["Cypress Group"]["How would you start?"] == "bad"

    def test_an_answer_is_never_a_formula(self, client, member, call):
        sheet = _export(client, member)["Applications"]
        cells = [c for row in sheet.iter_rows() for c in row if str(c.value).startswith("=")]
        assert [c.data_type for c in cells] == ["s"]

    def test_follow_up_answers_have_a_sheet_of_their_own(self, client, member, call):
        rows = _rows(_export(client, member)["Follow-up Kangaroo Care"])
        assert [(r["Organization"], r["How many beds?"]) for r in rows] == [("Alder Health", "12"), (None, "5")]

    def test_a_follow_up_sheet_need_not_start_with_its_timestamp(self, client, member, call):
        call.followup_forms[0]["questions"].reverse()
        call.save()
        rows = _rows(_export(client, member)["Follow-up Kangaroo Care"])
        assert [r["How many beds?"] for r in rows] == ["12", "5"]
        assert "Timestamp" not in rows[0]

    def test_a_very_long_answer_says_it_was_cut(self, client, member, call):
        call.responses.filter(source_row=4).update(responses={"how": "a" * 40_000})
        rows = {r["Name on the application"]: r for r in _rows(_export(client, member)["Applications"])}
        assert rows["Cypress Group"]["How would you start?"].endswith(applications_export._CUT)


class TestFilters:
    def test_a_filter_keeps_its_organizations_duplicates(self, client, member, call):
        book = _export(client, member, form="kangaroocare")
        names = [r["Name on the application"] for r in _rows(book["Applications"])]
        assert names == ["Alder Health", "Alder Hlth"]
        # A follow-up linked to nobody is under no filter.
        assert len(_rows(book["Follow-up Kangaroo Care"])) == 1
        about = {row[0]: row[1] for row in book["About this export"].iter_rows(values_only=True)}
        assert about["Filters"] == "Follow-up received: Kangaroo/Care"
        assert about["Of those, duplicates"] == 1

    def test_the_language_filter(self, client, member, call):
        rows = _rows(_export(client, member, french="yes")["Applications"])
        assert [r["Organization"] for r in rows] == ["Birch Health"]

    def test_the_screen_filter_and_its_columns(self, client, member, call):
        call.goals = {"screen": {"answers": [["how"], ["comment"]], "min_words": 2, "min_answers": 1}}
        call.save()
        everyone = _rows(_export(client, member)["Applications"])
        assert all(r["Screen"] and r["Why (screen)"] for r in everyone)
        result = everyone[0]["Screen"]
        key = next(k for k, label in screen.LABELS.items() if label == result)
        shown = _rows(_export(client, member, screen=key)["Applications"])
        assert shown == [r for r in everyone if r["Screen"] == result]

    def test_the_search_boxs_rows_narrow_it_further(self, client, member, call):
        shown = call.responses.get(source_row=4)
        rows = _rows(_export(client, member, rows=str(shown.pk), search="cyp")["Applications"])
        assert [r["Organization"] for r in rows] == ["Cypress Group"]
        assert _rows(_export(client, member, rows="", search="zzz")["Applications"]) == []

    def test_a_newer_submission_since_the_page_was_drawn_does_not_lose_the_organization(self, client, member, call):
        listed = call.responses.get(source_form="en", source_row=3)
        SolicitationResponse.objects.create(
            solicitation=call,
            llo_entity=listed.llo_entity,
            org_name="Alder Again",
            source_form="en",
            source_row=9,
            submission_date=_day(9),
            match_state="email",
        )
        rows = _rows(_export(client, member, rows=str(listed.pk), search="alder")["Applications"])
        assert [r["Name on the application"] for r in rows] == ["Alder Again", "Alder Health", "Alder Hlth"]

    def test_the_page_sends_its_filters(self, client, member, call):
        client.force_login(member)
        body = client.get(reverse("marketplace:round", args=[SLUG]), {"form": "kangaroocare"}).content.decode()
        assert reverse("marketplace:round_applications_export", args=[SLUG]) in body
        assert '<input type="hidden" name="form" value="kangaroocare">' in body


class TestWhoMay:
    def test_nobody_who_cannot_read_the_responses(self, client, outsider, call):
        client.force_login(outsider)
        assert client.post(reverse("marketplace:round_applications_export", args=[SLUG])).status_code == 404
        assert "Export to Excel" not in client.get(reverse("marketplace:round", args=[SLUG])).content.decode()

    def test_it_is_audited(self, client, member, call):
        _export(client, member, form="kangaroocare")
        event = AuditEvent.objects.get(resource_type="marketplace_round_applications")
        assert (event.action, event.resource_id, event.record_count) == ("export", SLUG, 2)
