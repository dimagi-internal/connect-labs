"""Credible from two scores on the follow-up forms: Capability and Quality. All data invented.

The model is never called: `credibility.read_text` is replaced by a stub that
scores from the prompt, so a test can say what the AI "read".
"""

import io

import openpyxl
import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from connect_labs.marketplace import credibility, followup_responses, goals, queries, review_steps
from connect_labs.marketplace.tests.round_fixtures import CRITERIA
from connect_labs.mcp.tools import marketplace as tools
from connect_labs.solicitations.local_models import CredibilityScore, SolicitationFollowup

pytestmark = pytest.mark.django_db

RUBRIC = {
    "capability": {
        "pass": 2,
        "parts": [
            {"id": "flw", "name": "FLW program run", "weight": 60, "strong": "100+ workers, with places"},
            {"id": "supplies", "name": "Supplies", "weight": 40, "strong": "named suppliers", "followup": True},
        ],
    },
    "quality": {
        "pass": 3,
        "parts": [
            {"id": "plan", "name": "Plan to manage 100 FLWs", "weight": 70, "strong": "a supervision ratio"},
            {"id": "original", "name": "Specific, original answers", "weight": 30, "strong": "nothing copied"},
        ],
    },
    "properties": [{"key": "women_led", "label": "Women-led", "means": "Led by women"}],
}

FOLLOWUP_ANSWER = "We supervise 120 workers at one supervisor to ten in Tahoua."


def _stub(scores, quote=FOLLOWUP_ANSWER, props=None):
    """A model that gives these part scores, quoting `quote`."""

    def read_text(prompt):
        return credibility.Reading(
            parts=[
                credibility.PartScore(part_id=pid, score=value, why="because", quote=quote)
                for pid, value in scores.items()
            ],
            properties=[credibility.FoundProperty(**p) for p in props or []],
        )

    return read_text


@pytest.fixture
def scored_round(round_):
    """The shared round, scoring credible on follow-ups; Fenwick Trust answered one."""
    round_.followup_forms = followup_responses.normalise_forms(
        [{"key": "chc", "label": "CHC", "spreadsheet_id": "sheet-x", "tab": "CHC", "program": "CHC"}]
    )
    round_.followup_forms[0]["questions"] = [
        {"id": "org", "text": "Organization name"},
        {"id": "workers", "text": "How do you supervise workers?"},
    ]
    round_.goals = goals.normalise({"credible": 1, "credible_scores": RUBRIC}, round_.questions)
    round_.save()
    fenwick = round_.responses.get(org_name="Fenwick Trust")
    SolicitationFollowup.objects.create(
        solicitation=round_,
        response=fenwick,
        form_key="chc",
        program="CHC",
        source_row=2,
        org_name="Fenwick Trust",
        answers={"org": "Fenwick Trust", "workers": FOLLOWUP_ANSWER},
        match_state=SolicitationFollowup.MATCH_ORG,
    )
    return round_


class TestTheRubric:
    def test_keeps_a_valid_rubric(self):
        got = credibility.normalise(RUBRIC)
        assert got["capability"]["pass"] == 2 and got["quality"]["parts"][0]["id"] == "plan"
        assert got["capability"]["parts"][1]["followup"] is True

    @pytest.mark.parametrize(
        "change",
        [
            lambda r: r["capability"]["parts"][0].update(weight=50),  # weights add to 90
            lambda r: r["capability"]["parts"][0].update(weight=60.5),  # not a whole number
            lambda r: r["quality"]["parts"][1].update(id="flw"),  # an id used twice
            lambda r: r["quality"].update({"pass": 7}),
            lambda r: r["quality"]["parts"][0].update(strong=""),
            lambda r: r["properties"].append({"key": "other", "label": "x"}),
            lambda r: r.update(extra=1),
        ],
    )
    def test_refuses_what_would_mislead(self, change):
        import copy

        bad = copy.deepcopy(RUBRIC)
        change(bad)
        with pytest.raises(ValidationError):
            credibility.normalise(bad)

    def test_is_one_way_of_reading_credible(self):
        with pytest.raises(ValidationError):
            goals.normalise({"credible_scores": RUBRIC, "credible_outcomes": ["pick"]}, [])

    def test_a_pass_mark_change_needs_no_rescore(self):
        moved = credibility.normalise({**RUBRIC, "quality": {**RUBRIC["quality"], "pass": 4}})
        assert credibility.rubric_hash(moved) == credibility.rubric_hash(credibility.normalise(RUBRIC))

    def test_a_part_with_no_score_drops_out_with_its_weight(self):
        parts = credibility.normalise(RUBRIC)["capability"]["parts"]
        assert credibility.combine({"flw": 4, "supplies": None}, parts) == 4.0
        assert credibility.combine({"flw": 4, "supplies": 1}, parts) == 2.8
        assert credibility.combine({}, parts) is None


class TestReading:
    def test_keeps_only_quotes_the_applicant_wrote(self):
        rubric = credibility.normalise(RUBRIC)
        source = credibility._squash(FOLLOWUP_ANSWER)
        reading = credibility.Reading(
            parts=[
                credibility.PartScore(part_id="flw", score=5, why="w", quote="supervise 120 workers"),
                credibility.PartScore(part_id="plan", score=4, why="w", quote="we run 900 clinics"),
                credibility.PartScore(part_id="made_up", score=5, why="w"),
            ],
            properties=[
                credibility.FoundProperty(key="women_led", quote="one supervisor to ten"),
                credibility.FoundProperty(key="women_led", quote="never said"),
                *[credibility.FoundProperty(key="other", label=f"thing {i}", quote="Tahoua") for i in range(5)],
            ],
        )
        got = credibility._record(rubric, reading, source)
        assert got["notes"]["flw"]["quote"] == "supervise 120 workers"
        assert got["notes"]["plan"]["quote"] == ""
        assert "made_up" not in got["parts"]
        assert [p["key"] for p in got["properties"]].count("women_led") == 1
        assert sum(1 for p in got["properties"] if p["found"] == "ai") == 3


class TestRunning:
    def test_scores_only_applicants_with_a_follow_up(self, scored_round, member, monkeypatch):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 4, "supplies": None, "plan": 3, "original": 3}))
        got = credibility.run(member, scored_round)
        assert len(got["scored"]) == 1 and not got["failed"]
        score = CredibilityScore.objects.get()
        assert (score.capability, score.quality) == (4.0, 3.0)
        assert score.parts["supplies"] is None
        assert score.response.org_name == "Fenwick Trust"

    def test_a_second_run_skips_and_replace_keeps_history(self, scored_round, member, monkeypatch):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 4, "plan": 3, "original": 3}))
        credibility.run(member, scored_round)
        assert not credibility.run(member, scored_round)["scored"]
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 1, "plan": 1, "original": 1}))
        credibility.run(member, scored_round, replace=True)
        assert CredibilityScore.objects.count() == 1 and CredibilityScore.all_versions.count() == 2
        assert CredibilityScore.objects.get().capability == 1.0

    def test_a_score_saved_meanwhile_is_kept_without_replace(self, scored_round, member, monkeypatch):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 4, "plan": 3, "original": 3}))
        fenwick = scored_round.responses.get(org_name="Fenwick Trust")
        rubric = credibility.rubric_of(scored_round)
        record = credibility._record(rubric, _stub({"flw": 2})(""), "")
        first = credibility._save(scored_round, fenwick, record, credibility.rubric_hash(rubric), "m", member)
        assert credibility._save(scored_round, fenwick, record, credibility.rubric_hash(rubric), "m", member) is None
        assert CredibilityScore.objects.get() == first

    def test_a_model_failure_is_reported_not_raised(self, scored_round, member, monkeypatch):
        def broken(prompt):
            raise RuntimeError("model down")

        monkeypatch.setattr(credibility, "read_text", broken)
        got = credibility.run(member, scored_round)
        assert got["failed"] and not CredibilityScore.objects.exists()

    def test_a_reading_has_a_time_limit(self):
        # A call Anthropic never answers must fail, not hold a worker for the whole run.
        credibility._agent.cache_clear()
        assert credibility._agent().model_settings["timeout"] == credibility.CALL_TIMEOUT

    def test_a_timed_out_reading_is_reported_and_the_rest_are_scored(self, scored_round, member, monkeypatch):
        calls = []

        def slow_then_fine(prompt):
            calls.append(prompt)
            if len(calls) == 1:
                raise TimeoutError("Request timed out.")
            return _stub({"flw": 4, "plan": 3, "original": 3})(prompt)

        monkeypatch.setattr(credibility, "WORKERS", 1)
        monkeypatch.setattr(credibility, "read_text", slow_then_fine)
        got = credibility.run(member, scored_round)
        assert len(got["failed"]) == 1 and "TimeoutError" in got["failed"][0]["error"]
        assert len(got["scored"]) == len(calls) - 1

    def test_only_its_reviewers_may_run_it(self, scored_round, outsider):
        from django.core.exceptions import PermissionDenied

        with pytest.raises(PermissionDenied):
            credibility.run(outsider, scored_round)

    def test_the_prompt_carries_the_rubric_and_the_follow_up(self, scored_round, member, monkeypatch):
        seen = []

        def read_text(prompt):
            seen.append(prompt)
            return _stub({"flw": 3})(prompt)

        monkeypatch.setattr(credibility, "read_text", read_text)
        credibility.run(member, scored_round)
        assert "`supplies`" in seen[0] and "Asked only on some follow-up forms" in seen[0]
        assert FOLLOWUP_ANSWER in seen[0] and "Women-led" in seen[0]

    def test_a_question_asked_and_left_blank_is_marked(self, scored_round, member, monkeypatch):
        scored_round.followup_forms[0]["questions"].append({"id": "risks", "text": "What could go wrong?"})
        scored_round.save()
        seen = []

        def read_text(prompt):
            seen.append(prompt)
            return _stub({"flw": 3})(prompt)

        monkeypatch.setattr(credibility, "read_text", read_text)
        credibility.run(member, scored_round)
        assert "### What could go wrong?\n(left blank)" in seen[0]

    def test_a_follow_up_flag_change_asks_for_a_rescore(self):
        flipped = credibility.normalise(RUBRIC)
        flipped["capability"]["parts"][1]["followup"] = False
        assert credibility.rubric_hash(flipped) != credibility.rubric_hash(credibility.normalise(RUBRIC))


class TestCredibleOnTheGoals:
    def _goals(self, round_):
        applicants = queries.round_applicants(round_, {})
        queries.review_status(round_, applicants)
        return goals.progress(round_, applicants)

    def test_credible_is_both_pass_marks(self, scored_round, member, monkeypatch):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 2, "plan": 3, "original": 3}))
        credibility.run(member, scored_round)
        progress = self._goals(scored_round)
        row = next(r for r in progress["rows"] if r["key"] == "credible")
        assert progress["by_scores"] and row["value"] == 1 and row["no_followup"] == 2
        assert progress["credible_rule"] == "answered a follow-up, Capability 2+ and Quality 3+"
        assert [x["name"] for x in row["applicants"]] == ["Fenwick Trust"]

    def test_the_overview_draws_with_scores_on(self, client, scored_round, member, monkeypatch):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 2, "plan": 3, "original": 3}))
        credibility.run(member, scored_round)
        client.force_login(member)
        page = client.get(reverse("marketplace:round", args=["battery-2026"]))
        assert page.status_code == 200 and 'data-testid="credible-by-scores"' in page.content.decode()

    def test_short_on_quality_is_not_credible(self, scored_round, member, monkeypatch):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 5, "plan": 2, "original": 3}))
        credibility.run(member, scored_round)
        row = next(r for r in self._goals(scored_round)["rows"] if r["key"] == "credible")
        assert row["value"] == 0


class TestTheRoundTable:
    """The Credibility column and chips on "Who applied": Fenwick is scored, the other two have no follow-up."""

    def _open(self, client, user, **params):
        client.force_login(user)
        return client.get(reverse("marketplace:round", args=["battery-2026"]), params)

    def _export(self, client, user, **data):
        client.force_login(user)
        response = client.post(reverse("marketplace:round_applications_export", args=["battery-2026"]), data)
        return openpyxl.load_workbook(io.BytesIO(response.content))

    def test_shows_both_scores_and_a_chip_for_each_state(self, client, scored_round, member, monkeypatch):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 4, "plan": 3, "original": 3}))
        credibility.run(member, scored_round)
        page = self._open(client, member)
        body = page.content.decode()
        assert "Capability 4.0 · Quality 3.0" in body
        counts = {c["key"]: c["count"] for c in page.context["credible_states"]}
        assert counts == {"yes": 1, "no": 0, "waiting": 0, "none": 2}
        for key in counts:
            assert f'data-testid="credible-filter-{key}"' in body

    @pytest.mark.parametrize("quality, state", [(3, "yes"), (2, "no")])
    def test_the_chip_filters_by_state(self, client, scored_round, member, monkeypatch, quality, state):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 4, "plan": quality, "original": quality}))
        credibility.run(member, scored_round)
        shown = self._open(client, member, credible=state).context["table_rows"]
        assert [a["name"] for a in shown] == ["Fenwick Trust"]
        assert len(self._open(client, member, credible="none").context["table_rows"]) == 2
        assert len(self._open(client, member, credible="bogus").context["table_rows"]) == 3

    def test_an_applicant_not_scored_yet_is_waiting(self, client, scored_round, member):
        page = self._open(client, member, credible="waiting")
        assert [a["name"] for a in page.context["table_rows"]] == ["Fenwick Trust"]

    def test_sorts_credible_first_and_higher_scores_first(self):
        def key(state, capability=None, quality=None):
            return credibility._sort({"state": state, "capability": capability, "quality": quality})

        order = [key("yes", 5, 5), key("yes", 3, 3.5), key("no", 5, 1), key("no", 1, 1), key("waiting"), key("none")]
        assert order == sorted(order)

    def test_the_export_carries_the_scores_and_takes_the_filter(self, client, scored_round, member, monkeypatch):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 4, "plan": 3, "original": 3}))
        credibility.run(member, scored_round)
        book = self._export(client, member, credible="yes")
        head, *rows = book["Applications"].iter_rows(values_only=True)
        row = dict(zip(head, rows[0]))
        assert len(rows) == 1
        assert (row["Credibility"], row["Capability"], row["Quality"]) == ("Credible", 4, 3)
        about = {r[0]: r[1] for r in book["About this export"].iter_rows(values_only=True)}
        assert about["Filters"] == "Credibility: Credible"

    def test_a_round_without_the_scores_has_neither(self, client, round_, member):
        body = self._open(client, member).content.decode()
        assert 'data-testid="credible-filters"' not in body and 'data-testid="applicant-credible"' not in body


def _page(client, user, step, **params):
    client.force_login(user)
    return client.get(reverse("marketplace:round_review_step", args=["battery-2026", step]), params)


class TestTheCredibleStep:
    def test_the_steps_are_credible_analysis_and_human_review(self, client, scored_round, member):
        page = _page(client, member, "credible")
        assert page.status_code == 200
        assert [s["key"] for s in page.context["steps"]] == ["credible", "ai-analysis", "human-review"]
        assert review_steps.steps_for(scored_round) is review_steps.SCORED_STEPS

    @pytest.mark.parametrize("old", ["criteria", "ai-review"])
    def test_criteria_and_ai_review_open_ai_analysis(self, client, scored_round, member, old):
        response = _page(client, member, old)
        assert response.status_code == 302 and response.url.endswith("/review/ai-analysis/")

    def test_ai_analysis_carries_the_criteria(self, client, scored_round, member):
        page = _page(client, member, "ai-analysis").content.decode()
        assert 'data-testid="criteria"' in page

    @pytest.mark.parametrize("params", [{}, {"version": "v1"}, {"compare": "v1"}])
    def test_ai_analysis_shows_the_current_version_alone(self, client, scored_round, scored, member, ace, params):
        from connect_labs.solicitations.data_access import SolicitationsDataAccess

        da = SolicitationsDataAccess(user=ace)
        da.set_round_criteria("battery-2026", CRITERIA, "v2 of the v1 criteria.")
        da.set_round_observations("battery-2026", "v2", "Cost did not separate anyone.", "v1")
        response = _page(client, member, "ai-analysis", **params)
        page = response.content.decode()
        assert response.context["shown_version"] == "v2" and response.context["comparison"] is None
        for gone in ("comparison", "no-comparison", "compare-picker", "versions", "basis", "earlier-version"):
            assert f'data-testid="{gone}"' not in page
        assert "version 1" not in page.lower() and "v1 criteria" not in page
        assert response.context["progress"]["next_version"] == 3
        assert "no mention of earlier versions" in response.context["observe_ask"]
        assert "compare" not in response.context["revise_ask"]
        assert "Cost did not separate anyone." not in page, "written against v1: withheld"
        # The one AI review is still on v1, and the page says so.
        assert response.context["summary"]["stale"] == 1 and 'data-testid="analysis-stale"' in page

    def test_observations_written_on_their_own_are_shown(self, client, scored_round, scored, member, ace):
        from connect_labs.solicitations.data_access import SolicitationsDataAccess

        SolicitationsDataAccess(user=ace).set_round_observations("battery-2026", "v1", "Reach decides.")
        page = _page(client, member, "ai-analysis").content.decode()
        assert "Reach decides." in page and 'data-testid="analysis-stale"' not in page

    def test_the_analysis_status_line_compares_with_nothing(self, scored_round):
        scored_round.rubric_version, scored_round.evaluation_criteria = "v2", CRITERIA
        ctx = {"round": scored_round, "progress": {"ai_on_current": 2, "applicants": 3}, "previous_version": None}
        assert review_steps._ai_analysis_status(ctx) == "2 of 3 on version 2"

    def test_a_bare_review_opens_on_credible(self, client, scored_round, member):
        client.force_login(member)
        response = client.get(reverse("marketplace:round_review", args=["battery-2026"]))
        assert response.url.endswith("/review/credible/")

    def test_lists_follow_up_applicants_and_filters_by_country(self, client, scored_round, member, monkeypatch):
        monkeypatch.setattr(
            credibility,
            "read_text",
            _stub(
                {"flw": 4, "plan": 4, "original": 3},
                props=[{"key": "women_led", "quote": "one supervisor to ten"}],
            ),
        )
        credibility.run(member, scored_round)
        page = _page(client, member, "credible")
        assert [a["name"] for a in page.context["credible_rows"]] == ["Fenwick Trust"]
        assert page.context["distinctive"]["rows"][0]["count"] == 1
        body = page.content.decode()
        assert "Distinctive properties" in body and "Women-led" in body
        assert body.index('data-testid="distinctive"') < body.index('data-testid="credible-applicants"')
        assert not _page(client, member, "credible", country="Nowhere").context["credible_rows"]

    def test_headings_sort_and_keep_the_filters(self, client, scored_round, member):
        page = _page(client, member, "credible", short="quality", sort="capability")
        body = page.content.decode()
        assert 'name="short"' in body and '<select name="sort"' not in body
        sorts = page.context["credible_sorts"]
        assert {k: s["dir"] for k, s in sorts.items()} == {"name": "", "capability": "desc", "quality": ""}
        assert sorts["capability"]["href"] == "?short=quality&sort=capability&dir=asc#credible-applicants"
        assert sorts["name"]["href"] == "?short=quality&sort=name&dir=asc#credible-applicants"
        # Filtering again keeps the sort, and the export follows both.
        assert '<input type="hidden" name="sort" value="capability">' in body
        assert page.context["credible_export_url"].endswith("?short=quality&sort=capability")
        assert "using the filters and sort order you've applied" in body

    def test_a_sort_alone_is_not_a_filter(self, client, scored_round, member):
        page = _page(client, member, "credible", sort="name", dir="desc")
        assert page.context["credible_filtered"] is False

    def test_the_export_takes_the_filtered_rows(self, client, scored_round, member, monkeypatch):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 4, "plan": 4, "original": 3}))
        credibility.run(member, scored_round)
        client.force_login(member)
        url = reverse("marketplace:round_credible_export", args=["battery-2026"])
        book = openpyxl.load_workbook(io.BytesIO(client.get(url, {"credible": "yes"}).content))
        rows = list(book.active.iter_rows(values_only=True))
        assert rows[3][:7] == (
            "Organisation",
            "Country",
            "Follow-up forms",
            "Counts for",
            "Credible",
            "Capability",
            "Quality",
        )
        assert rows[4][0] == "Fenwick Trust" and rows[4][4] == "Yes"
        none = openpyxl.load_workbook(io.BytesIO(client.get(url, {"credible": "no"}).content))
        assert len(list(none.active.iter_rows(values_only=True))) == 4

    def test_nobody_else_sees_it_or_exports_it(self, client, scored_round, outsider):
        assert _page(client, outsider, "credible").status_code == 404
        client.force_login(outsider)
        assert client.get(reverse("marketplace:round_credible_export", args=["battery-2026"])).status_code == 404

    def test_a_round_without_scores_keeps_its_four_steps(self, client, round_, member):
        assert review_steps.steps_for(round_) is review_steps.STEPS
        assert _page(client, member, "credible").status_code == 404


@pytest.mark.parametrize(
    "asked,order",
    [
        ({}, "bcad"),
        ({"sort": "nonsense", "dir": "sideways"}, "bcad"),
        ({"sort": "quality", "dir": "asc"}, "acbd"),
        ({"sort": "capability"}, "acbd"),
        ({"sort": "capability", "dir": "asc"}, "bcad"),
        ({"sort": "name"}, "abcd"),
        ({"sort": "name", "dir": "desc"}, "dcba"),
    ],
)
def test_the_table_sorts_both_ways_with_the_unscored_last(asked, order):
    scores = {"d": (None, None), "a": (4.8, 2.0), "b": (2.0, 4.9), "c": (3.0, 4.0)}
    applicants = [
        {"name": n, "credibility": {"eligible": True, "capability": cap, "quality": qual}}
        for n, (cap, qual) in scores.items()
    ]
    rows = credibility.table(applicants, credibility.filters_from(asked), lambda a: [])
    assert "".join(a["name"] for a in rows) == order


def test_the_export_never_writes_a_formula(scored_round):
    rubric = credibility.normalise(RUBRIC)
    blank = {"scored": False, "parts": [], "capability": None, "quality": None, "properties": [], "scored_at": None}
    row = {"name": "=HYPERLINK(1)", "home_country": "", "followups": [], "credibility": blank, "response": None}
    book = openpyxl.load_workbook(
        io.BytesIO(credibility.workbook(scored_round, rubric, [row], [], lambda a: [], lambda a: ""))
    )
    cell = book.active.cell(row=5, column=1)
    assert cell.value == "=HYPERLINK(1)" and cell.data_type == "s"


class TestTheReadTool:
    def test_reads_scores_and_parts(self, scored_round, member, monkeypatch):
        monkeypatch.setattr(credibility, "read_text", _stub({"flw": 4, "plan": 4, "original": 3}))
        credibility.run(member, scored_round)
        got = tools.marketplace_round_credibility(member, slug="battery-2026", parts=True, credible="yes")
        assert got["summary"]["credible"] == 1
        assert got["applicants"][0]["organization"] == "Fenwick Trust"
        assert {p["id"] for p in got["applicants"][0]["parts"]} == {"flw", "supplies", "plan", "original"}
