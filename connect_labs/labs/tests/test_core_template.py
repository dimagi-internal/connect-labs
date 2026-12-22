"""Static checks on infra/labs-core.yml (the load balancer, Postgres, Redis, cluster).

The stack adopted the hand-built labs core by IMPORT on 2026-12-09. These pin the
properties that make an edit to it safe, which CloudFormation only enforces (or
silently violates) at apply time:

- every resource is Retain: deleting the stack must never delete the database,
  the cache or the load balancer;
- the hardening switched on 2026-12-09 stays on: post-quantum TLS on :443,
  deletion protection on the ALB and RDS, invalid-header dropping;
- the HTTP listener only ever redirects to HTTPS.
"""

from pathlib import Path

import yaml

TEMPLATE_PATH = Path(__file__).resolve().parents[3] / "infra" / "labs-core.yml"


class _CfnLoader(yaml.SafeLoader):
    """SafeLoader that tolerates CloudFormation's short-form intrinsics (!Ref, !Sub, ...)."""


_CfnLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _resources():
    return yaml.load(TEMPLATE_PATH.read_text(), Loader=_CfnLoader)["Resources"]


def test_every_resource_is_retained():
    resources = _resources()
    assert resources
    for logical_id, resource in resources.items():
        assert resource.get("DeletionPolicy") == "Retain", logical_id
        assert resource.get("UpdateReplacePolicy") == "Retain", logical_id


def test_https_listener_keeps_post_quantum_tls():
    policy = _resources()["HttpsListener"]["Properties"]["SslPolicy"]
    assert "-PQ-" in policy, policy


def test_http_listener_only_redirects_to_https():
    action = _resources()["HttpListener"]["Properties"]["DefaultActions"][0]
    assert action["Type"] == "redirect"
    assert action["RedirectConfig"]["Protocol"] == "HTTPS"


def test_deletion_protection_and_header_hygiene_stay_on():
    resources = _resources()
    attrs = {a["Key"]: a["Value"] for a in resources["LoadBalancer"]["Properties"]["LoadBalancerAttributes"]}
    assert attrs["deletion_protection.enabled"] == "true"
    assert attrs["routing.http.drop_invalid_header_fields.enabled"] == "true"
    assert resources["Database"]["Properties"]["DeletionProtection"] is True
    assert resources["Database"]["Properties"]["PubliclyAccessible"] is False


def test_database_stays_encrypted():
    """Encrypted 2026-12-22 by blue/green. Flipping it back would REPLACE the instance."""
    props = _resources()["Database"]["Properties"]
    assert props["StorageEncrypted"] is True
    assert "KmsKeyId" in props


def test_data_stores_only_admit_the_task_security_group():
    resources = _resources()
    for sg in ("DatabaseSecurityGroup", "RedisSecurityGroup"):
        for rule in resources[sg]["Properties"]["SecurityGroupIngress"]:
            assert "CidrIp" not in rule, (sg, rule)
