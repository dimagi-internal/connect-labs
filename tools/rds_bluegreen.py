#!/usr/bin/env python3
"""Move a labs RDS Postgres instance onto new settings with an RDS blue/green deployment.

The first use is encryption at rest: labs-jj-postgres was created unencrypted, and RDS
cannot encrypt an instance in place. A blue/green deployment builds an encrypted copy
(`TargetKmsKeyId`), keeps it current by physical replication while the live instance
serves traffic, and at switchover renames it to `labs-jj-postgres` and takes over the
same endpoint. No app changes its DATABASE_URL, and `verify-full` TLS still matches the
hostname. The outage is the switchover itself: AWS cuts writes, waits for the copy to
catch up, renames, and reopens. If that takes longer than `--timeout` it rolls back and
changes nothing.

Same tool, later: instance class or storage changes, a major-version upgrade (which makes
RDS switch to logical replication and its DDL limits; read infra/rds-bluegreen.md first),
a KMS key change. The runbook is infra/rds-bluegreen.md.

  python3 tools/rds_bluegreen.py preflight                     # read-only, labs-observe
  python3 tools/rds_bluegreen.py create   --kms-key alias/labs-jj-rds \
                                          --parameter-group labs-jj-postgres18
  python3 tools/rds_bluegreen.py status                        # READY / NOT READY and why
  python3 tools/rds_bluegreen.py switchover --yes              # the outage; measured
  python3 tools/rds_bluegreen.py after                         # post-switchover checks

`create` and `switchover` change AWS and need an operator profile (`--profile
labs-readwrite`, or env RDS_BG_PROFILE). Everything else reads only. Each verdict is a
pure function over describe-* output, tested in tools/tests/test_rds_bluegreen.py.

Stdlib only; it shells out to the AWS CLI like tools/infra_drift.py.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

REGION = "us-east-1"
DEFAULT_SOURCE = "labs-jj-postgres"
READ_PROFILE = os.environ.get("RDS_BG_READ_PROFILE", "labs-observe")
WRITE_PROFILE = os.environ.get("RDS_BG_PROFILE", "labs-readwrite")

#: Seconds of green replica lag still READY. AWS's own guardrail scales with the timeout;
#: this is ours, so a switchover is never started into a lag that eats the window.
MAX_READY_LAG_SECONDS = 30
#: Free storage under which preflight refuses: the green copy and its catch-up need room,
#: and labs ran out of disk once (2026-09-08).
MIN_FREE_STORAGE_BYTES = 10 * 1024**3


# ---------------------------------------------------------------- pure verdicts (tested)


def preflight_findings(
    instance: dict,
    deployments: list[dict],
    key: dict | None,
    parameter_group: dict | None,
    free_storage_bytes: float | None,
) -> list[str]:
    """Every reason `create` must not run. Empty list = clear to create.

    `instance` is one DescribeDBInstances entry; `deployments` every existing blue/green
    deployment; `key` DescribeKey's KeyMetadata (None = not asked for); `parameter_group`
    the target group's DescribeDBParameterGroups entry (None = keep the blue's).
    """
    out: list[str] = []
    name = instance.get("DBInstanceIdentifier", "?")
    if instance.get("DBInstanceStatus") != "available":
        out.append(f"{name} is {instance.get('DBInstanceStatus')!r}, not 'available'")
    if not instance.get("BackupRetentionPeriod"):
        out.append("automated backups are off (blue/green requires them)")
    if instance.get("MasterUserSecret"):
        out.append("the master password is managed by Secrets Manager (blue/green does not support it)")
    if instance.get("ReadReplicaSourceDBInstanceIdentifier"):
        out.append(f"{name} is itself a read replica")
    for pg in instance.get("DBParameterGroups", []):
        if pg.get("ParameterApplyStatus") != "in-sync":
            out.append(f"parameter group {pg.get('DBParameterGroupName')} is {pg.get('ParameterApplyStatus')!r}")
    arn = instance.get("DBInstanceArn")
    for d in deployments:
        if d.get("Source") == arn and d.get("Status") not in ("SWITCHOVER_COMPLETED", "DELETING"):
            out.append(
                f"blue/green deployment {d.get('BlueGreenDeploymentIdentifier')} already exists ({d.get('Status')})"
            )
    if free_storage_bytes is not None and free_storage_bytes < MIN_FREE_STORAGE_BYTES:
        out.append(f"only {free_storage_bytes / 1024**3:.1f} GiB free storage")
    if key is not None:
        if key.get("KeyState") != "Enabled":
            out.append(f"KMS key {key.get('KeyId')} is {key.get('KeyState')!r}")
        if key.get("KeyManager") == "AWS":
            out.append("KMS key is AWS managed: its snapshots can never be shared with another account")
    if parameter_group is not None:
        family = parameter_group.get("DBParameterGroupFamily", "")
        major = instance.get("EngineVersion", "").split(".")[0]
        if family != f"postgres{major}":
            out.append(f"parameter group family {family!r} does not match engine {instance.get('EngineVersion')}")
    return out


def create_args(source_arn: str, name: str, kms_key_arn: str | None, parameter_group: str | None) -> list[str]:
    """The create-blue-green-deployment arguments. No engine version: same major = physical replication."""
    args = ["rds", "create-blue-green-deployment", "--blue-green-deployment-name", name, "--source", source_arn]
    if parameter_group:
        args += ["--target-db-parameter-group-name", parameter_group]
    if kms_key_arn:
        cfg = [{"SourceArn": source_arn, "TargetKmsKeyId": kms_key_arn}]
        args += ["--target-resource-configurations", json.dumps(cfg)]
    return args


def readiness(
    deployment: dict, green: dict | None, lag_seconds: float | None, want_encrypted: bool = True
) -> list[str]:
    """Every reason a switchover must not start now. Empty list = READY."""
    out: list[str] = []
    if deployment.get("Status") != "AVAILABLE":
        out.append(f"deployment is {deployment.get('Status')!r}, not 'AVAILABLE'")
    for task in deployment.get("Tasks", []):
        if task.get("Status") != "COMPLETED":
            out.append(f"task {task.get('Name')} is {task.get('Status')}")
    for d in deployment.get("SwitchoverDetails", []):
        if d.get("Status") not in ("AVAILABLE", "SWITCHOVER_COMPLETED"):
            out.append(f"switchover member {d.get('TargetMember', '?').split(':')[-1]} is {d.get('Status')}")
    if green is None:
        out.append("green instance not found")
        return out
    if green.get("DBInstanceStatus") != "available":
        out.append(f"green is {green.get('DBInstanceStatus')!r}")
    storage = green.get("StorageOperationStatus")
    if storage and storage.lower() not in ("complete", "completed"):
        pct = green.get("StorageOperationPercentProgress")
        out.append(f"green storage initialization {storage}{f' {pct}%' if pct is not None else ''}")
    if want_encrypted and not green.get("StorageEncrypted"):
        out.append("green storage is NOT encrypted")
    if lag_seconds is None:
        out.append("no ReplicaLag datapoint for green in the last 10 minutes")
    elif lag_seconds > MAX_READY_LAG_SECONDS:
        out.append(f"green replica lag {lag_seconds:.0f}s > {MAX_READY_LAG_SECONDS}s")
    return out


def after_findings(new: dict, old: dict | None, want_encrypted: bool = True) -> list[str]:
    """Post-switchover problems: the instance now serving the name, and the retired one."""
    out: list[str] = []
    if want_encrypted and not new.get("StorageEncrypted"):
        out.append(f"{new.get('DBInstanceIdentifier')} is NOT encrypted: the switchover did not land")
    if new.get("DBInstanceStatus") != "available":
        out.append(f"{new.get('DBInstanceIdentifier')} is {new.get('DBInstanceStatus')!r}")
    if not new.get("DeletionProtection"):
        out.append(f"{new.get('DBInstanceIdentifier')} has deletion protection OFF")
    if not new.get("BackupRetentionPeriod"):
        out.append(f"{new.get('DBInstanceIdentifier')} has automated backups OFF")
    if old is None:
        out.append("the old (-old1) instance is gone: no pre-switchover point-in-time recovery left")
    return out


# ---------------------------------------------------------------- AWS calls


def aws(args: list[str], profile: str) -> dict:
    cmd = ["aws", *args, "--profile", profile, "--region", REGION, "--output", "json"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:2])} failed: {proc.stderr.strip()}")
    return json.loads(proc.stdout or "{}")


def describe_instance(name: str, profile: str) -> dict | None:
    try:
        return aws(["rds", "describe-db-instances", "--db-instance-identifier", name], profile)["DBInstances"][0]
    except RuntimeError as exc:
        if "DBInstanceNotFound" in str(exc):
            return None
        raise


def deployments(profile: str) -> list[dict]:
    return aws(["rds", "describe-blue-green-deployments"], profile).get("BlueGreenDeployments", [])


def deployment_for(source: str, profile: str) -> dict:
    inst = describe_instance(source, profile)
    arn = inst["DBInstanceArn"] if inst else None
    live = [d for d in deployments(profile) if d.get("Source") == arn and d.get("Status") != "DELETING"]
    if not live:
        sys.exit(f"no blue/green deployment has {source} as its source")
    return live[0]


def metric(name: str, instance: str, profile: str, stat: str = "Average", minutes: int = 10) -> float | None:
    end = datetime.now(timezone.utc)
    res = aws(
        [
            "cloudwatch",
            "get-metric-statistics",
            "--namespace",
            "AWS/RDS",
            "--metric-name",
            name,
            "--dimensions",
            f"Name=DBInstanceIdentifier,Value={instance}",
            "--start-time",
            (end - timedelta(minutes=minutes)).isoformat(),
            "--end-time",
            end.isoformat(),
            "--period",
            "60",
            "--statistics",
            stat,
        ],
        profile,
    )
    points = sorted(res.get("Datapoints", []), key=lambda p: p["Timestamp"])
    return points[-1][stat] if points else None


def green_of(deployment: dict, profile: str) -> dict | None:
    for d in deployment.get("SwitchoverDetails", []):
        target = d.get("TargetMember", "")
        if ":db:" in target:
            return describe_instance(target.split(":db:")[-1], profile)
    return None


# ---------------------------------------------------------------- commands


def cmd_preflight(a) -> int:
    inst = describe_instance(a.source, a.read_profile)
    if inst is None:
        sys.exit(f"{a.source} not found")
    key = aws(["kms", "describe-key", "--key-id", a.kms_key], a.read_profile)["KeyMetadata"] if a.kms_key else None
    pg = None
    if a.parameter_group:
        pg = aws(
            ["rds", "describe-db-parameter-groups", "--db-parameter-group-name", a.parameter_group], a.read_profile
        )["DBParameterGroups"][0]
    free = metric("FreeStorageSpace", a.source, a.read_profile, minutes=30)
    problems = preflight_findings(inst, deployments(a.read_profile), key, pg, free)
    print(f"{a.source}: {inst['EngineVersion']} {inst['DBInstanceClass']} encrypted={inst['StorageEncrypted']}")
    for p in problems:
        print(f"  BLOCKED: {p}")
    print("CLEAR to create" if not problems else f"{len(problems)} blocker(s)")
    return 1 if problems else 0


def cmd_create(a) -> int:
    a.read_profile = a.profile
    if cmd_preflight(a):
        return 1
    inst = describe_instance(a.source, a.profile)
    key_arn = (
        aws(["kms", "describe-key", "--key-id", a.kms_key], a.profile)["KeyMetadata"]["Arn"] if a.kms_key else None
    )
    name = a.name or f"{a.source}-{datetime.now(timezone.utc):%Y%m%d}"
    res = aws(create_args(inst["DBInstanceArn"], name, key_arn, a.parameter_group), a.profile)
    bg = res["BlueGreenDeployment"]
    print(f"created {bg['BlueGreenDeploymentIdentifier']} ({bg['Status']}); `status` until READY")
    return 0


def _status(a) -> tuple[dict, dict | None, float | None, list[str]]:
    dep = deployment_for(a.source, a.read_profile)
    green = green_of(dep, a.read_profile)
    lag = metric("ReplicaLag", green["DBInstanceIdentifier"], a.read_profile) if green else None
    return dep, green, lag, readiness(dep, green, lag, want_encrypted=not a.no_encryption_check)


def cmd_status(a) -> int:
    dep, green, lag, problems = _status(a)
    print(f"{dep['BlueGreenDeploymentIdentifier']} {dep['BlueGreenDeploymentName']}: {dep['Status']}")
    if green:
        print(
            f"  green {green['DBInstanceIdentifier']}: {green['DBInstanceStatus']}"
            f" encrypted={green['StorageEncrypted']}"
            f" key={green.get('KmsKeyId', '-').split('/')[-1]} storage={green.get('StorageOperationStatus', '-')}"
            f" {green.get('StorageOperationPercentProgress', '')} lag={lag}"
        )
    for p in problems:
        print(f"  NOT READY: {p}")
    print("READY to switch over" if not problems else "NOT READY")
    return 1 if problems else 0


def cmd_switchover(a) -> int:
    a.read_profile = a.profile
    dep, _green, _lag, problems = _status(a)
    if problems:
        for p in problems:
            print(f"  NOT READY: {p}")
        return 1
    if not a.yes:
        print("READY. This cuts every tenant's database connections. Re-run with --yes to switch over.")
        return 2
    conns = metric("DatabaseConnections", a.source, a.profile, minutes=5)
    print(f"switching over {dep['BlueGreenDeploymentIdentifier']} (timeout {a.timeout}s, {conns} connections)")
    started = time.monotonic()
    aws(
        [
            "rds",
            "switchover-blue-green-deployment",
            "--blue-green-deployment-identifier",
            dep["BlueGreenDeploymentIdentifier"],
            "--switchover-timeout",
            str(a.timeout),
        ],
        a.profile,
    )
    while True:
        time.sleep(5)
        cur = aws(
            [
                "rds",
                "describe-blue-green-deployments",
                "--blue-green-deployment-identifier",
                dep["BlueGreenDeploymentIdentifier"],
            ],
            a.profile,
        )["BlueGreenDeployments"][0]
        if cur["Status"] in ("SWITCHOVER_COMPLETED", "SWITCHOVER_FAILED", "INVALID_CONFIGURATION"):
            break
    print(
        f"{cur['Status']} after {time.monotonic() - started:.0f}s"
        " (API call to final state; the write outage is inside it)"
    )
    return 0 if cur["Status"] == "SWITCHOVER_COMPLETED" else 1


def cmd_after(a) -> int:
    new = describe_instance(a.source, a.read_profile)
    old = describe_instance(f"{a.source}-old1", a.read_profile)
    problems = after_findings(new, old, want_encrypted=not a.no_encryption_check)
    print(
        f"{a.source}: encrypted={new['StorageEncrypted']} key={new.get('KmsKeyId', '-').split('/')[-1]}"
        f" params={[p['DBParameterGroupName'] for p in new['DBParameterGroups']]}"
        f" created={new.get('InstanceCreateTime')}"
    )
    if old:
        print(f"{a.source}-old1: {old['DBInstanceStatus']} (read-only; keep it for the backup window, see runbook)")
    for p in problems:
        print(f"  PROBLEM: {p}")
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--source", default=DEFAULT_SOURCE)
    p.add_argument("--read-profile", default=READ_PROFILE)
    p.add_argument("--profile", default=WRITE_PROFILE, help="operator profile for create/switchover")
    p.add_argument("--no-encryption-check", action="store_true", help="the move is not about encryption")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("preflight", "create"):
        s = sub.add_parser(name)
        s.add_argument("--kms-key")
        s.add_argument("--parameter-group")
        if name == "create":
            s.add_argument("--name")
    sub.add_parser("status")
    s = sub.add_parser("switchover")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--timeout", type=int, default=300)
    sub.add_parser("after")
    a = p.parse_args(argv)
    return {
        "preflight": cmd_preflight,
        "create": cmd_create,
        "status": cmd_status,
        "switchover": cmd_switchover,
        "after": cmd_after,
    }[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
