"""Static checks on canopy's sealed role keys (infra/canopy-sealed-keys.yml) and the roles that trust them.

Each labs agent role is reached by its own IAM user, whose access key canopy-web stores only
sealed in a person's browser (canopy-web apps/agents/aws_sealed.py). Pinned, because a wider
user would turn a key canopy-web carries into one it could misuse:

- each user may assume exactly its one role, and only with a `canopy-agent-*` SourceIdentity;
- no access key is made in the stack (an output would hold the secret);
- each role's trust names its own user, in both the assume and the tag statements;
- labs-readwrite cannot change or re-key the users;
- the write roles do not trust canopy-web's own task role, and labs-readwrite cannot reach the
  canopy runner fleet.
"""

from pathlib import Path

import yaml

INFRA = Path(__file__).resolve().parents[3] / "infra"
USERS = {
    "LabsReadUser": ("canopy-sealed-labs-read", "labs-jj-observe-readonly", "labs-observe-readonly.yml"),
    "LabsReadWriteUser": ("canopy-sealed-labs-readwrite", "labs-jj-agent-readwrite", "labs-agent-readwrite.yml"),
    "LabsConfigUser": ("canopy-sealed-labs-config", "labs-jj-agent-config", "labs-agent-config.yml"),
}


class _CfnLoader(yaml.SafeLoader):
    """Keeps a short-form intrinsic's argument (`!Sub 'x'` -> 'x', `!If [c, a, b]` -> [c, a, b])."""


def _intrinsic(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


_CfnLoader.add_multi_constructor("!", _intrinsic)


def _doc(name):
    return yaml.load((INFRA / name).read_text(), Loader=_CfnLoader)


def _flat(value):
    if isinstance(value, list):
        for v in value:
            yield from _flat(v)
    elif isinstance(value, str):
        yield value


def test_each_user_may_only_assume_its_one_role_as_an_agent():
    resources = _doc("canopy-sealed-keys.yml")["Resources"]
    assert {k for k, v in resources.items() if v["Type"] == "AWS::IAM::AccessKey"} == set()
    for logical, (user, role, _) in USERS.items():
        props = resources[logical]["Properties"]
        assert props["UserName"] == user and props["Path"] == "/canopy-sealed/"
        assert "LoginProfile" not in props and "ManagedPolicyArns" not in props
        statements = [s for p in props["Policies"] for s in p["PolicyDocument"]["Statement"]]
        actions = {a for s in statements for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])}
        assert actions == {"sts:AssumeRole", "sts:SetSourceIdentity", "sts:TagSession"}
        for s in statements:
            assert s["Effect"] == "Allow" and s["Resource"].endswith(f":role/{role}")
            if "sts:AssumeRole" in s["Action"]:
                assert s["Condition"] == {"StringLike": {"sts:SourceIdentity": "canopy-agent-*"}}


def test_each_role_trusts_its_own_user():
    for user, role, template in USERS.values():
        roles = [
            r
            for r in _doc(template)["Resources"].values()
            if r["Type"] == "AWS::IAM::Role"
            and "AssumeRolePolicyDocument" in r["Properties"]
            and r["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]["Principal"].get("AWS")
        ]
        assert len(roles) == 1, template
        statements = roles[0]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
        want = f"arn:${{AWS::Partition}}:iam::${{AWS::AccountId}}:user/canopy-sealed/{user}"
        for s in statements:
            assert want in _flat(s["Condition"]["ArnLike"]["aws:PrincipalArn"]), (template, s.get("Sid"))


def test_readwrite_cannot_change_the_sealed_users():
    deny = _doc("labs-agent-readwrite.yml")["Resources"]["ReadWriteDenyPolicy"]["Properties"]["PolicyDocument"]
    access = next(s for s in deny["Statement"] if s["Sid"] == "NoChangingAccessRoles")
    assert "arn:${AWS::Partition}:iam::${AWS::AccountId}:user/canopy-sealed/*" in access["Resource"]
    assert "iam:Get*" in access["NotAction"]


SSO_ROLES = "arn:${AWS::Partition}:iam::${AWS::AccountId}:role/aws-reserved/sso.amazonaws.com"


def _trust(template):
    role = next(
        r
        for r in _doc(template)["Resources"].values()
        if r["Type"] == "AWS::IAM::Role"
        and r["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]["Principal"].get("AWS")
    )
    return role["Properties"]["AssumeRolePolicyDocument"]["Statement"]


def test_write_roles_do_not_trust_canopy_web_itself():
    """labs-readwrite and labs-config reach an agent only through a passkey-approved sealed grant:
    canopy-web's own task role is not trusted, and only Identity Center administrators may chain in."""
    for template in ("labs-agent-readwrite.yml", "labs-agent-config.yml"):
        for s in _trust(template):
            principals = list(_flat(s["Condition"]["ArnLike"]["aws:PrincipalArn"]))
            assert not any("BrokerRoleName" in p or "canopy-web-task-role" in p for p in principals), template
            sso = [p for p in principals if "sso.amazonaws.com" in p]
            assert sso == [f"{SSO_ROLES}/${{SsoRoleNamePattern}}"]
        params = _doc(template)["Parameters"]
        assert params["SsoRoleNamePattern"]["Default"] == "AWSReservedSSO_AdministratorAccess_*"


def test_readwrite_cannot_reach_the_runner_fleet():
    resources = _doc("labs-agent-readwrite.yml")["Resources"]
    assert "ReadWriteFleetDenyPolicy" in resources["ReadWriteRole"]["Properties"]["ManagedPolicyArns"]
    statements = {
        s["Sid"]: s for s in resources["ReadWriteFleetDenyPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    }
    assert all(s["Effect"] == "Deny" for s in statements.values())
    for sid in ("NoShellOrChangeOnRunnerBoxesByName", "NoShellOrChangeOnRunnerBoxesByGroup"):
        assert {"ssm:SendCommand", "ssm:StartSession", "ec2:ModifyInstanceAttribute"} <= set(statements[sid]["Action"])
    assert statements["NoShellOrChangeOnRunnerBoxesByName"]["Condition"]["StringLike"]["aws:ResourceTag/Name"] == [
        "canopy-fleet-*",
        "canopy-cloud-runner*",
    ]
    assert "iam:PassRole" not in statements["NoPassingOrChangingRunnerRoles"]["NotAction"]
    assert statements["NoTouchingRunnerEcdhKeys"]["Action"] == "kms:*"
    assert statements["NoTouchingRunnerEcdhKeys"]["Condition"] == {
        "ForAnyValue:StringLike": {"kms:ResourceAliases": "alias/canopy-runner-ecdh/*"}
    }
    assert {"secretsmanager:PutSecretValue", "secretsmanager:GetSecretValue"} <= set(
        statements["NoRunnerSecrets"]["Action"]
    )
    assert statements["NoRunnerSecrets"]["Resource"].endswith(":secret:canopy/cloud-runner/*")


def test_canopy_web_itself_is_not_trusted_by_any_agent_role():
    """canopy-web carries the roles' keys only sealed; its own task role assumes none of them."""
    for _user, _role, template in USERS.values():
        doc = _doc(template)
        default = doc.get("Parameters", {}).get("BrokerRoleName", {}).get("Default", "")
        statements = [
            r["Properties"]["AssumeRolePolicyDocument"]["Statement"]
            for r in doc["Resources"].values()
            if r["Type"] == "AWS::IAM::Role" and "AssumeRolePolicyDocument" in r["Properties"]
        ]
        principals = " ".join(str(s.get("Condition", {})) for group in statements for s in group)
        assert "canopy-web-task-role" not in principals, template
        if "${BrokerRoleName}" in principals:  # only behind an empty-by-default parameter
            assert default == "", template
