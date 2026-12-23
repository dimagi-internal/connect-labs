"""Tests for the new funder dashboard features: forecast, filters, AI report, PDF export.

Tests the Python-side components. JS-side (funder-charts.js) functions are tested
via E2E tests.
"""

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest


async def _drain(response):
    """Read a streaming body, whichever shape it is."""
    if hasattr(response.streaming_content, "__aiter__"):
        return b"".join([chunk async for chunk in response.streaming_content])
    return b"".join(response.streaming_content)


class TestSolicitationCrossLink:
    """Test the solicitation-to-fund cross-link (Feature #4)."""

    @pytest.mark.django_db
    def test_get_solicitations_by_fund_id(self):
        """Calls linked to a fund, as far as the viewer may see them (listed ones for anyone)."""
        from connect_labs.solicitations.data_access import SolicitationsDataAccess
        from connect_labs.solicitations.tests.factories import make_call, make_org

        org = make_org("fund-owner")
        linked = make_call(org, fund_id=42)
        make_call(org, fund_id=42, listed=False)
        make_call(org, fund_id=7)

        assert SolicitationsDataAccess().get_solicitations_by_fund_id(fund_id=42) == [linked]

    def test_portfolio_context_carries_a_solicitation_count_per_fund(self):
        """One entry per fund, keyed by pk — the template indexes by fund.pk."""
        from connect_labs.funder_dashboard.views import PortfolioDashboardView

        fund_a, fund_b = MagicMock(pk=1, status="active", program_ids=[]), MagicMock(
            pk=2, status="draft", program_ids=[]
        )
        sol_da = MagicMock()
        sol_da.get_solicitations_by_fund_id.side_effect = lambda pk: ["s"] * pk

        with (
            patch("connect_labs.funder_dashboard.views._get_data_access") as get_da,
            patch("connect_labs.solicitations.data_access.SolicitationsDataAccess", return_value=sol_da),
        ):
            get_da.return_value.get_funds.return_value = [fund_a, fund_b]
            view = PortfolioDashboardView()
            view.request = MagicMock()
            ctx = view.get_context_data()

        assert ctx["solicitation_counts"] == {1: 1, 2: 2}

    def test_portfolio_solicitation_counts_survive_a_failing_solicitations_backend(self):
        """Funds are public and must still render if solicitations are down —
        the count degrades to empty rather than taking the page with it."""
        from connect_labs.funder_dashboard.views import PortfolioDashboardView

        with (
            patch("connect_labs.funder_dashboard.views._get_data_access") as get_da,
            patch(
                "connect_labs.solicitations.data_access.SolicitationsDataAccess",
                side_effect=RuntimeError("solicitations down"),
            ),
        ):
            get_da.return_value.get_funds.return_value = [MagicMock(pk=1, status="active", program_ids=[])]
            view = PortfolioDashboardView()
            view.request = MagicMock()
            ctx = view.get_context_data()

        assert ctx["solicitation_counts"] == {}
        assert len(ctx["funds"]) == 1


def test_the_coach_is_told_to_coach_and_not_to_write_the_answers():
    from connect_labs.ai.prompts import APPLICATION_COACH

    assert "coach" in APPLICATION_COACH.lower()
    assert "never write" in APPLICATION_COACH.lower() or "never modify" in APPLICATION_COACH.lower()


class TestAIStreamView:
    """What the application form and the fund page stream their AI answers from."""

    def _post(self, rf, **body):
        from connect_labs.ai.views import AIStreamView

        request = rf.post("/ai/stream/", data=json.dumps(body), content_type="application/json")
        request.user = MagicMock(is_authenticated=True)
        return AIStreamView().post(request)

    @staticmethod
    def _events(response):
        body = asyncio.run(_drain(response)).decode()
        return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]

    @pytest.mark.parametrize("use", ["fund_report", "application_coach"])
    def test_an_answer_arrives_in_pieces_under_its_own_instructions(self, use, rf):
        from connect_labs.ai import views

        with patch.object(views.calls, "stream", return_value=iter(["one ", "two"])) as stream:
            events = self._events(self._post(rf, agent=use, prompt=" hello "))
        assert events == [
            {"event_type": "delta", "message": "one "},
            {"event_type": "delta", "message": "two"},
            {"event_type": "complete"},
        ]
        stream.assert_called_once_with(use, "hello", instructions=views.STREAMED[use])

    def test_a_failure_is_said_without_its_details(self, rf):
        from connect_labs.ai import views

        with patch.object(views.calls, "stream", side_effect=RuntimeError("inner detail")):
            [event] = self._events(self._post(rf, agent="fund_report", prompt="hello"))
        assert event["event_type"] == "error" and "inner detail" not in event["error"]

    @pytest.mark.parametrize(
        "body", [{"agent": "criteria", "prompt": "hi"}, {"agent": ["x"], "prompt": "hi"}, {"agent": "fund_report"}]
    )
    def test_anything_else_is_refused(self, rf, body):
        assert self._post(rf, **body).status_code == 400
