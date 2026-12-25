"""How applicants choose their digital tools, read from the follow-up forms. All data invented."""

import copy

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.exceptions import ValidationError
from django.urls import reverse

from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import followup_responses, goals, queries, tool_choice
from connect_labs.marketplace.models import OrgProfile
from connect_labs.solicitations.local_models import Solicitation, SolicitationResponse
from connect_labs.supply_chain.runner import dimagi_org

pytestmark = pytest.mark.django_db

FORMS = [
    {"key": "a", "label": "A", "spreadsheet_id": "s1", "tab": "t", "program": "A"},
    {"key": "a-fr", "label": "A (French)", "spreadsheet_id": "s2", "tab": "t", "program": "A"},
    {"key": "b", "label": "B", "spreadsheet_id": "s3", "tab": "t", "program": "B"},
]
EN = ["Timestamp", "Organization name", "Primary contact email", "How do you use tools?", "Tools used?", "Why?"]
FR = ["Horodateur", "Nom de l'organisation", "Courriel du contact", "Comment ?", "Quels outils ?", "Pourquoi ?"]

SETTINGS = {
    "question": "Would they want it without the funding?",
    "reasons": {
        "questions": ["why", "pourquoi"],
        "options": [
            {"label": "Donor required it", "kind": "outside", "answers": ["A donor", "Un bailleur de fonds l'a"]},
            {"label": "Works offline", "kind": "own", "answers": ["It works offline", "Il fonctionne hors"]},
            {"label": "Compared options", "kind": "own", "answers": ["We chose it", "Nous l'avons choisi"]},
        ],
    },
    "tools": {
        "questions": ["tools_used", "quels_outils"],
        "options": [{"label": "Kobo", "answers": ["Kobo"]}, {"label": "CommCare", "answers": ["CommCare"]}],
    },
    "figures": [
        {
            "label": "Have a preferred system",
            "questions": ["how_do_you_use_tools", "comment"],
            "answers": ["We have one preferred system, but", "Nous avons un système préféré"],
        },
        {"label": "Used CommCare", "questions": ["tools_used", "quels_outils"], "answers": ["CommCare"]},
    ],
    "compare": {"tool": "CommCare", "from": 30},
}


def _applicant(call, slug, row):
    org = LabsOrg.objects.create(slug=slug, name=slug.title())
    OrgProfile.objects.create(org=org, countries=["Niger"])
    return SolicitationResponse.objects.create(
        solicitation=call,
        llo_entity=org,
        org_name=org.name,
        submitted_by_email=f"lead@{slug}.example",
        source_row=row,
        match_state=SolicitationResponse.MATCH_EMAIL,
        responses={},
    )


def _line(day, slug, how, tools, why):
    return [f"2026-12-{day:02d} 10:00:00", slug.title(), f"lead@{slug}.example", how, tools, why]


PREFERRED = "We have one preferred system, but use others when a donor requires it"


@built_once
def call():
    call = Solicitation.objects.create(
        owner_org=dimagi_org(),
        slug="tools-2026",
        title="Tools round",
        solicitation_type="eoi",
        status="active",
        questions=[{"id": "q", "text": "Q"}],
    )
    for i, slug in enumerate(["alder", "birch", "cedar", "damson", "elder", "fir"]):
        _applicant(call, slug, i + 2)
    call.followup_forms = followup_responses.normalise_forms(FORMS)
    call.save()
    followup_responses.ingest(
        call,
        {
            "a": [
                EN,
                # Answered again on form b, later: that answer counts, this one does not.
                _line(1, "alder", PREFERRED, "Kobo", "A donor or funder required it"),
                _line(2, "birch", PREFERRED, "Kobo, CommCare", "A donor or funder required it, It works offline"),
                # Sent before the questions were asked.
                _line(3, "cedar", "", "", ""),
                _line(4, "elder", "Other ways", "Paper", "Our board decided"),
                # Matches no applicant.
                _line(5, "nobody", PREFERRED, "Kobo", "It works offline"),
            ],
            "a-fr": [
                FR,
                # Google's own curly apostrophe; the settings were typed with a straight one.
                _line(4, "damson", "Nous avons un système préféré", "CommCare", "Un bailleur de fonds l’a exigé"),
            ],
            "b": [EN, _line(6, "alder", "One tool each", "Kobo", "It works offline, We chose it ourselves")],
        },
    )
    call.refresh_from_db()
    call.goals = goals.normalise({"tool_choice": SETTINGS}, call.questions, None, call.followup_forms)
    call.save()
    return call


def _row(call):
    applicants = queries.round_applicants(call, {})
    queries.review_status(call, applicants)
    (row,) = goals.progress(call, applicants)["rows"]
    return row


class TestRow:
    def test_one_per_organisation_its_latest_answer_in_either_language(self, call):
        row = _row(call)
        kinds = {o["applicant"]["org"].slug: o["kind"] for o in row["organisations"]}
        assert kinds == {"alder": "own", "birch": "both", "damson": "outside", "elder": "other"}
        assert row["answered"] == 4
        assert {k["key"]: k["count"] for k in row["kinds"]} == {"own": 1, "both": 1, "outside": 1, "other": 1}

    def test_counts_who_sent_a_follow_up_without_answering(self, call):
        # Cedar's was blank; Fir sent nothing, and is not asked after.
        assert _row(call)["not_answered"] == 1

    def test_bars_put_outside_requirements_first(self, call):
        row = _row(call)
        assert [(b["label"], b["count"]) for b in row["reasons"]] == [
            ("Donor required it", 2),
            ("Works offline", 2),
            ("Compared options", 1),
        ]
        assert {b["label"]: b["count"] for b in row["tools"]} == {"Kobo": 2, "CommCare": 2}

    def test_figures_are_shares_of_those_who_answered_them(self, call):
        figures = {f["label"]: (f["value"], f["answered"]) for f in _row(call)["figures"]}
        assert figures == {"Have a preferred system": (2, 4), "Used CommCare": (2, 4)}

    def test_is_never_graded_and_an_unlisted_reason_keeps_its_words(self, call):
        row = _row(call)
        assert row["status"] == "partial"
        assert [o["text"] for o in row["organisations"] if o["kind"] == "other"] == ["Our board decided"]

    def test_a_small_comparison_is_withheld(self, call):
        assert _row(call)["compare"] == {"tool": "CommCare", "ready": False, "from": 30, "users": 2, "others": 2}

    def test_a_large_enough_comparison_is_drawn_without_the_tools_own_figure(self, call):
        settings = {**SETTINGS, "compare": {"tool": "CommCare", "from": 2}}
        call.goals = goals.normalise({"tool_choice": settings}, call.questions, None, call.followup_forms)
        compare = _row(call)["compare"]
        assert [r["label"] for r in compare["rows"]] == ["Named an outside requirement", "Have a preferred system"]
        # All of one group and none of the other is a difference, so it stays.
        assert [(r["users"]["pct"], r["others"]["pct"]) for r in compare["rows"]] == [(100, 0), (100, 0)]

    def test_an_answer_counts_when_the_reason_is_blank(self, call):
        call.followups.filter(org_name="Cedar").update(answers={"tools_used": "Kobo"})
        row = _row(call)
        assert (row["answered"], row["not_answered"], row["tools_answered"]) == (4, 1, 5)
        assert {b["label"]: b["count"] for b in row["tools"]} == {"Kobo": 3, "CommCare": 2}
        assert {f["label"]: (f["value"], f["answered"]) for f in row["figures"]} == {
            "Have a preferred system": (2, 4),
            "Used CommCare": (2, 5),
        }

    def test_the_comparison_leaves_out_who_did_not_say_what_they_use(self, call):
        call.followups.filter(org_name="Elder").update(answers={"why": "It works offline"})
        row = _row(call)
        assert row["answered"] == 4
        assert (row["compare"]["users"], row["compare"]["others"]) == (2, 1)

    def test_a_group_with_no_answers_has_no_percentage(self, call):
        call.followups.filter(org_name="Elder").update(answers={"tools_used": "Paper"})
        call.followups.filter(org_name="Alder").update(answers={"tools_used": "Kobo"})
        settings = {**SETTINGS, "compare": {"tool": "CommCare", "from": 2}}
        call.goals = goals.normalise({"tool_choice": settings}, call.questions, None, call.followup_forms)
        assert [(r["users"]["pct"], r["others"]["pct"]) for r in _row(call)["compare"]["rows"]] == [
            (100, None),
            (100, None),
        ]

    def test_a_form_the_round_no_longer_names_is_not_read(self, call):
        call.followup_forms = [f for f in call.followup_forms if f["key"] != "b"]
        kinds = {o["applicant"]["org"].slug: o["kind"] for o in _row(call)["organisations"]}
        # Alder's later answer was on form b; its earlier one stands.
        assert kinds["alder"] == "outside"

    def test_no_answers_yet(self, call):
        call.followups.all().delete()
        row = _row(call)
        assert (row["answered"], row["summary"]) == (0, "No answers yet on what decided their tools")


class TestTicked:
    def test_reads_an_option_holding_a_comma_and_only_where_an_option_starts(self):
        assert tool_choice.ticked("Kobo, None, we do not use tools", ["None, we do not"])
        assert not tool_choice.ticked("We were told a donor wanted it", ["A donor"])


class TestNormalise:
    @pytest.mark.parametrize(
        "path, value",
        [
            (("question",), " "),
            (("colour",), "red"),
            (("reasons",), None),
            (("reasons", "questions"), ["not_asked"]),
            (("reasons", "questions"), "why"),
            (("reasons", "options"), []),
            (("reasons", "options", 0, "kind"), "donor"),
            (("reasons", "options", 1, "label"), "Donor required it"),
            (("tools", "options", 0, "answers"), []),
            (("figures", 0, "questions"), []),
            (("figures", 1, "label"), "Have a preferred system"),
            # An answer is printed beside the organisation, so never a contact's details.
            (("reasons", "questions"), ["primary_contact_email"]),
            (("compare", "tool"), "ODK"),
            (("compare", "from"), 0),
        ],
    )
    def test_refuses_what_would_mislead(self, call, path, value):
        settings = copy.deepcopy(SETTINGS)
        target = settings
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value
        with pytest.raises(ValidationError):
            goals.normalise({"tool_choice": settings}, call.questions, None, call.followup_forms)

    def test_needs_the_follow_up_forms(self, call):
        with pytest.raises(ValidationError, match="not on the follow-up forms"):
            goals.normalise({"tool_choice": SETTINGS}, call.questions)


class TestThePage:
    def test_the_owner_sees_the_row_and_each_organisation(self, client, call, member):
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["tools-2026"])).content.decode()
        assert 'data-goal="tool_choice" data-status="partial"' in html
        assert html.count('data-testid="tool-choice-organisation"') == 4
        assert 'data-testid="tool-choice-compare-waiting"' in html
        assert 'data-testid="tool-choice-compare"' not in html

    def test_a_figure_shows_when_only_its_question_has_answers(self, client, call, member):
        call.followups.all().update(answers={"how_do_you_use_tools": PREFERRED})
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["tools-2026"])).content.decode()
        assert html.count('data-testid="tool-choice-figure"') == 2
        assert 'data-testid="tool-choice-organisation"' not in html

    def test_it_is_drawn_before_any_answer(self, client, call, member):
        call.followups.all().delete()
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["tools-2026"])).content.decode()
        assert "No answers yet" in html
        assert 'data-testid="tool-choice-organisation"' not in html
