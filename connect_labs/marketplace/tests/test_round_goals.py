"""A round's goals: set on the round, graded red/amber/green on its page. All data invented."""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.exceptions import ValidationError
from django.urls import reverse

from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import area_choice, goals, queries
from connect_labs.marketplace.models import OrgProfile
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools import marketplace as tools
from connect_labs.solicitations.local_models import (
    REVIEW_AI,
    REVIEW_HUMAN,
    AreaChoiceLabel,
    Solicitation,
    SolicitationResponse,
    SolicitationReview,
)
from connect_labs.supply_chain.runner import dimagi_org

pytestmark = pytest.mark.django_db

QUESTIONS = [
    {"id": "rank_a", "text": "Which programs? [Program A]"},
    {"id": "rank_b", "text": "Which programs? [Program B]"},
    {"id": "rank_c", "text": "Which programs? [Program C]"},
    {"id": "rang_a", "text": "Quels programmes ? [Programme A]"},
    {"id": "areas", "text": "How did you choose the areas you work in?"},
    {"id": "registered", "text": "Is your organization legally registered?"},
    {"id": "enregistree", "text": "Votre organisation est-elle enregistrée ?"},
]

PROFILE = [{"label": "legally registered", "questions": ["registered", "enregistree"], "answers": ["Yes", "Oui"]}]

GOALS = {
    "submissions": 4,
    "credible": 4,
    "credible_score": 50,
    "programs": [
        {"key": "a", "label": "A", "questions": ["rank_a", "rang_a"]},
        {"key": "b", "label": "B", "questions": ["rank_b"]},
        {"key": "c", "label": "C", "questions": ["rank_c"]},
    ],
    "focus": ["a", "b"],
    "per_program": 2,
    "country_cap": 1,
    "area_choice_questions": ["areas"],
    "open_questions": [{"question": "Is it a real problem for them?", "inputs": ["Interviews"]}],
}


def _applicant(call, slug, country, row, answers, score=None, kind=REVIEW_AI):
    org = LabsOrg.objects.create(slug=slug, name=slug.title())
    OrgProfile.objects.create(org=org, countries=[country])
    response = SolicitationResponse.objects.create(
        solicitation=call,
        llo_entity=org,
        org_name=org.name,
        source_row=row,
        match_state=SolicitationResponse.MATCH_EMAIL,
        responses=answers,
    )
    if score is not None:
        SolicitationReview.objects.create(response=response, kind=kind, score=score)
    return response


@built_once
def call():
    call = Solicitation.objects.create(
        owner_org=dimagi_org(),
        slug="goals-2026",
        title="Goals round",
        solicitation_type="eoi",
        status="active",
        questions=QUESTIONS,
        priority_countries=["Niger", "Benin"],
    )
    # Two credible Niger applicants choosing A first (the cap counts one), one by a person.
    _applicant(call, "alder", "Niger", 2, {"rank_a": "1st choice", "areas": "Health survey data"}, 80, REVIEW_HUMAN)
    _applicant(call, "birch", "Niger", 3, {"rank_a": "1st choice", "rank_b": "2nd choice"}, 60)
    # French form, A first, credible, from Ghana; ranks everything first.
    _applicant(call, "cedar", "Ghana", 4, {"rang_a": "1er choix", "rank_b": "1er choix", "rank_c": "1er choix"}, 55)
    # Below the cut-off: never credible, still counted in what applicants want.
    _applicant(call, "damson", "Benin", 5, {"rank_b": "1st choice"}, 30)
    call.goals = goals.normalise(GOALS, QUESTIONS)
    call.save()
    return call


def _progress(call):
    applicants = queries.round_applicants(call, {})
    queries.review_status(call, applicants)
    return {row["key"]: row for row in goals.progress(call, applicants)["rows"]}


class TestNormalise:
    def test_keeps_a_valid_set(self):
        assert goals.normalise(GOALS, QUESTIONS)["focus"] == ["a", "b"]

    @pytest.mark.parametrize(
        "change",
        [
            {"submisions": 250},
            {"submissions": 0},
            {"submissions": 2.5},
            {"credible_score": 101},
            {"programs": [{"key": "a", "questions": ["not_asked"]}]},
            {"focus": ["z"]},
            {"area_choice_questions": ["not_asked"]},
            {"open_questions": [{"inputs": ["x"]}]},
            # Not lists: a number would crash, a string would be read letter by letter.
            {"programs": 5},
            {"focus": "a"},
            {"area_choice_questions": "areas"},
            {"programs": [{"key": "a", "questions": "rank_a"}]},
            {"programs": [{"key": "a", "questions": ["rank_a"], "top_choices": 0}], "focus": ["a"]},
            {"open_questions": [{"question": "Why?", "inputs": "Interviews"}]},
            {"starts": 2027},
            {"area_choice_target": 0},
            {"area_choice_target": 101},
            {"area_choice_questions": [], "area_choice_target": 40},
            {"credible_outcomes": ["shortlisted"]},
            {"credible_outcomes": "pick"},
            {"credible_score": 60, "credible_outcomes": ["pick"]},
            # No priority countries passed here, and none named.
            {"country_submissions": {"target": 10}},
            {"country_submissions": {"target": 10, "countries": ["Niger"], "targets": {"India": 30}}},
            {"country_submissions": {"target": 10, "countries": ["Niger"], "by": "22 Dec"}},
            {"country_submissions": {"target": 0, "countries": ["Niger"]}},
            {"country_submissions": {"target": 10, "countries": "Niger"}},
        ],
    )
    def test_refuses_what_could_only_mislead(self, change):
        with pytest.raises(ValidationError):
            goals.normalise({**GOALS, **change}, QUESTIONS)

    def test_rank_reads_english_and_french(self):
        assert goals.rank("1st choice") == 1
        assert goals.rank("2e choix") == 2
        assert goals.rank("") is None


class TestGrade:
    @pytest.mark.parametrize(
        "value,expected",
        [(50, "green"), (60, "green"), (30, "amber"), (29, "red"), (0, "red")],
    )
    def test_green_amber_red(self, value, expected):
        assert goals.grade(value, 50, amber_from=60) == expected

    def test_no_target_is_no_verdict(self):
        assert goals.grade(10, None) == "none"


class TestProgress:
    def test_a_round_without_goals_has_none(self, call):
        call.goals = {}
        assert goals.progress(call, []) is None

    def test_submissions_count_every_submission(self, call):
        row = _progress(call)["submissions"]
        assert (row["value"], row["status"], row["from_priority"]) == (4, "green", 3)

    def test_credible_splits_checked_from_ai_only(self, call):
        row = _progress(call)["credible"]
        assert (row["value"], row["checked"], row["ai_only"], row["status"]) == (3, 1, 2, "amber")
        assert [a["name"] for a in row["applicants"]] == ["Alder", "Birch", "Cedar"]

    def test_country_submissions_per_country_with_own_targets_and_days_left(self, call):
        import datetime

        from django.utils import timezone

        by = (timezone.localdate() + datetime.timedelta(days=5)).isoformat()
        raw = {**GOALS, "country_submissions": {"target": 2, "targets": {"Benin": 2}, "by": by}}
        # The round's priority countries are counted when none are named.
        call.goals = goals.normalise(raw, QUESTIONS, call.priority_countries)
        call.save()
        applicants = queries.round_applicants(call, {})
        queries.review_status(call, applicants)
        out = goals.progress(call, applicants)
        row = out["rows"][0]
        assert row["key"] == "country_submissions" and out["tiles"][0]["label"] == "Countries at target"
        # Niger has Alder and Birch; Benin has Damson only; Ghana is not a priority country.
        assert [(c["country"], c["value"], c["target"], c["status"]) for c in row["countries"]] == [
            ("Benin", 1, 2, "red"),
            ("Niger", 2, 2, "green"),
        ]
        assert (row["value"], row["target"], row["status"], row["days_left"]) == (1, 2, "red", 5)

    def test_country_goal_counts_each_organisation_once_where_it_is_based(self, call):
        alder = SolicitationResponse.objects.get(solicitation=call, llo_entity__slug="alder")
        # Alder also works in Benin, and sent the form a second time.
        alder.llo_entity.marketplace_profile.countries = ["Niger", "Benin"]
        alder.llo_entity.marketplace_profile.save()
        SolicitationResponse.objects.create(
            solicitation=call,
            llo_entity=alder.llo_entity,
            org_name="Alder",
            source_row=9,
            match_state=SolicitationResponse.MATCH_EMAIL,
            responses={},
        )
        call.goals = goals.normalise(
            {**GOALS, "country_submissions": {"target": 2}}, QUESTIONS, call.priority_countries
        )
        call.save()
        applicants = queries.round_applicants(call, {})
        queries.review_status(call, applicants)
        row = goals.progress(call, applicants)["rows"][0]
        by_country = {c["country"]: [a["name"] for a in c["applicants"]] for c in row["countries"]}
        # Alder works in both but is counted once, in the first it named (marked unsure).
        assert by_country == {"Niger": ["Alder", "Birch"], "Benin": ["Damson"]}
        alder_row = next(a for a in applicants if a["name"] == "Alder")
        assert alder_row["countries"] == ["Niger", "Benin"]
        assert (alder_row["home_country"], alder_row["home_basis"]) == ("Niger", "unsure")

    def test_home_country_reads_the_first_phone_that_dials_a_country_it_works_in(self, call):
        call.questions = [
            *call.questions,
            {"id": "phone", "text": "Primary contact phone number"},
            {"id": "whatsapp", "text": "WhatsApp number"},
        ]
        call.save()
        alder = SolicitationResponse.objects.get(solicitation=call, llo_entity__slug="alder")
        alder.llo_entity.marketplace_profile.countries = ["Benin", "Niger"]
        alder.llo_entity.marketplace_profile.save()
        # A Nigeria head-office number first, then a Niger one.
        alder.responses = {**alder.responses, "phone": "+234 803 000 0000", "whatsapp": "+227 90 00 00 00"}
        alder.save()
        row = next(a for a in queries.round_applicants(call, {}) if a["name"] == "Alder")
        assert (row["home_country"], row["home_basis"]) == ("Niger", "phone")

    def test_country_submissions_refuses_a_target_for_a_country_not_counted(self):
        with pytest.raises(ValidationError):
            goals.normalise({"country_submissions": {"target": 10, "targets": {"India": 30}}}, QUESTIONS, ["Niger"])

    def test_credible_can_be_the_review_outcome_instead_of_a_score(self, call):
        from connect_labs.solicitations import vocabulary

        outcomes = {"alder": "pick", "birch": "waitlist", "cedar": "pass", "damson": "backup"}
        for review in SolicitationReview.objects.filter(response__solicitation=call).select_related("response"):
            review.outcome = outcomes[review.response.llo_entity.slug]
            review.save()
        call.goals = goals.normalise(
            {**{k: v for k, v in GOALS.items() if k != "credible_score"}, "credible_outcomes": ["pick", "backup"]},
            QUESTIONS,
        )
        call.save()
        applicants = queries.round_applicants(call, {})
        queries.review_status(call, applicants)
        out = goals.progress(call, applicants)
        row = next(r for r in out["rows"] if r["key"] == "credible")
        # Damson scored 30 but was made a backup; Birch scored 60 but was waitlisted.
        assert sorted(a["name"] for a in row["applicants"]) == ["Alder", "Damson"]
        labels = [vocabulary.OUTCOMES[k]["label"] for k in ("pick", "backup")]
        assert out["credible_rule"] == f"review outcome {labels[0]} or {labels[1]}"

    def test_per_program_counts_credible_first_choices_capped_per_country(self, call):
        call.priority_countries = ["Niger", "Benin", "Ghana"]
        row = _progress(call)["per_program"]
        a, b = row["programs"]
        # Alder and Birch are both Niger: the cap of one counts one of them, plus Cedar.
        assert (a["credible"], a["counted"], a["status"], a["capped"]) == (3, 2, "green", [("Niger", 2)])
        # Cedar ranked B first too; Damson did but is not credible.
        assert (b["credible"], b["counted"], b["status"]) == (1, 1, "red")
        assert row["status"] == "red"

    def test_per_program_counts_only_applicants_based_in_a_priority_country(self, call):
        a, b = _progress(call)["per_program"]["programs"]
        # Cedar is in Ghana, which is not on the round's list (Niger, Benin).
        assert (a["credible"], a["elsewhere"]) == (2, 1)
        assert (b["credible"], b["elsewhere"]) == (0, 1)
        # A's own list replaces the round's: now only Cedar counts for A, and B is unchanged.
        own = {**GOALS, "programs": [{**GOALS["programs"][0], "countries": ["Ghana"]}, *GOALS["programs"][1:]]}
        call.goals = goals.normalise(own, QUESTIONS)
        a, b = _progress(call)["per_program"]["programs"]
        assert [(c, [x["name"] for x in people]) for c, people in a["countries"]] == [("Ghana", ["Cedar"])]
        assert (a["elsewhere"], b["credible"]) == (2, 0)

    def test_per_program_counts_anywhere_when_no_priority_countries_are_set(self, call):
        call.priority_countries = []
        a = _progress(call)["per_program"]["programs"][0]
        assert (a["credible"], a["elsewhere"]) == (3, 0)

    def test_a_program_can_count_its_top_choices_not_only_the_first(self, call):
        # Birch ranked B second: not counted by default, counted once B takes the top 3.
        assert _progress(call)["per_program"]["programs"][1]["credible"] == 0
        a, b, c = GOALS["programs"]
        call.goals = goals.normalise({**GOALS, "programs": [a, {**b, "top_choices": 3}, c]}, QUESTIONS)
        first, second = _progress(call)["per_program"]["programs"]
        assert [(c, [x["name"] for x in people]) for c, people in second["countries"]] == [("Niger", ["Birch"])]
        # It still counts for its first choice too.
        assert first["credible"] == 2

    def test_per_program_leaves_out_who_failed_the_screen_and_keeps_who_waits(self, call):
        applicants = queries.round_applicants(call, {})
        queries.review_status(call, applicants)
        call.goals = {**call.goals, "screen": {"on": True}}
        results = {"Alder": "fail", "Birch": "person"}
        for applicant in applicants:
            applicant["screen"] = {"result": results.get(applicant["name"], "pass"), "checks": []}
        rows = {row["key"]: row for row in goals.progress(call, applicants)["rows"]}
        a = rows["per_program"]["programs"][0]
        assert [(c, [x["name"] for x in people]) for c, people in a["countries"]] == [("Niger", ["Birch"])]
        assert (a["credible"], a["screen_failed"], a["elsewhere"]) == (1, 1, 1)
        # The round-wide credible goal is a separate count and still holds all three.
        assert rows["credible"]["value"] == 3

    def test_wanted_counts_every_rank_and_flags_no_preference(self, call):
        row = _progress(call)["wanted"]
        counts = {p["key"]: p["counts"] for p in row["programs"]}
        assert counts == {"a": [3, 0, 0], "b": [2, 1, 0], "c": [1, 0, 0]}
        assert row["no_preference"] == 1  # Cedar ranked all three first

    def test_the_cap_reads_an_unprofiled_applicants_country_in_iso_words(self, call):
        # Two submissions no directory org claims, naming one country two ways: one cap.
        call.priority_countries = ["Niger", "Ghana", "Congo, Democratic Republic of the"]
        for row, written in ((6, "DRC"), (7, "DR Congo")):
            response = SolicitationResponse.objects.create(
                solicitation=call,
                org_name=f"Unclaimed {row}",
                source_row=row,
                match_state=SolicitationResponse.MATCH_UNMATCHED,
                country_as_submitted=written,
                responses={"rank_a": "1st choice"},
            )
            SolicitationReview.objects.create(response=response, kind=REVIEW_AI, score=70)
        a = _progress(call)["per_program"]["programs"][0]
        assert (a["credible"], a["counted"]) == (5, 3)
        assert len(a["capped"]) == 2 and ("Niger", 2) in a["capped"]

    def test_the_start_period_is_the_rounds_own(self, call):
        assert _progress(call)["where"]["question"] == "Where could LLOs start each program?"
        call.goals = goals.normalise({**GOALS, "starts": "Q3 2028"}, QUESTIONS)
        assert _progress(call)["where"]["question"] == "Where could LLOs start each program in Q3 2028?"

    def test_where_lists_priority_countries_first_even_at_zero(self, call):
        countries = {c["country"]: c["counts"] for c in _progress(call)["where"]["countries"]}
        assert list(countries)[:2] == ["Niger", "Benin"]
        assert countries == {"Niger": [2, 0], "Benin": [0, 1], "Ghana": [1, 1]}

    def test_a_program_with_its_own_priority_countries_is_read_against_them(self, call):
        own = {**GOALS, "programs": [{**GOALS["programs"][0], "countries": ["Ghana", "Togo"]}, *GOALS["programs"][1:]]}
        call.goals = goals.normalise(own, QUESTIONS)
        row = _progress(call)["where"]
        countries = {c["country"]: c for c in row["countries"]}
        # A's own list (Ghana, Togo) replaces the round's for A; B keeps Niger and Benin.
        assert countries["Ghana"]["priority_for"] == ["A"]
        assert [cell["priority"] for cell in countries["Ghana"]["cells"]] == [True, False]
        assert countries["Togo"]["counts"] == [0, 0] and countries["Togo"]["priority_for"] == ["A"]
        assert countries["Niger"]["priority_for"] == ["B"]
        assert [cell["priority"] for cell in countries["Niger"]["cells"]] == [False, False]
        # A: Ghana has a first choice, Togo none. B: Benin has one, Niger none.
        assert row["summary"].endswith("A 1 of 2, B 1 of 2 priority countries covered")
        assert row["own_lists"] == ["A"]

    def test_a_programs_countries_are_resolved_and_a_non_country_refused(self):
        own = {**GOALS, "programs": [{**GOALS["programs"][0], "countries": ["DRC", "Cote d'Ivoire"]}]}
        own["focus"] = ["a"]
        stored = goals.normalise(own, QUESTIONS)["programs"][0]["countries"]
        assert stored == ["Congo, Democratic Republic of the", "Côte d'Ivoire"]
        own["programs"][0]["countries"] = ["Atlantis"]
        with pytest.raises(ValidationError, match="not countries: Atlantis"):
            goals.normalise(own, QUESTIONS)

    def test_area_choice_lists_answers_and_open_questions_need_input(self, call):
        rows = _progress(call)
        assert [a["text"] for a in rows["area_choice"]["answers"]] == ["Health survey data"]
        assert rows["area_choice"]["status"] == "pending"
        assert rows["area_choice"]["summary"] == "1 answer · 1 not yet labelled"
        assert rows["open"]["status"] == "input" and rows["open"]["inputs"] == ["Interviews"]


class TestProfile:
    def test_shares_of_those_who_answered_one_per_organisation_any_form(self, call):
        answers = {"alder": {"registered": "Yes, registered"}, "birch": {"enregistree": "Oui enregistrée"}}
        answers["cedar"] = {"registered": "Registration in progress"}
        for response in SolicitationResponse.objects.filter(solicitation=call).select_related("llo_entity"):
            response.responses = {**response.responses, **answers.get(response.llo_entity.slug, {})}
            response.save()
        call.goals = goals.normalise({**GOALS, "profile": PROFILE}, QUESTIONS)
        call.save()
        applicants = queries.round_applicants(call, {})
        queries.review_status(call, applicants)
        (figure,) = goals.progress(call, applicants)["profile"]
        # Damson left it blank, so is not in the share.
        assert figure == {"label": "legally registered", "value": 2, "answered": 3, "pct": 67}

    def test_accents_and_case_do_not_matter(self):
        assert goals._plain("  OUI Enregistrée") == "oui enregistree"

    @pytest.mark.parametrize(
        "bad",
        [
            [{"questions": ["registered"], "answers": ["Yes"]}],
            [{"label": "x", "questions": ["nowhere"], "answers": ["Yes"]}],
            [{"label": "x", "questions": ["registered"], "answers": []}],
            [{"label": "x", "questions": ["registered"], "answers": ["Yes"]}] * 9,
        ],
    )
    def test_refuses_what_would_count_nobody(self, bad):
        with pytest.raises(ValidationError):
            goals.normalise({"profile": bad}, QUESTIONS)


class TestThePage:
    def test_the_owner_sees_the_goals(self, client, call, member):
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["goals-2026"])).content.decode()
        assert 'data-testid="round-goals"' in html
        assert 'data-goal="per_program" data-status="red"' in html

    def test_the_country_goal_comes_first(self, client, call, member):
        raw = {**GOALS, "country_submissions": {"target": 2, "by": "2026-12-22"}}
        call.goals = goals.normalise(raw, QUESTIONS, call.priority_countries)
        call.save()
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["goals-2026"])).content.decode()
        assert html.index('data-goal="country_submissions"') < html.index('data-goal="submissions"')
        assert 'data-testid="country-chips"' in html and "Countries at target" in html
        assert 'data-testid="country-applicants"' in html and 'data-testid="applicant-countries"' in html

    def test_the_profile_figures_show_in_the_first_card_not_the_goals(self, client, call, member):
        call.goals = goals.normalise({**GOALS, "profile": PROFILE}, QUESTIONS)
        call.save()
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["goals-2026"])).content.decode()
        assert 'data-testid="profile-figure"' in html and "legally registered" in html
        assert html.index('data-testid="round-figures"') < html.index('data-testid="profile-figures"')
        assert html.index('data-testid="profile-figures"') < html.index('data-testid="round-goals"')

    def test_a_round_with_only_profile_figures_draws_no_goals_card(self, client, call, member):
        call.goals = goals.normalise({"profile": PROFILE}, QUESTIONS)
        call.save()
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["goals-2026"])).content.decode()
        assert 'data-testid="profile-figures"' in html
        assert 'data-testid="round-goals"' not in html

    def test_nobody_else_does(self, client, call, outsider):
        client.force_login(outsider)
        html = client.get(reverse("marketplace:round", args=["goals-2026"])).content.decode()
        assert 'data-testid="round-goals"' not in html

    def test_a_round_without_goals_draws_no_section(self, client, call, member):
        call.goals = {}
        call.save()
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["goals-2026"])).content.decode()
        assert 'data-testid="round-goals"' not in html


class TestTheTool:
    def test_the_owner_sets_and_clears_them(self, call, ace):
        assert tools.marketplace_round_goals_set(ace, "goals-2026", {"submissions": 9})["goals"] == {"submissions": 9}
        assert tools.marketplace_round_goals_set(ace, "goals-2026", {})["goals"] == {}

    def test_a_bad_goal_is_refused(self, call, ace):
        with pytest.raises(MCPToolError):
            tools.marketplace_round_goals_set(ace, "goals-2026", {"programs": [{"key": "a", "questions": ["nope"]}]})

    def test_nobody_else_sets_them(self, call, outsider):
        with pytest.raises(MCPToolError):
            tools.marketplace_round_goals_set(outsider, "goals-2026", {"submissions": 9})


AREA_ANSWERS = {
    "alder": "Health survey data",
    "birch": "Nous avons utilisé les données du district sanitaire",
    "cedar": "The poorest villages",
    "damson": "Where our office is",
}
LABELS = {
    "Health survey data": "data",
    "Nous avons utilisé les données du district sanitaire": "data",
    "The poorest villages": "need",
    "Where our office is": "other",
}


@built_once
def answered(call):
    """Every applicant answered the area question, one in French."""
    for r in call.responses.select_related("llo_entity"):
        r.responses = {**r.responses, "areas": AREA_ANSWERS[r.llo_entity.slug]}
        r.save()
    call.goals = goals.normalise({**GOALS, "area_choice_target": 50}, QUESTIONS)
    call.save()
    return call


@pytest.fixture
def model(monkeypatch):
    """The model call, stubbed: a label from the text. Yields every text it was asked about."""
    asked = []

    def classify(text):
        asked.append(text)
        if text == "boom":
            raise RuntimeError("model down")
        return area_choice.AreaChoice(label=LABELS.get(text, "other"), reason=f"Read: {text[:20]}")

    monkeypatch.setattr(area_choice, "classify_text", classify)
    return asked


def _set_answer(call, slug, text):
    r = call.responses.get(llo_entity__slug=slug)
    r.responses = {**r.responses, "areas": text}
    r.save()
    return r


class TestClassify:
    def test_labels_every_answer_once(self, answered, model):
        result = area_choice.classify_round(answered)
        assert (result["classified"], result["failed"], result["remaining"]) == (4, 0, 0)
        assert sorted(AreaChoiceLabel.objects.values_list("label", flat=True)) == ["data", "data", "need", "other"]
        # Nothing new: a second run asks the model nothing.
        model.clear()
        assert area_choice.classify_round(answered)["classified"] == 0
        assert model == []

    def test_reads_again_only_an_answer_that_changed(self, answered, model):
        area_choice.classify_round(answered)
        model.clear()
        r = _set_answer(answered, "damson", "The poorest villages")
        assert area_choice.classify_round(answered)["classified"] == 1
        assert model == ["The poorest villages"]
        assert AreaChoiceLabel.objects.get(response=r).label == "need"

    def test_one_failure_does_not_stop_the_rest(self, answered, model):
        _set_answer(answered, "damson", "boom")
        result = area_choice.classify_round(answered)
        assert (result["classified"], result["failed"], result["remaining"]) == (3, 1, 1)

    def test_the_call_asks_for_a_label_and_reason(self, monkeypatch):
        asked = []
        monkeypatch.setattr(area_choice.calls, "run", lambda *a, **kw: asked.append((a, kw)))
        area_choice.classify_text("We used the DHS survey")
        [((use, text), kw)] = asked
        assert (use, text) == ("area_choice", "We used the DHS survey")
        assert kw == {"output": area_choice.AreaChoice, "instructions": area_choice.INSTRUCTIONS}

    def test_the_task_classifies_the_round(self, answered, model):
        from connect_labs.marketplace.tasks import classify_area_choices

        assert classify_area_choices(answered.pk)["classified"] == 4


class TestAreaChoiceGrade:
    def test_graded_on_the_share_citing_data(self, answered, model):
        area_choice.classify_round(answered)
        row = _progress(answered)["area_choice"]
        # 2 of 4 cite data against a 50% target.
        assert (row["value"], row["of"], row["data_pct"], row["status"]) == (2, 4, 50, "green")
        assert [k["count"] for k in row["kinds"]] == [2, 1, 1]
        assert [i["label"] for i in row["answers"]] == ["data", "data", "need", "other"]
        assert row["answers"][0]["reason"].startswith("Read: ")

    def test_amber_and_red_against_the_target(self, answered, model):
        area_choice.classify_round(answered)
        answered.goals = {**answered.goals, "area_choice_target": 80}
        assert _progress(answered)["area_choice"]["status"] == "amber"  # 50 is past 60% of 80
        answered.goals = {**answered.goals, "area_choice_target": 100}
        assert _progress(answered)["area_choice"]["status"] == "red"

    def test_no_target_shows_the_split_without_a_verdict(self, answered, model):
        area_choice.classify_round(answered)
        answered.goals = {k: v for k, v in answered.goals.items() if k != "area_choice_target"}
        assert _progress(answered)["area_choice"]["status"] == "none"

    def test_a_label_for_old_text_does_not_count(self, answered, model):
        area_choice.classify_round(answered)
        _set_answer(answered, "alder", "Changed my mind")
        row = _progress(answered)["area_choice"]
        assert (row["value"], row["waiting"], row["status"]) == (1, 1, "red")
        assert row["summary"] == "25% of 4 answers cite data · 1 not yet labelled"

    def test_the_page_draws_the_bar_and_the_labels(self, client, answered, model, member):
        area_choice.classify_round(answered)
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["goals-2026"])).content.decode()
        assert 'data-goal="area_choice" data-status="green"' in html
        assert 'data-testid="area-choice-bar"' in html
        assert html.count('data-testid="area-choice-answer" data-label="data"') == 2


class TestStartingIt:
    def test_the_owner_queues_a_run(self, answered, ace, monkeypatch):
        queued = []
        monkeypatch.setattr(area_choice, "queue", lambda round_: queued.append(round_.pk) or True)
        result = tools.marketplace_round_area_choice_classify(ace, "goals-2026")
        assert (result["answered"], result["waiting"], result["queued"]) == (4, 4, True)
        assert queued == [answered.pk]

    def test_nobody_else_does(self, answered, outsider):
        with pytest.raises(MCPToolError):
            tools.marketplace_round_area_choice_classify(outsider, "goals-2026")

    def test_a_round_without_the_question_is_refused(self, call, ace):
        call.goals = {"submissions": 4}
        call.save()
        with pytest.raises(MCPToolError):
            tools.marketplace_round_area_choice_classify(ace, "goals-2026")

    def test_the_command_runs_it_here(self, answered, model):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command("marketplace_area_choice", "goals-2026", "--dry-run", stdout=out)
        assert "4 waiting" in out.getvalue() and not model
        call_command("marketplace_area_choice", "goals-2026", stdout=out)
        assert AreaChoiceLabel.objects.count() == 4
