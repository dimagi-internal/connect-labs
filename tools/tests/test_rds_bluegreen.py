"""rds_bluegreen's verdicts decide whether a production database switchover may start.

Each refusal here maps to a way the switchover goes wrong silently: a green copy that is
not actually encrypted (the whole point), storage still lazy-loading from S3 (the first
minutes after cutover crawl), replica lag that eats the timeout, or an AWS managed key
whose snapshots can never move to a tenant's own account.
"""

import importlib.util
import json
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "rds_bluegreen.py"
_spec = importlib.util.spec_from_file_location("rds_bluegreen", _SRC)
bg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bg)

ARN = "arn:aws:rds:us-east-1:1:db:labs-jj-postgres"
GREEN_ARN = "arn:aws:rds:us-east-1:1:db:labs-jj-postgres-green-abc"


def instance(**over):
    base = {
        "DBInstanceIdentifier": "labs-jj-postgres",
        "DBInstanceArn": ARN,
        "DBInstanceStatus": "available",
        "EngineVersion": "18.6",
        "BackupRetentionPeriod": 7,
        "MasterUserSecret": None,
        "DBParameterGroups": [{"DBParameterGroupName": "default.postgres18", "ParameterApplyStatus": "in-sync"}],
    }
    return {**base, **over}


CMK = {"KeyId": "k", "KeyState": "Enabled", "KeyManager": "CUSTOMER"}
PG18 = {"DBParameterGroupFamily": "postgres18"}


def test_a_healthy_instance_is_clear():
    assert bg.preflight_findings(instance(), [], CMK, PG18, 20 * 1024**3) == []


def test_secrets_manager_password_and_no_backups_block():
    got = bg.preflight_findings(
        instance(MasterUserSecret={"SecretArn": "x"}, BackupRetentionPeriod=0), [], None, None, None
    )
    assert any("Secrets Manager" in g for g in got)
    assert any("automated backups" in g for g in got)


def test_a_pending_reboot_parameter_group_blocks():
    inst = instance(DBParameterGroups=[{"DBParameterGroupName": "x", "ParameterApplyStatus": "pending-reboot"}])
    assert any("pending-reboot" in g for g in bg.preflight_findings(inst, [], None, None, None))


def test_an_existing_deployment_blocks_but_a_completed_one_does_not():
    live = [{"Source": ARN, "Status": "AVAILABLE", "BlueGreenDeploymentIdentifier": "bgd-1"}]
    done = [{"Source": ARN, "Status": "SWITCHOVER_COMPLETED", "BlueGreenDeploymentIdentifier": "bgd-0"}]
    assert any("bgd-1" in g for g in bg.preflight_findings(instance(), live, None, None, None))
    assert bg.preflight_findings(instance(), done, None, None, None) == []


def test_an_aws_managed_key_is_refused():
    got = bg.preflight_findings(instance(), [], {**CMK, "KeyManager": "AWS"}, None, None)
    assert any("never be shared" in g for g in got)


def test_a_parameter_group_for_another_major_is_refused():
    got = bg.preflight_findings(instance(), [], None, {"DBParameterGroupFamily": "postgres17"}, None)
    assert any("does not match engine" in g for g in got)


def test_low_free_storage_blocks():
    assert any("GiB free" in g for g in bg.preflight_findings(instance(), [], None, None, 2 * 1024**3))


def test_create_args_carry_the_key_per_source_and_no_engine_version():
    args = bg.create_args(ARN, "n", "arn:kms:key", "labs-jj-postgres18")
    assert "--target-engine-version" not in args  # same major keeps physical replication
    cfg = json.loads(args[args.index("--target-resource-configurations") + 1])
    assert cfg == [{"SourceArn": ARN, "TargetKmsKeyId": "arn:kms:key"}]
    assert args[args.index("--target-db-parameter-group-name") + 1] == "labs-jj-postgres18"


def deployment(**over):
    base = {
        "Status": "AVAILABLE",
        "Tasks": [{"Name": "CREATING_READ_REPLICA_OF_SOURCE", "Status": "COMPLETED"}],
        "SwitchoverDetails": [{"SourceMember": ARN, "TargetMember": GREEN_ARN, "Status": "AVAILABLE"}],
    }
    return {**base, **over}


GREEN = {"DBInstanceStatus": "available", "StorageEncrypted": True, "StorageOperationStatus": "Complete"}


def test_ready_when_everything_lines_up():
    assert bg.readiness(deployment(), GREEN, 0.0) == []


def test_an_unencrypted_green_is_never_ready():
    assert any("NOT encrypted" in g for g in bg.readiness(deployment(), {**GREEN, "StorageEncrypted": False}, 0.0))


def test_storage_still_initializing_is_not_ready():
    green = {**GREEN, "StorageOperationStatus": "Initializing", "StorageOperationPercentProgress": 34}
    assert any("initialization Initializing 34%" in g for g in bg.readiness(deployment(), green, 0.0))


def test_lag_and_missing_lag_are_not_ready():
    assert any("lag 120s" in g for g in bg.readiness(deployment(), GREEN, 120.0))
    assert any("no ReplicaLag" in g for g in bg.readiness(deployment(), GREEN, None))


def test_a_provisioning_deployment_is_not_ready():
    dep = deployment(
        Status="PROVISIONING", Tasks=[{"Name": "CREATING_READ_REPLICA_OF_SOURCE", "Status": "IN_PROGRESS"}]
    )
    got = bg.readiness(dep, GREEN, 0.0)
    assert any("PROVISIONING" in g for g in got) and any("IN_PROGRESS" in g for g in got)


def test_after_flags_an_unencrypted_result_and_a_missing_old_instance():
    new = {
        "DBInstanceIdentifier": "labs-jj-postgres",
        "StorageEncrypted": False,
        "DBInstanceStatus": "available",
        "DeletionProtection": True,
        "BackupRetentionPeriod": 7,
    }
    got = bg.after_findings(new, None)
    assert any("NOT encrypted" in g for g in got)
    assert any("point-in-time" in g for g in got)
