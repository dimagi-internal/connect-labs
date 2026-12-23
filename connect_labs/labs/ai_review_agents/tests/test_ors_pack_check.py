"""
Tests for ORSPackCheckAgent -- stubs `calls.run`, so these cover what is asked and how the answer is read
(match/no_match/error mapping, code-fence stripping, missing-image validation).
"""

from unittest.mock import patch

import pytest

from connect_labs.labs.ai_review_agents.agents.ors_pack_check import ORSPackCheckAgent
from connect_labs.labs.ai_review_agents.types import ReviewContext


@pytest.fixture
def says():
    """What the model answers: set `says.return_value`."""
    with patch("connect_labs.ai.calls.run") as run:
        yield run


class TestORSPackCheckAgent:
    def test_agent_registers_with_expected_id(self):
        agent = ORSPackCheckAgent()
        assert agent.agent_id == "ors_pack_check"
        assert agent.requires_reading is False

    def test_missing_image_errors_without_calling_api(self, says):
        agent = ORSPackCheckAgent()
        context = ReviewContext(images={})
        result = agent.review(context)
        assert result.status.value == "error"
        assert "Missing photo" in result.errors[0]
        says.assert_not_called()

    def test_match_true_returns_passed_with_numeric_confidence(self, says):
        says.return_value = '{"match": true, "confidence_percent": 88, "reason": "Clearly the ORASURE Kit box"}'

        agent = ORSPackCheckAgent()
        result = agent.review(ReviewContext(images={"photo": b"fake-jpeg-bytes"}))

        assert result.passed
        assert result.confidence == 0.88
        assert result.details["confidence_percent"] == 88
        assert "88%" in result.details["pass_label"]
        assert "please confirm" in result.details["pass_label"]
        assert result.details["reason"] == "Clearly the ORASURE Kit box"

    def test_match_false_returns_failed_with_soft_suggestion_badge(self, says):
        says.return_value = (
            '{"match": false, "confidence_percent": 72, "reason": "Different branded product (CHASTEE)"}'
        )

        agent = ORSPackCheckAgent()
        result = agent.review(ReviewContext(images={"photo": b"fake-jpeg-bytes"}))

        assert result.failed
        assert result.confidence == 0.72
        assert "72%" in result.details["badge_label"]
        assert "please confirm" in result.details["badge_label"]

    def test_strips_markdown_code_fence_before_parsing(self, says):
        says.return_value = '```json\n{"match": true, "confidence_percent": 55, "reason": "ok"}\n```'

        agent = ORSPackCheckAgent()
        result = agent.review(ReviewContext(images={"photo": b"fake-jpeg-bytes"}))

        assert result.passed

    def test_malformed_json_returns_error(self, says):
        says.return_value = "not json at all"

        agent = ORSPackCheckAgent()
        result = agent.review(ReviewContext(images={"photo": b"fake-jpeg-bytes"}))

        assert result.status.value == "error"

    def test_sends_image_and_rules_in_message_content(self, says):
        says.return_value = '{"match": true, "confidence_percent": 90, "reason": "ok"}'

        agent = ORSPackCheckAgent()
        agent.review(ReviewContext(images={"photo": b"fake-jpeg-bytes"}))

        (use, rules), kwargs = says.call_args
        assert use == "ors_pack_check" and "ORASURE" in rules
        assert kwargs == {"image": b"fake-jpeg-bytes"}
