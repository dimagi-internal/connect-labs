"""Static checks on infra/labs-redis-tls.yml (runbook: infra/redis-tls-migration.md).

The point of the stack is the three encryption/auth properties; a template that loses one
still deploys cleanly, so they are pinned here.
"""

from pathlib import Path

import yaml

TEMPLATE_PATH = Path(__file__).resolve().parents[3] / "infra" / "labs-redis-tls.yml"


class _CfnLoader(yaml.SafeLoader):
    """SafeLoader that tolerates CloudFormation's short-form intrinsics (!Ref, !Sub, ...)."""


_CfnLoader.add_multi_constructor("!", lambda loader, suffix, node: f"!{suffix}")


def _resources():
    return yaml.load(TEMPLATE_PATH.read_text(), Loader=_CfnLoader)["Resources"]


def test_group_is_encrypted_both_ways_and_requires_auth():
    props = _resources()["ReplicationGroup"]["Properties"]
    assert props["TransitEncryptionEnabled"] is True
    assert props["TransitEncryptionMode"] == "required"
    assert props["AtRestEncryptionEnabled"] is True
    assert props["AuthToken"]  # resolved from the generated secret, never a literal


def test_token_is_generated_under_the_execution_roles_secret_prefix():
    secret = _resources()["AuthToken"]["Properties"]
    # The shared task execution role reads labs-jj-* secrets; another name would need IAM.
    assert secret["Name"].startswith("labs-jj-")
    assert "SecretString" not in secret
    assert secret["GenerateSecretString"]["ExcludePunctuation"] is True


def test_every_resource_is_retained():
    for logical_id, resource in _resources().items():
        assert resource.get("DeletionPolicy") == "Retain", logical_id
