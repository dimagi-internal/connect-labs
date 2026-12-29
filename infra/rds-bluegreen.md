# Moving labs-jj-postgres with an RDS blue/green deployment

The procedure for changing what RDS will not change in place on `labs-jj-postgres`
without a restore-shaped outage. First use: **encryption at rest** (created unencrypted
2025-11-06). Same procedure, later: a KMS key change, an instance class or storage change,
a major-version upgrade (read "Major versions" first).

Tool: `tools/rds_bluegreen.py`. Template for the key and parameter group:
`infra/labs-db-encryption.yml`. Read-only steps run as `labs-observe`; `create` and
`switchover` need `labs-readwrite`.

## Why blue/green, and what was ruled out

Checked against AWS's documentation on 2026-12-21:

- **Snapshot → encrypted copy → restore → repoint apps**: what the README's "known gap"
  described. Every tenant is down for the final snapshot plus restore, and every app's
  `DATABASE_URL` changes to a new hostname.
- **Self-managed logical replication** to a new encrypted instance: minutes of downtime,
  but needs `rds.logical_replication` (a reboot on the live instance), forbids DDL for
  the whole sync (no migrations deploy), does not carry sequences or large objects, and
  still changes every app's hostname.
- **Blue/green with `TargetKmsKeyId`** (chosen): RDS supports creating the green
  environment encrypted from an unencrypted blue
  ([considerations](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/blue-green-deployments-considerations.html),
  "Encrypting the green environment"). With no engine-version change RDS uses
  **physical** replication
  ([replication type](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/blue-green-deployments-replication-type.html)),
  so DDL, sequences and large objects all replicate, migrations keep deploying, and no
  parameter change or reboot is needed on the live instance. At switchover the green
  instance is renamed to `labs-jj-postgres` and takes over the **same endpoint**, so no
  app config changes and `verify-full` TLS still matches the hostname.

## The outage

Switchover ([docs](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/blue-green-deployments-switching.html)):
guardrails, then writes stop on both sides, connections drop, green catches up, both
renamed, connections reopen. Typically under a minute. `--timeout` (default 300s) is a
hard bound: past it RDS **rolls back and changes nothing**. During it every tenant
(connect-labs, canopy-web, ace-web, umami, formplayer) gets connection errors and
reconnects. RDS DNS TTL is 5s; the apps resolve per connection.

Creating the deployment takes a snapshot of the live instance. On a Single-AZ instance
that is a brief I/O freeze (seconds). It is not otherwise visible.

## Steps

1. **Key and parameter group** (once):

   ```bash
   aws cloudformation deploy --profile labs-readwrite --region us-east-1 \
     --stack-name labs-jj-db-encryption --template-file infra/labs-db-encryption.yml
   ```

2. **Preflight** (read-only; exit 1 lists blockers):

   ```bash
   python3 tools/rds_bluegreen.py preflight --kms-key alias/labs-jj-rds --parameter-group labs-jj-postgres18
   ```

3. **Create** the green environment. Costs a second `db.m6g.large` + 100 GB gp3 until the
   old instance is deleted (step 7).

   ```bash
   python3 tools/rds_bluegreen.py create --kms-key alias/labs-jj-rds --parameter-group labs-jj-postgres18
   ```

4. **Wait for READY**: `python3 tools/rds_bluegreen.py status`. It refuses until the
   deployment is `AVAILABLE`, green is encrypted, green's **storage initialization** is
   complete (until then green reads blocks lazily from S3 and the first minutes after
   cutover would crawl), and green's `ReplicaLag` is under 30s. Expect hours for the
   storage initialization, not minutes.

5. **Switch over**, in a quiet window, announced:

   ```bash
   python3 tools/rds_bluegreen.py switchover            # READY check only
   python3 tools/rds_bluegreen.py switchover --yes      # the outage
   ```

   Then watch the tenants' 5xx alarms (`labs-jj-tenant-monitoring`) and the ECS services
   for a few minutes. Every app reconnects on its own.

6. **After**: `python3 tools/rds_bluegreen.py after` checks the instance now named
   `labs-jj-postgres` is encrypted, available, deletion-protected and backed up, and that
   `labs-jj-postgres-old1` still exists.

7. **Keep `-old1` for the backup window (7 days), then delete it.** Point-in-time
   recovery does **not** carry over: the new instance can restore only to times after the
   green environment was created. `-old1` is read-only and holds the history before that.
   Take a final manual snapshot of it before deleting (`labs-jj-postgres-old1-final`).
   To stop paying for it sooner, stop it once the snapshot is done: its automated
   backups stay restorable, but RDS starts a stopped instance again after 7 days.
   A person deletes it: the agent policy refuses an agent every database not named
   `labs-jj-agent-*`, because its automated backups go with it. Then delete the blue/green deployment object
   (`aws rds delete-blue-green-deployment`, without `--delete-target`).

8. **Reconcile labs-core** (the stack still describes an unencrypted instance). Editing
   `StorageEncrypted` in place would show `Replacement: True`, so instead:
   1. Deploy labs-core with `Database` and the `DatabaseEndpoint` output **removed**
      (both are `Retain`/unimported, so the instance keeps running; check the change set
      says `Remove` with no other action).
   2. Import it back with the template that matches the live instance:
      `StorageEncrypted: true`, `KmsKeyId: <labs-jj-rds-key-arn>`,
      `DBParameterGroupName: labs-jj-postgres18` (`--change-set-type IMPORT`,
      `DBInstanceIdentifier=labs-jj-postgres`). Leave the output out: an import cannot
      add outputs.
   3. Restore the `DatabaseEndpoint` output with an ordinary change set, which must list
      no resource changes.
   4. `detect-stack-drift` must say `IN_SYNC`. Remove the "known gap" from the header
      and README.

## Record: encryption, 2026-12-22

- Switchover 16:12:30 UTC, 35s from call to `SWITCHOVER_COMPLETED`. RDS reported about 2s
  of write downtime; apps logged database errors for about 20s (16:12:31 to 16:12:52) while
  DNS moved, some of them `verify-full` refusing the renamed `-old1`'s certificate.
- Run it from one process that already holds its AWS credentials. An agent's credentials
  come from canopy-web, which loses its own database during the switchover.
- Wait out running deploys first (`gh run list --status in_progress`, all three app repos).
- labs-core reconciled the same day by step 8.

## Rollback

- Before switchover: `aws rds delete-blue-green-deployment --delete-target` removes green
  (a person runs it: an agent may not delete green either); nothing on blue changed.
- A switchover that times out rolls itself back.
- After switchover: writes went to the new instance. `-old1` is read-only and frozen at
  the switchover point, so going back loses every write since. A rollback past that point
  is a restore of the new instance's own PITR, not a return to `-old1`.

## Major versions

Asking blue/green for a higher major version (`--target-engine-version`, not exposed by
the tool on purpose) switches RDS to **logical** replication: DDL, `GRANT`s and large
object writes on blue during the deployment put it in `Replication degraded` and force a
rebuild, sequences are only synced at switchover, and every table needs a primary key.
Freeze migrations for the duration and read AWS's logical-replication limitations before
starting.

## Splitting a tenant onto its own database later

Blue/green only works inside one account and moves a whole instance. Moving one tenant's
database to its own instance, possibly in an account the client owns with their own
key, is native logical replication (publication on labs-jj-postgres, subscription on the
target), which is why `labs-jj-postgres18` already has `rds.logical_replication = 1`
and needs no reboot for it. The customer-managed key is also why: an `aws/rds`-encrypted
snapshot can never be shared to another account. A per-database split (canopy-web,
ace-web, ...) is that procedure as-is. Splitting one customer out of a shared database is
not a database operation first: the app has to route that customer's queries to their
database, and that design comes before any replication.
