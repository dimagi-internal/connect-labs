"""Static checks on the labs cost guardrails (infra/README.md, "Cost guardrails").

Pinned because each line is what keeps a compromised system from running up the bill
unnoticed: labs-readwrite's cost deny (labs-agent-readwrite.yml) and the budgets and
anomaly monitor (labs-cost-guardrails.yml).
"""

import json
import re
from pathlib import Path

import yaml

INFRA = Path(__file__).resolve().parents[3] / "infra"


class _CfnLoader(yaml.SafeLoader):
    """Keeps a short-form intrinsic's argument (`!Sub 'x'` -> 'x', `!Ref X` -> 'X')."""


def _intrinsic(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


_CfnLoader.add_multi_constructor("!", _intrinsic)


def _doc(name):
    return yaml.load((INFRA / name).read_text(), Loader=_CfnLoader)


def _cost_deny():
    resources = _doc("labs-agent-readwrite.yml")["Resources"]
    return resources, resources["ReadWriteCostDenyPolicy"]["Properties"]


def _statements():
    _, props = _cost_deny()
    return {s["Sid"]: s for s in props["PolicyDocument"]["Statement"]}


def _actions(statement):
    a = statement.get("Action", [])
    return [a] if isinstance(a, str) else a


def test_cost_deny_is_attached_and_protected_by_its_name():
    resources, props = _cost_deny()
    assert "ReadWriteCostDenyPolicy" in resources["ReadWriteRole"]["Properties"]["ManagedPolicyArns"]
    # labs-jj-agent-readwrite-cost-deny matches NoChangingAccessRoles' policy/labs-jj-agent-*.
    assert props["ManagedPolicyName"] == "${RoleName}-cost-deny"
    assert all(s["Effect"] == "Deny" for s in props["PolicyDocument"]["Statement"])


def test_cost_deny_fits_a_managed_policy():
    _, props = _cost_deny()
    # IAM counts the document without whitespace; leave room for !Sub expansion.
    assert len(re.sub(r"\s", "", json.dumps(props["PolicyDocument"]))) < 5500


def test_one_region_only_and_global_services_still_work():
    region = _statements()["UsEast1Only"]
    assert region["Condition"] == {"StringNotEquals": {"aws:RequestedRegion": "AWS::Region"}}
    for global_service in ("iam:*", "sts:*", "route53:*", "cloudfront:*", "budgets:*", "ce:*", "support:*"):
        assert global_service in region["NotAction"], global_service
    # Regional services the apps use must NOT be exempt.
    for regional in ("ec2:*", "ecs:*", "rds:*", "s3:*", "bedrock:*", "lambda:*"):
        assert regional not in region["NotAction"], regional


def test_no_gpu_instances_by_launch_start_or_resize():
    st = _statements()
    launch = st["NoGpuOrSpecialtyInstances"]
    assert set(_actions(launch)) == {"ec2:RunInstances", "ec2:StartInstances"}
    families = launch["Condition"]["StringLike"]["ec2:InstanceType"]
    for family in ("p*", "g*", "inf*", "trn*", "dl*", "f*", "x*", "u-*", "hpc*", "mac*"):
        assert family in families, family
    # The families in use must still launch.
    for used in ("t3.medium", "m7i.2xlarge", "m8i.xlarge", "c8i.large", "r8i.large"):
        assert not any(re.fullmatch(f.replace("*", ".*"), used) for f in families), used
    resize = st["NoResizingToGpuOrSpecialty"]
    assert _actions(resize) == ["ec2:ModifyInstanceAttribute"]
    assert resize["Condition"]["StringLike"]["ec2:Attribute/InstanceType"] == families


def test_bedrock_only_for_embeddings():
    st = _statements()
    invoke = st["BedrockEmbeddingsOnly"]
    assert _actions(invoke) == ["bedrock:InvokeModel*"]
    assert all("embed-*" in r for r in invoke["NotResource"])
    assert "bedrock:CreateProvisionedModelThroughput" in _actions(st["NoBedrockJobsOrCapacity"])


def test_no_commitments_quota_raises_or_silenced_alarms():
    st = _statements()
    commitments = _actions(st["NoLongTermCommitments"])
    for action in (
        "savingsplans:CreateSavingsPlan",
        "ec2:PurchaseReservedInstancesOffering",
        "rds:PurchaseReservedDBInstancesOffering",
        "aws-marketplace:Subscribe",
        "shield:CreateSubscription",
        "route53domains:RegisterDomain",
    ):
        assert action in commitments, action
    assert "servicequotas:RequestServiceQuotaIncrease" in _actions(st["NoQuotaRaises"])
    alarms = _actions(st["NoSilencingCostAlerts"])
    assert "budgets:ModifyBudget" in alarms and "ce:DeleteAnomalyMonitor" in alarms
    stack = st["CostGuardrailStackUntouchable"]
    assert "cloudformation:DeleteStack" in _actions(stack)
    assert "stack/labs-jj-cost-guardrails/" in stack["Resource"]


def test_guardrail_stack_alerts_monthly_daily_and_on_anomalies():
    resources = _doc("labs-cost-guardrails.yml")["Resources"]
    monthly = resources["MonthlyBudget"]["Properties"]
    assert monthly["Budget"]["TimeUnit"] == "MONTHLY"
    kinds = {
        (n["Notification"]["NotificationType"], n["Notification"]["Threshold"])
        for n in monthly["NotificationsWithSubscribers"]
    }
    assert kinds == {("ACTUAL", 80), ("ACTUAL", 100), ("FORECASTED", 100)}
    assert resources["DailyBudget"]["Properties"]["Budget"]["TimeUnit"] == "DAILY"
    assert {resources[b]["Properties"]["Budget"]["BudgetName"] for b in ("MonthlyBudget", "DailyBudget")} == {
        "labs-jj-monthly-cost",
        "labs-jj-daily-cost",
    }
    assert resources["ServiceAnomalyMonitor"]["Properties"]["MonitorDimension"] == "SERVICE"
    sub = resources["AnomalyEmail"]["Properties"]
    assert sub["Subscribers"] == [{"Type": "EMAIL", "Address": "AlertEmail"}]
    assert "ANOMALY_TOTAL_IMPACT_ABSOLUTE" in sub["ThresholdExpression"]
    # Every alert goes to the one parameter, never a hard-coded address.
    text = (INFRA / "labs-cost-guardrails.yml").read_text()
    assert not re.search(r"Address:\s*[^!{]*@", text)
