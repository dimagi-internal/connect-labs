"""An agent's labs AWS session works only from canopy's own cloud runners.

Each labs agent role (labs-read, labs-readwrite, labs-config) denies every call made with a
`canopy-agent-*` session from an address that is not a runner's (`RunnerEgressIps`: the runner
network's NAT address and each single runner's fixed address, canopy-web runner/ec2), unless it
came through the runner network's S3 endpoint (`aws:SourceVpc`) or an AWS service made it on the
session's behalf. Pinned, because a laxer condition would quietly let leaked keys work anywhere.
The rule is off until the addresses are set, so deploying it first changes nothing.
"""

from pathlib import Path

import yaml

INFRA = Path(__file__).resolve().parents[3] / "infra"
ROLES = {
    "labs-agent-readwrite.yml": "ReadWriteDenyPolicy",
    "labs-agent-config.yml": "ConfigDenyPolicy",
    "labs-observe-readonly.yml": "ObserveDenyPolicy",
}


class _CfnLoader(yaml.SafeLoader):
    """Keeps a short-form intrinsic as {name: argument}."""


def _intrinsic(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {suffix: value}


_CfnLoader.add_multi_constructor("!", _intrinsic)


def _doc(name):
    return yaml.load((INFRA / name).read_text(), Loader=_CfnLoader)


def test_each_role_refuses_an_agent_session_used_away_from_the_runners():
    for template, deny in ROLES.items():
        t = _doc(template)
        statements = t["Resources"][deny]["Properties"]["PolicyDocument"]["Statement"]
        gated = [s["If"] for s in statements if isinstance(s, dict) and "If" in s]
        assert len(gated) == 1, template
        condition, statement, otherwise = gated[0]
        assert condition == "LimitAgentsToRunners" and otherwise == {"Ref": "AWS::NoValue"}
        assert statement["Effect"] == "Deny" and statement["Action"] == "*" and statement["Resource"] == "*"
        assert statement["Condition"] == {
            "StringLike": {"aws:SourceIdentity": "canopy-agent-*"},
            "NotIpAddress": {"aws:SourceIp": {"Ref": "RunnerEgressIps"}},
            "StringNotEqualsIfExists": {
                "aws:SourceVpc": {"If": ["HasRunnerVpc", {"Ref": "RunnerVpcId"}, "no-runner-vpc"]}
            },
            "BoolIfExists": {"aws:ViaAWSService": "false"},
        }, template


def test_the_rule_is_off_until_the_runner_addresses_are_set():
    for template in ROLES:
        t = _doc(template)
        assert t["Parameters"]["RunnerEgressIps"]["Type"] == "CommaDelimitedList"
        assert t["Parameters"]["RunnerEgressIps"]["Default"] == ""
        assert t["Parameters"]["RunnerVpcId"]["Default"] == ""
        assert t["Conditions"]["LimitAgentsToRunners"] == {
            "Not": [{"Equals": [{"Join": ["", {"Ref": "RunnerEgressIps"}]}, ""]}]
        }
