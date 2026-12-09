"""Static checks on infra/labs-github-oidc-watch.yml (the GitHub OIDC alarm).

Each check pins a way the alarm could deploy cleanly and still never fire.
"""

from pathlib import Path

import yaml

INFRA = Path(__file__).resolve().parents[3] / "infra"


class _CfnLoader(yaml.SafeLoader):
    """Keeps a short-form intrinsic's argument (`!Ref X` -> 'X')."""


def _intrinsic(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


_CfnLoader.add_multi_constructor("!", _intrinsic)


def _doc():
    return yaml.load((INFRA / "labs-github-oidc-watch.yml").read_text(), Loader=_CfnLoader)


RULES = ("UnexpectedSubjectRule", "RefusedAssumptionRule")


def test_rules_receive_read_only_events():
    # AssumeRoleWithWebIdentity is readOnly in CloudTrail; a plain ENABLED rule never sees it.
    for name in RULES:
        assert _doc()["Resources"][name]["Properties"]["State"] == "ENABLED_WITH_ALL_CLOUDTRAIL_MANAGEMENT_EVENTS"


def test_unexpected_subject_compares_against_the_parameter():
    detail = _doc()["Resources"]["UnexpectedSubjectRule"]["Properties"]["EventPattern"]["detail"]
    assert detail["eventName"] == ["AssumeRoleWithWebIdentity"]
    assert detail["userIdentity"]["userName"] == [{"anything-but": "ExpectedSubjects"}]


def test_expected_subjects_are_main_and_connect_labs_pr_ci_only():
    subjects = _doc()["Parameters"]["ExpectedSubjects"]["Default"].split(",")
    for s in subjects:
        assert s.endswith(":ref:refs/heads/main") or s == "repo:dimagi-internal/connect-labs:pull_request", s
    assert len(subjects) == 4


def test_topic_policy_keeps_owner_access_and_scopes_eventbridge_to_these_rules():
    statements = {
        s["Sid"]: s for s in _doc()["Resources"]["AlertTopicPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    }
    assert "sns:Publish" in statements["OwnerFullAccess"]["Action"]
    events = statements["GitHubOidcWatchRulesPublish"]
    assert events["Principal"] == {"Service": "events.amazonaws.com"}
    assert len(events["Condition"]["ArnEquals"]["aws:SourceArn"]) == len(RULES)
