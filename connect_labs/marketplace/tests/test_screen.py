"""The Screen: pass, fail, or a person decides, on three checks. All data invented."""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.exceptions import ValidationError
from django.urls import reverse

from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import goals, queries, screen
from connect_labs.marketplace.models import OrgProfile
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools import marketplace as tools
from connect_labs.solicitations.local_models import ScreenDecision, Solicitation, SolicitationResponse
from connect_labs.supply_chain.runner import dimagi_org

pytestmark = pytest.mark.django_db

QUESTIONS = [
    {"id": "program", "text": "Briefly describe that program."},
    {"id": "programme", "text": "Décrivez brièvement ce programme."},
    {"id": "manage", "text": "Could your organization manage 100 FLWs?"},
    {"id": "quality", "text": "What is most important for quality?"},
    {"id": "where", "text": "Country - State/Region - Districts/LGAs you cover"},
    {"id": "registered", "text": "Is your organization legally registered?"},
    {"id": "enregistree", "text": "Votre organisation est-elle enregistrée ?"},
    {"id": "kind", "text": "Which describes your organization?"},
]
SETTINGS = {
    "answers": [["program", "programme"], ["manage"], ["quality"], ["where"]],
    "registration": ["registered", "enregistree"],
    "org_type": ["kind"],
    "min_answers": 3,
}
LONG = "We trained forty community volunteers to visit households every month in two districts"
OTHER_LONG = "Supervisors meet each worker weekly and check a sample of their visits by phone"
THIRD_LONG = "Clear protocols, steady pay on time and supportive supervision keep the quality high"
GOOD = {
    "program": LONG,
    "manage": OTHER_LONG,
    "quality": THIRD_LONG,
    "registered": "Yes, registered",
    "kind": "Non-Governmental Organization (NGO)",
}


def _response(answers, *, name="Acacia Health", match=SolicitationResponse.MATCH_EMAIL, website=""):
    return SolicitationResponse(org_name=name, match_state=match, responses=answers, website_as_submitted=website)


def _settings():
    return screen.normalise(SETTINGS, {q["id"] for q in QUESTIONS})


def _text():
    return {q["id"]: q["text"] for q in QUESTIONS}


class TestReal:
    @pytest.mark.parametrize(
        "registration, website, expected",
        [
            ("Yes, registered", "", "pass"),
            ("Oui, enregistrée", "", "pass"),
            ("No, we operate through a fiscal sponsor or parent organization", "", "pass"),
            ("Non, nous fonctionnons par l\u2019intermédiaire d'un parrain fiscal", "", "pass"),
            ("No, we are not registered and have no fiscal sponsor", "", "person"),
            ("Registration in progress", "", "pass"),
            ("Nous n'avons pas actuellement d'enregistrement ni de parrain", "", "fail"),
            ("We do not currently have registration or a sponsor", "acacia.example.org", "pass"),
            ("", "acacia.example.org", "pass"),
            ("", "linkedin.com/in/someone", "person"),
            ("", "", "person"),
        ],
    )
    def test_registration_and_website(self, registration, website, expected):
        answers = {"registered": registration} if registration else {}
        result, _ = screen.check_real(_response(answers, website=website), _settings())
        assert result == expected

    def test_matching_the_directory_is_not_itself_a_pass(self):
        """Matched or not, the same evidence decides; only an email for a name fails unmatched."""
        unmatched = SolicitationResponse.MATCH_UNMATCHED
        assert screen.check_real(_response(GOOD, match=unmatched), _settings())[0] == "pass"
        assert screen.check_real(_response(GOOD, name="a@b.invalid", match=unmatched), _settings())[0] == "fail"
        silent = {**GOOD, "registered": ""}
        assert screen.check_real(_response(silent, match=unmatched), _settings())[0] == "person"
        assert screen.check_real(_response(silent), _settings())[0] == "person"

    @pytest.mark.parametrize(
        "registration, website, expected",
        [
            ("Yes, registered", "www.acacia.example.org", "pass"),
            ("Oui enregistrée", "https://www.facebook.com/acacia", "pass"),
            ("Yes, registered", "", "pass"),
            ("Yes, registered", "Acacia Health", "pass"),  # the name typed where the site goes
            ("Registration in progress", "", "pass"),
            ("No, we operate through a fiscal sponsor or parent organization", "", "pass"),
            ("We do not currently have registration or a sponsor", "www.acacia.example.org", "pass"),
            ("We do not currently have registration or a sponsor", "", "fail"),
            ("", "linkedin.com/in/someone", "person"),
        ],
    )
    def test_unmatched_is_judged_like_everyone_else(self, registration, website, expected):
        answers = {**GOOD, "registered": registration}
        response = _response(answers, match=SolicitationResponse.MATCH_UNMATCHED, website=website)
        assert screen.check_real(response, _settings())[0] == expected

    def test_an_email_for_a_name_still_fails_with_a_website(self):
        response = _response(
            GOOD, name="a@b.invalid", match=SolicitationResponse.MATCH_UNMATCHED, website="www.acacia.example.org"
        )
        assert screen.check_real(response, _settings())[0] == "fail"

    def test_dismissed_as_not_an_organisation_fails(self):
        response = _response(GOOD, match=SolicitationResponse.MATCH_NOT_LLO)
        assert screen.check_real(response, _settings())[0] == "fail"

    def test_delivered_on_connect_passes_whatever_it_said(self):
        response = _response({"registered": "We do not currently have registration"})
        assert screen.check_real(response, _settings(), delivered=True)[0] == "pass"


class TestAnswers:
    def test_three_answers_of_its_own_pass(self):
        assert screen.check_answers(_response(GOOD), _settings(), _text())[0] == "pass"

    def test_two_go_to_a_person_and_one_fails(self):
        two = {**GOOD, "quality": "Training"}
        one = {**two, "manage": "Yes"}
        assert screen.check_answers(_response(two), _settings(), _text())[0] == "person"
        assert screen.check_answers(_response(one), _settings(), _text())[0] == "fail"

    def test_the_french_form_counts(self):
        french = {**GOOD, "programme": LONG}
        del french["program"]
        assert screen.check_answers(_response(french), _settings(), _text())[0] == "pass"

    def test_copies_and_repeats_do_not_count(self):
        copied = {**GOOD, "manage": LONG, "quality": "Country - State/Region - Districts/LGAs you cover"}
        result, why = screen.check_answers(_response(copied), _settings(), _text())
        assert result == "fail" and why.startswith("1 of 4")


class TestType:
    @pytest.mark.parametrize(
        "name, kind, expected",
        [
            ("Acacia Health", "Non-Governmental Organization (NGO)", "pass"),
            ("Acacia Santé", "Organisation non gouvernementale (ONG)", "pass"),
            ("Acacia Women", "Women-led", "person"),
            ("Acacia Femmes", "Organisation dirigée par des femmes", "person"),
            ("Acacia Health", "Women-led; Non-Governmental Organization (NGO)", "pass"),
            ("Acacia Health", "Private company", "fail"),
            ("Acacia Health", "Hospital", "fail"),
            ("Acacia Health", "Government", "fail"),
            ("Acacia Health", "Non-Governmental Organization (NGO); Private company", "person"),
            ("Acacia Health", "A youth movement", "person"),
            ("Acacia Trading Ltd", "", "fail"),
            ("Acacia Trading Ltd", "Non-Governmental Organization (NGO)", "person"),
            ("Acacia Foundation Ltd", "", "person"),
            ("Ministry of Health Acacia", "Non-Governmental Organization (NGO)", "fail"),
        ],
    )
    def test_kinds(self, name, kind, expected):
        answers = {"kind": kind} if kind else {}
        assert screen.check_type(_response(answers, name=name), _settings(), name)[0] == expected


class TestOverall:
    def test_all_three_must_pass(self):
        assert screen.screen_response(_response(GOOD), _settings(), _text())["result"] == "pass"
        assert screen.screen_response(_response({**GOOD, "kind": ""}), _settings(), _text())["result"] == "person"
        bad = {**GOOD, "registered": "We do not currently have registration"}
        assert screen.screen_response(_response(bad), _settings(), _text())["result"] == "fail"


class TestNormalise:
    def test_keeps_a_valid_set_with_defaults(self):
        assert _settings()["min_words"] == screen.DEFAULT_MIN_WORDS

    @pytest.mark.parametrize(
        "change",
        [
            {"answers": []},
            {"answers": [["nope"]]},
            {"registration": ["nope"]},
            {"min_answers": 5},
            {"min_words": 0},
            {"colour": "blue"},
        ],
    )
    def test_refuses_what_could_mislead(self, change):
        with pytest.raises(ValidationError):
            goals.normalise({"screen": {**SETTINGS, **change}}, QUESTIONS)


def _applicant(call, slug, country, row, answers, *, match=SolicitationResponse.MATCH_EMAIL, org=None):
    if org is None and match != SolicitationResponse.MATCH_UNMATCHED:
        org = LabsOrg.objects.create(slug=slug, name=slug.title())
        OrgProfile.objects.create(org=org, countries=[country])
    return SolicitationResponse.objects.create(
        solicitation=call,
        llo_entity=org,
        org_name=org.name if org else slug.title(),
        country_as_submitted=country,
        source_row=row,
        match_state=match,
        responses=answers,
    )


@built_once
def call():
    call = Solicitation.objects.create(
        owner_org=dimagi_org(),
        slug="screen-2026",
        title="Screen round",
        solicitation_type="eoi",
        status="active",
        questions=QUESTIONS,
        priority_countries=["Niger", "Benin"],
    )
    _applicant(call, "alder", "Niger", 2, GOOD)
    _applicant(call, "birch", "Niger", 3, {**GOOD, "quality": "", "manage": "Yes"})
    _applicant(call, "cedar", "Niger", 4, {**GOOD, "kind": ""})
    _applicant(call, "damson", "Benin", 5, GOOD)
    call.goals = goals.normalise(
        {"country_submissions": {"target": 3}, "screen": SETTINGS}, QUESTIONS, call.priority_countries
    )
    call.save()
    return call


def _progress(call):
    applicants = queries.round_applicants(call, {})
    queries.review_status(call, applicants)
    return applicants, {row["key"]: row for row in goals.progress(call, applicants)["rows"]}


class TestCountries:
    def test_the_target_counts_everyone_and_the_split_says_who_passes(self, call):
        _, rows = _progress(call)
        niger = next(c for c in rows["country_submissions"]["countries"] if c["country"] == "Niger")
        assert (niger["value"], niger["status"]) == (3, "green")
        assert (niger["screen"]["pass"], niger["screen"]["person"], niger["screen"]["fail"]) == (1, 1, 1)

    def test_the_screen_row(self, call):
        _, rows = _progress(call)
        row = rows["screen"]
        assert (row["pass"], row["person"], row["fail"]) == (2, 1, 1)
        assert [a["name"] for a in row["applicants"]] == ["Cedar", "Birch"]

    def test_a_round_without_the_screen_has_no_split(self, call):
        call.goals = goals.normalise({"country_submissions": {"target": 3}}, QUESTIONS, call.priority_countries)
        call.save()
        _, rows = _progress(call)
        assert "screen" not in rows
        assert all(c["screen"] is None for c in rows["country_submissions"]["countries"])


class TestBestSubmissionAndDecisions:
    def test_one_good_submission_is_enough(self, call):
        birch = call.responses.get(llo_entity__slug="birch")
        _applicant(call, "birch", "Niger", 6, GOOD, org=birch.llo_entity)
        applicants, _ = _progress(call)
        assert next(a for a in applicants if a["name"] == "Birch")["screen"]["result"] == "pass"

    def test_a_persons_decision_outranks_the_checks(self, call, ace):
        from connect_labs.solicitations.data_access import SolicitationsDataAccess

        cedar = call.responses.get(llo_entity__slug="cedar")
        SolicitationsDataAccess(user=ace).decide_screen(cedar.pk, "pass", "A community group we know")
        applicants, rows = _progress(call)
        mine = next(a for a in applicants if a["name"] == "Cedar")["screen"]
        assert (mine["result"], mine["decided_by_person"], mine["checks_result"]) == ("pass", True, "person")
        assert rows["screen"]["decided"] == 1

    def test_a_decision_needs_a_reason_and_can_be_cleared(self, call, ace):
        from connect_labs.solicitations.data_access import SolicitationsDataAccess

        cedar = call.responses.get(llo_entity__slug="cedar")
        access = SolicitationsDataAccess(user=ace)
        with pytest.raises(ValueError):
            access.decide_screen(cedar.pk, "pass", " ")
        access.decide_screen(cedar.pk, "fail", "A shop")
        access.decide_screen(cedar.pk, "clear", "")
        assert not ScreenDecision.objects.exists()


class TestThePage:
    def test_the_owner_sees_the_column_split_and_filter(self, client, call, member):
        client.force_login(member)
        html = client.get(reverse("marketplace:round", args=["screen-2026"])).content.decode()
        assert 'data-goal="screen"' in html and 'data-testid="country-screen"' in html
        # The split shows on the country chips, without opening the goal.
        assert 'data-testid="country-card"' in html and "1 pass · 1 review · 1 fail" in html
        assert 'data-testid="applicant-screen"' in html and 'data-testid="screen-filters"' in html
        assert 'data-testid="screen-decide"' in html

    def test_the_filter_shows_one_result(self, client, call, member):
        client.force_login(member)
        response = client.get(reverse("marketplace:round", args=["screen-2026"]), {"screen": "fail"})
        assert [a["name"] for a in response.context["table_rows"]] == ["Birch"]

    def test_the_owner_decides_by_hand(self, client, call, member):
        client.force_login(member)
        cedar = call.responses.get(llo_entity__slug="cedar")
        client.post(reverse("marketplace:screen_decide", args=[cedar.pk]), {"result": "pass", "why": "Known to us"})
        assert ScreenDecision.objects.get(response=cedar).decided_by == member

    def test_nobody_else_decides(self, client, call, outsider):
        client.force_login(outsider)
        cedar = call.responses.get(llo_entity__slug="cedar")
        response = client.post(reverse("marketplace:screen_decide", args=[cedar.pk]), {"result": "pass", "why": "x"})
        assert response.status_code == 404 and not ScreenDecision.objects.exists()


class TestTheTool:
    def test_decides_and_clears(self, call, ace):
        cedar = call.responses.get(llo_entity__slug="cedar")
        assert tools.marketplace_round_screen_decide(ace, cedar.pk, "fail", "A shop")["result"] == "fail"
        assert tools.marketplace_round_screen_decide(ace, cedar.pk, "clear")["result"] == "cleared"

    def test_refuses_an_outsider_and_a_round_without_the_screen(self, call, ace, outsider):
        cedar = call.responses.get(llo_entity__slug="cedar")
        with pytest.raises(MCPToolError):
            tools.marketplace_round_screen_decide(outsider, cedar.pk, "pass", "x")
        call.goals = {}
        call.save()
        with pytest.raises(MCPToolError):
            tools.marketplace_round_screen_decide(ace, cedar.pk, "pass", "x")
