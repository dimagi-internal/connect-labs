"""A round's follow-up forms: answers that add to applicants and never count as them. All data invented."""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.exceptions import ValidationError
from django.urls import reverse

from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import area_choice, followup_responses, goals, queries
from connect_labs.marketplace.models import OrgContact, OrgProfile
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools import marketplace as tools
from connect_labs.solicitations.local_models import Solicitation, SolicitationFollowup, SolicitationResponse
from connect_labs.supply_chain.runner import dimagi_org

pytestmark = pytest.mark.django_db

QUESTIONS = [{"id": "areas", "text": "How did you choose the areas you work in?"}]

FORMS = [
    {"key": "prog-a", "label": "Program A", "spreadsheet_id": "sheet-1", "tab": "A english", "program": "A"},
    {
        "key": "where",
        "label": "Where",
        "spreadsheet_id": "sheet-1",
        "tab": "Locations",
        "program_question": "Which program did you fill out a follow-up form for?",
        "area_questions": ["where_would_you_start", "what_need_or_data_guided_that"],
    },
]

HEADER_A = ["Timestamp", "Organization name", "Primary contact email", "How many workers could you field?"]
HEADER_WHERE = [
    "Timestamp",
    "Organization name",
    "Primary contact email",
    "Which program did you fill out a follow-up form for?",
    "Where would you start?",
    "What need or data guided that?",
]


def _applicant(call, slug, row, email, country="Niger"):
    org = LabsOrg.objects.create(slug=slug, name=slug.title() + " Health")
    OrgProfile.objects.create(org=org, countries=[country])
    return SolicitationResponse.objects.create(
        solicitation=call,
        llo_entity=org,
        org_name=org.name,
        submitted_by_email=email,
        source_row=row,
        match_state=SolicitationResponse.MATCH_EMAIL,
        responses={"areas": f"{slug} areas"},
    )


@built_once
def call():
    call = Solicitation.objects.create(
        owner_org=dimagi_org(),
        slug="followups-2026",
        title="Follow-up round",
        solicitation_type="eoi",
        status="active",
        questions=QUESTIONS,
    )
    _applicant(call, "alder", 2, "lead@alder.example")
    _applicant(call, "birch", 3, "office@birch.example", country="Benin")
    call.followup_forms = followup_responses.normalise_forms(FORMS)
    call.goals = goals.normalise({"submissions": 4, "area_choice_questions": ["areas"]}, QUESTIONS)
    call.save()
    return call


def _rows():
    return {
        "prog-a": [
            HEADER_A,
            # By the email on the application, in another case.
            ["2026-11-02 10:00:00", "Alder", "LEAD@alder.example", "12"],
            # No email match: by organisation name.
            ["2026-11-03 10:00:00", "Birch Health", "someone@else.example", "30"],
            # Nobody: kept, not linked.
            ["2026-11-04 10:00:00", "Cypress Group", "info@cypress.example", "5"],
        ],
        "where": [
            HEADER_WHERE,
            [
                "2026-11-05 10:00:00",
                "Alder Health",
                "lead@alder.example",
                "Program A",
                "Two districts",
                "The DHS survey",
            ],
        ],
    }


@built_once
def imported(call):
    followup_responses.ingest(call, _rows())
    call.refresh_from_db()
    return call


class TestTheOtherEmailAnApplicationGives:
    """An application asks for the account's address and the contact person's; a follow-up may give either."""

    @pytest.fixture
    def two_of_one_name(self, call):
        call.questions = [*QUESTIONS, {"id": "contact", "text": "Primary contact email"}]
        call.save()
        for slug, row, contact in [("cedar-a", 4, "Desk@cedar-a.example"), ("cedar-b", 5, "desk@cedar-b.example")]:
            r = _applicant(call, slug, row, f"login@{slug}.example")
            r.org_name = "Cedar Trust"
            r.responses = {"contact": contact}
            r.save()
        return call

    def _linked(self, call, email):
        followup_responses.ingest(call, {"prog-a": [HEADER_A, ["2026-11-02 10:00:00", "Cedar Trust", email, "12"]]})
        followup = SolicitationFollowup.objects.get(solicitation=call)
        return followup.response and followup.response.llo_entity.slug

    def test_tells_apart_two_applicants_of_one_name(self, two_of_one_name):
        assert self._linked(two_of_one_name, "desk@cedar-a.example") == "cedar-a"

    def test_the_address_it_was_sent_from_comes_first(self, two_of_one_name):
        two_of_one_name.responses.filter(source_row=5).update(responses={"contact": "login@cedar-a.example"})
        assert self._linked(two_of_one_name, "login@cedar-a.example") == "cedar-a"

    def test_one_given_by_both_links_neither(self, two_of_one_name):
        two_of_one_name.responses.filter(source_row__in=[4, 5]).update(responses={"contact": "shared@cedar.example"})
        assert self._linked(two_of_one_name, "shared@cedar.example") is None


class TestNormaliseForms:
    def test_keeps_a_valid_list(self):
        forms = followup_responses.normalise_forms(FORMS)
        assert [f["key"] for f in forms] == ["prog-a", "where"]
        assert forms[1]["area_questions"] == ["where_would_you_start", "what_need_or_data_guided_that"]

    @pytest.mark.parametrize(
        "bad",
        [
            {"forms": "nope"},
            [{"key": "Bad Key", "spreadsheet_id": "s", "tab": "t"}],
            [{"key": "a", "tab": "t"}],
            [{"key": "a", "spreadsheet_id": "s", "tab": "t", "colour": "red"}],
            [{"key": "a", "spreadsheet_id": "s", "tab": "t"}, {"key": "a", "spreadsheet_id": "s", "tab": "u"}],
            [{"key": "a", "spreadsheet_id": "s", "tab": "t", "area_questions": "x"}],
            [{"key": "a", "spreadsheet_id": "s", "tab": "t", "links": ["x"]}],
            [{"key": "a", "spreadsheet_id": "s", "tab": "t", "links": {"Birch": "row 3"}}],
            [{"key": "a", "spreadsheet_id": "s", "tab": "t", "links": {"Birch": "f:3", "BIRCH": "f:4"}}],
        ],
    )
    def test_refuses_what_could_never_be_read(self, bad):
        with pytest.raises(ValidationError):
            followup_responses.normalise_forms(bad)

    def test_keeps_the_questions_an_import_read(self):
        before = [{**FORMS[0], "questions": [{"id": "q", "text": "Q"}]}]
        assert followup_responses.normalise_forms(FORMS, before)[0]["questions"] == [{"id": "q", "text": "Q"}]


class TestIngest:
    def test_links_by_email_then_organisation_and_keeps_the_rest(self, imported):
        rows = {(f.form_key, f.source_row): f for f in SolicitationFollowup.objects.all()}
        assert rows[("prog-a", 2)].response.llo_entity.slug == "alder"
        assert rows[("prog-a", 2)].match_state == SolicitationFollowup.MATCH_EMAIL
        assert rows[("prog-a", 3)].response.llo_entity.slug == "birch"
        assert rows[("prog-a", 3)].match_state == SolicitationFollowup.MATCH_ORG
        assert rows[("prog-a", 4)].response is None
        assert rows[("prog-a", 4)].match_state == SolicitationFollowup.MATCH_UNMATCHED
        # One form serving every program: the row says which.
        assert rows[("where", 2)].program == "Program A"
        assert rows[("prog-a", 2)].program == "A"

    def test_a_directory_contact_links_too(self, call):
        alder = LabsOrg.objects.get(slug="alder")
        OrgContact.objects.create(org=alder, email="director@alder.example")
        rows = {"prog-a": [HEADER_A, ["2026-11-02 10:00:00", "Unknown name", "director@alder.example", "1"]]}
        followup_responses.ingest(call, rows)
        assert SolicitationFollowup.objects.get().response.llo_entity == alder

    def test_a_persons_link_outranks_the_matching(self, call):
        call.responses.filter(source_row=3).update(source_form="form-en")
        # "Birch" misspelt, sent from Alder's inbox: only a person can say whose it is.
        rows = {"prog-a": [HEADER_A, ["2026-11-02 10:00:00", "Brich  health", "lead@alder.example", "1"]]}
        call.followup_forms = followup_responses.normalise_forms(
            [{**FORMS[0], "links": {"Brich Health": "form-en:3", "Nobody": "form-en:99"}}]
        )
        call.save()
        got = followup_responses.ingest(call, rows)
        f = SolicitationFollowup.objects.get()
        assert f.response.llo_entity.slug == "birch"
        assert f.match_basis.startswith("a person")
        assert got["problems"] == ["prog-a: 'Nobody' is linked to form-en:99, which is not an application"]

    def test_never_counts_as_a_submission_or_a_country(self, call):
        before = queries.round_applicants(call, {})
        followup_responses.ingest(call, _rows())
        after = queries.round_applicants(call, {})
        assert len(after) == len(before) == 2
        assert call.responses.count() == 2
        assert sorted(a["country"] for a in after) == ["Benin", "Niger"]

    def test_reimport_updates_and_removes_rows_gone_from_the_sheet(self, imported):
        rows = _rows()
        rows["prog-a"] = rows["prog-a"][:2]
        followup_responses.ingest(imported, rows)
        assert sorted(SolicitationFollowup.objects.values_list("form_key", "source_row")) == [
            ("prog-a", 2),
            ("where", 2),
        ]

    def test_a_form_not_read_is_left_alone_and_a_removed_form_is_cleared(self, imported):
        followup_responses.ingest(imported, {"where": _rows()["where"]})
        assert SolicitationFollowup.objects.filter(form_key="prog-a").count() == 3
        imported.followup_forms = [f for f in imported.followup_forms if f["key"] == "where"]
        imported.save()
        followup_responses.ingest(imported, {})
        assert not SolicitationFollowup.objects.filter(form_key="prog-a").exists()

    def test_a_form_changed_while_it_was_read_keeps_the_owners_change(self, imported):
        stale = Solicitation.objects.get(pk=imported.pk)
        # The owner moves "where" to another tab and drops "prog-a" while the sheets are read.
        imported.followup_forms = [{**f, "tab": "Moved"} for f in imported.followup_forms if f["key"] == "where"]
        imported.save()
        got = followup_responses.ingest(stale, _rows())
        assert any("changed during the import" in p for p in got["problems"])
        imported.refresh_from_db()
        assert [(f["key"], f["tab"]) for f in imported.followup_forms] == [("where", "Moved")]
        assert not SolicitationFollowup.objects.filter(form_key="prog-a").exists()

    def test_records_the_questions_it_read(self, imported):
        where = next(f for f in imported.followup_forms if f["key"] == "where")
        assert "where_would_you_start" in [q["id"] for q in where["questions"]]

    def test_reports_a_missing_column(self, call):
        call.followup_forms = followup_responses.normalise_forms(
            [{**FORMS[1], "program_question": "No such column", "area_questions": ["nope"]}]
        )
        call.save()
        problems = followup_responses.ingest(call, {"where": _rows()["where"]})["problems"]
        assert len(problems) == 2


class TestAreaChoice:
    def test_follow_up_answers_join_the_applicants_own(self, imported):
        texts = {r.llo_entity.slug: t for r, t in area_choice.answers(imported)}
        assert texts["alder"] == "alder areas\n\n[Follow-up, Program A]\nTwo districts\nThe DHS survey"
        assert texts["birch"] == "birch areas"

    def test_the_goal_reads_the_same_text(self, imported):
        applicants = queries.round_applicants(imported, {})
        queries.review_status(imported, applicants)
        row = next(r for r in goals.progress(imported, applicants)["rows"] if r["key"] == "area_choice")
        assert "[Follow-up, Program A]" in next(i["text"] for i in row["answers"] if "alder" in i["text"])

    def test_a_follow_up_makes_a_label_stale(self, call, monkeypatch):
        monkeypatch.setattr(
            area_choice, "classify_text", lambda text: area_choice.AreaChoice(label="other", reason="r")
        )
        area_choice.classify_round(call)
        assert area_choice.stale(call) == []
        followup_responses.ingest(call, _rows())
        assert [r.llo_entity.slug for r, _ in area_choice.stale(call)] == ["alder"]


class TestReviewsReadThem:
    def test_the_export_carries_each_applicants_follow_ups(self, imported, ace):
        out = tools.marketplace_round_responses(ace, "followups-2026")["responses"]
        by_slug = {r["org_slug"]: r for r in out}
        alder = by_slug["alder"]["followups"]
        assert sorted(f["program"] for f in alder) == ["A", "Program A"]
        assert {"question": "Where would you start?", "answer": "Two districts"} in [
            a for f in alder for a in f["answers"]
        ]
        assert "lead@alder.example" not in str(alder).lower()
        assert len(out) == 2

    def test_contacts_only_when_asked_for(self, imported, ace):
        out = tools.marketplace_round_responses(ace, "followups-2026", include_contacts=True)["responses"]
        assert "lead@alder.example" in str([r.get("followups") for r in out]).lower()

    def test_the_ai_review_reads_them(self, imported):
        from connect_labs.solicitations.ai_review import build_prompt

        prompt = build_prompt(imported, imported.responses.get(llo_entity__slug="alder"))
        assert "Follow-up form the applicant answered after applying: A" in prompt
        assert "Two districts" in prompt
        assert "lead@alder.example" not in prompt.lower()


class TestThePages:
    def test_the_round_table_and_the_unlinked_list(self, client, imported, member):
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["followups-2026"])).content.decode()
        assert "Follow-up received" in html
        assert 'data-testid="followup-received"' in html
        assert 'data-testid="followups-not-linked"' in html
        assert "Cypress Group" in html

    def test_full_applications_counts_each_organisation_once(self, client, imported, member):
        # Applied, no follow-up: not a full application.
        _applicant(imported, "dogwood", 4, "hello@dogwood.example")
        client.force_login(member)
        response = client.get(reverse("marketplace:round", args=["followups-2026"]))
        # Alder answered two forms and Birch one; Cypress's follow-up is linked to nobody.
        assert response.context["full_applications"] == 2
        card = response.content.decode().split('data-testid="full-applications"', 1)[1].split("New to the network")[0]
        assert "Full applications" in card
        assert "1 follow-up not linked" in card

    def test_the_submission_page_shows_its_follow_ups_without_contact_details(self, client, imported, member):
        alder = imported.responses.get(llo_entity__slug="alder")
        client.force_login(member)
        html = client.get(reverse("solicitations:response_detail", args=[alder.pk])).content.decode()
        assert 'data-testid="round-response-followup"' in html
        assert "How many workers could you field?" in html
        assert "Where would you start?" in html
        assert "lead@alder.example" not in html.split('data-testid="round-response-followup"', 1)[1]

    def test_a_round_without_follow_ups_draws_no_column(self, client, call, member):
        call.followup_forms = []
        call.save()
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["followups-2026"])).content.decode()
        assert "Follow-up received" not in html
        assert 'data-testid="full-applications"' not in html


class TestTheTool:
    def test_the_owner_sets_and_clears_them(self, call, ace):
        out = tools.marketplace_round_followups_set(ace, "followups-2026", FORMS[:1])
        assert [f["key"] for f in out["followup_forms"]] == ["prog-a"]
        assert tools.marketplace_round_followups_set(ace, "followups-2026", [])["followup_forms"] == []

    def test_a_bad_form_is_refused(self, call, ace):
        with pytest.raises(MCPToolError):
            tools.marketplace_round_followups_set(ace, "followups-2026", [{"key": "a"}])

    def test_nobody_else_sets_them(self, call, outsider):
        with pytest.raises(MCPToolError):
            tools.marketplace_round_followups_set(outsider, "followups-2026", FORMS)

    def test_forms_that_leave_links_out_keep_them(self, call, ace):
        linked = [{**FORMS[0], "links": {"Cypress Group": ":3"}}]
        tools.marketplace_round_followups_set(ace, "followups-2026", linked)
        kept = tools.marketplace_round_followups_set(ace, "followups-2026", FORMS)["followup_forms"][0]
        assert kept["links"] == {"Cypress Group": ":3"}
        cleared = tools.marketplace_round_followups_set(ace, "followups-2026", [{**FORMS[0], "links": {}}])
        assert "links" not in cleared["followup_forms"][0]

    def test_the_rounds_list_never_gives_the_sheet_address(self, imported, ace):
        forms = tools.marketplace_rounds_list(ace, slug="followups-2026")["rounds"][0]["followup_forms"]
        assert forms and all("spreadsheet_id" not in f and "tab" not in f for f in forms)


class TestLinkingOne:
    def _link(self, user, name, response, form="prog-a"):
        return tools.marketplace_round_followup_link(
            user, "followups-2026", form, name, response.pk if response else None
        )

    @pytest.fixture
    def birch(self, imported):
        return imported.responses.get(llo_entity__slug="birch")

    def test_links_now_leaves_the_others_and_survives_an_import(self, imported, ace, birch):
        alder = imported.responses.get(llo_entity__slug="alder")
        self._link(ace, "Birch Health", alder)
        out = self._link(ace, "cypress group", birch)
        assert [f["response_id"] for f in out["followups"]] == [birch.pk]
        assert out["links_on_form"] == 2
        imported.refresh_from_db()
        followup_responses.ingest(imported, _rows())
        linked = {f.org_name: f.response_id for f in imported.followups.filter(form_key="prog-a")}
        assert linked["Cypress Group"] == birch.pk and linked["Birch Health"] == alder.pk

    def test_taking_it_back_matches_again(self, imported, ace, birch):
        self._link(ace, "Cypress Group", birch)
        out = self._link(ace, "Cypress Group", None)
        assert out["followups"][0]["response_id"] is None and out["links_on_form"] == 0

    @pytest.mark.parametrize("name, form", [("Nobody", "prog-a"), ("", "prog-a"), ("Cypress Group", "nope")])
    def test_refuses_what_it_cannot_find(self, imported, ace, birch, name, form):
        with pytest.raises(MCPToolError):
            self._link(ace, name, birch, form)

    def test_refuses_another_rounds_application_and_other_people(self, imported, ace, outsider, birch):
        with pytest.raises(MCPToolError):
            tools.marketplace_round_followup_link(ace, "followups-2026", "prog-a", "Cypress Group", 999999)
        with pytest.raises(MCPToolError):
            self._link(outsider, "Cypress Group", birch)


class TestTheImport:
    def test_reads_each_form_and_records_one_it_could_not(self, call, monkeypatch, django_capture_on_commit_callbacks):
        from connect_labs.marketplace import directory, importer

        def read_tab(spreadsheet_id, tab):
            if tab == "Locations":
                raise RuntimeError("no access")
            return _rows()["prog-a"]

        monkeypatch.setattr(directory, "read_tab", read_tab)
        queued = []
        monkeypatch.setattr(area_choice, "queue", lambda round_: queued.append(round_.slug))
        problems, messages = [], []
        with django_capture_on_commit_callbacks(execute=True):
            out = importer._import_followups(None, lambda level, text: messages.append(text), problems)
        assert out[0]["followups"] == 3 and out[0]["linked"] == 2
        assert problems == [{"slug": "followups-2026", "form": "followup:where", "state": "unreadable"}]
        assert queued == ["followups-2026"]

    def test_a_round_with_its_forms_taken_away_is_cleared(self, imported, monkeypatch):
        from connect_labs.marketplace import directory, importer

        imported.followup_forms = []
        imported.save()
        monkeypatch.setattr(directory, "read_tab", lambda *a: pytest.fail("no form to read"))
        monkeypatch.setattr(area_choice, "queue", lambda round_: None)
        out = importer._import_followups(None, lambda level, text: None, [])
        assert out[0]["followups"] == 0
        assert not SolicitationFollowup.objects.filter(solicitation=imported).exists()


def test_the_round_page_reads_followups_without_every_applicants_answers(imported, django_assert_num_queries):
    """One query for the round's follow-ups, and none of the answer columns it does not show."""
    applicants = queries.round_applicants(imported, {})
    with django_assert_num_queries(1) as captured:
        followup_responses.attach(imported, applicants)
    sql = captured.captured_queries[0]["sql"]
    assert '"solicitations_solicitationresponse"."responses"' not in sql
    assert '"solicitations_solicitationfollowup"."answers"' not in sql
    assert any(a["followups"] for a in applicants)
