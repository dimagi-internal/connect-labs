# Runbook: move the labs apps to a TLS + AUTH Redis

**Status: complete (2026-12-16).** Every labs client (connect-labs, canopy-web, ace-web and
formplayer) runs on `labs-jj-redis-tls`, and the old plaintext node `labs-jj-redis` is deleted
(final snapshot `labs-jj-redis-final-2026-12-16`). What follows is the record of how, kept for
the traps it documents, and the token rotation procedure, which is still live.

## Why

`labs-jj-redis` (infra/labs-core.yml `Redis`) is a standalone ElastiCache node with no
in-transit encryption, no at-rest encryption and no AUTH. Every labs tenant used it:

| App          | DB index   | What it holds                              | How it gets the URL                                                                                                                                   | On TLS group |
| ------------ | ---------- | ------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------- | ------------ |
| connect-labs | `/0`       | Celery broker + results, Django cache      | plain `environment` in `deploy/task-definitions/web.json` and `worker.json` (`REDIS_URL`, `CELERY_BROKER_URL`)                                        | yes          |
| canopy-web   | `/1`       | Django cache, Channels layer, presence     | plain `Environment` `REDIS_URL` in canopy-web `deploy/aws/canopy-web.cfn.yaml` (not a secret: see step 4)                                             | yes          |
| ace-web      | `/2`, `/3` | Channels layer (`/2`), Django cache (`/3`) | secret `labs-jj-ace-web-redis-url` (ace-web `deploy/aws/ace-web.cfn.yaml`)                                                                            | yes          |
| formplayer   | `/9`       | formplayer's own state                     | `REDIS_HOSTNAME` / `REDIS_DATABASE` / `REDIS_SSL` + secret `REDIS_PASSWORD` from `infra/labs-formplayer.yml` parameters `RedisHost` / `RedisDatabase` | yes          |

The token is never part of any URL: each Django app reads `REDIS_AUTH_TOKEN` (a Secrets
Manager reference) and splices it in at startup, so a URL is a host and a db number and
holds no credential.

So anything that can reach port 6379 inside the VPC reads queued Celery task arguments,
cached pages and pub/sub traffic in the clear, and can write to them. The security group
(6379 from `labs-jj-fargate-sg` only) is the only fence. A standalone node cannot gain TLS
or AUTH, so the fix is a new replication group, a cutover per app, and retiring the old node.

Sessions are database-backed in all three apps, so the cutover logs nobody out. Caches
start cold. The only state that can be lost is connect-labs' Celery queue (step 5).

## 0. Code that must be live first (landed, deploy per app)

Each app must accept either URL before any URL changes:

- **`rediss://`**: connect-labs sets `CELERY_BROKER_USE_SSL` / `CELERY_REDIS_BACKEND_USE_SSL`
  (`ssl.CERT_REQUIRED`) for a `rediss://` broker; without them Celery refuses to start
  ("A rediss:// URL must have parameter ssl_cert_reqs"). redis-py, django-redis, Django's
  RedisCache and channels_redis verify the certificate by default; ElastiCache's chain is
  in the system CA store.
- **`REDIS_AUTH_TOKEN`**: each app splices it into its Redis URLs' password
  (`config/redis_url.py` in all three repos). Unset, or a URL that already has a password:
  no change. `with_auth` splices into ANY URL, `redis://` included, so the token must ship in
  the same change as the URL: the old node has no AUTH and refuses a password.
- **Celery reads the environment variable, not the setting.** `conf.broker_url` returns
  `CELERY_BROKER_URL` from the environment ahead of the Django setting
  (`celery/app/utils.py`), so a token spliced only into the setting is never used and every
  broker connection fails `HELLO must be called with the client already authenticated`.
  connect-labs' `config/redis_url.pin_celery_broker_url` writes the authed URL back into the
  variable; any other Celery app needs the same.

Check each app's deployed commit contains its change before step 2.

## 1. Create the TLS group (owner yes: "create labs-jj-redis-tls")

```bash
SG=$(aws ec2 describe-security-groups --profile labs --region us-east-1 \
  --filters Name=group-name,Values=labs-jj-redis-sg --query 'SecurityGroups[0].GroupId' --output text)
aws cloudformation deploy --profile labs --region us-east-1 \
  --stack-name labs-jj-redis-tls --template-file infra/labs-redis-tls.yml \
  --parameter-overrides RedisSecurityGroupId=$SG
```

Creates secret `labs-jj-redis-auth-token` (generated, never typed) and replication group
`labs-jj-redis-tls` (~10-15 min). Cost: one more cache.t3.small until step 6 (~$25/month).
Read back:

```bash
aws elasticache describe-replication-groups --profile labs --region us-east-1 \
  --replication-group-id labs-jj-redis-tls \
  --query 'ReplicationGroups[0].{s:Status,t:TransitEncryptionEnabled,m:TransitEncryptionMode,r:AtRestEncryptionEnabled,a:AuthTokenEnabled,e:NodeGroups[0].PrimaryEndpoint.Address}'
```

Expect `available`, `true`, `required`, `true`, `true`. Call the endpoint `$TLS_HOST`.

## 2. Prove a client can talk to it, from inside the VPC (owner yes)

From a one-off task on the connect-labs image (the only place on the network that can reach
it), with `REDIS_AUTH_TOKEN` injected from the secret, not typed:

```bash
python -c "import os, redis; from config.redis_url import with_auth; \
r = redis.from_url(with_auth('rediss://$TLS_HOST:6379/15', os.environ['REDIS_AUTH_TOKEN'])); \
print('REDIS_TLS_PROBE', r.ping(), r.connection_pool.connection_class.__name__)"
```

`REDIS_TLS_PROBE True SSLConnection` is the pass. Also check the negative: the same URL
with no token must fail `NOAUTH`/`WRONGPASS`, and `redis://` (no TLS) must fail to connect.

## 3. ace-web (owner yes: "cut ace-web over")

Least critical first: a cold cache and a Channels reconnect.

1. Add to the task definition's `Secrets` in ace-web `deploy/aws/ace-web.cfn.yaml`:
   `- Name: REDIS_AUTH_TOKEN` / `ValueFrom: !ImportValue labs-jj-redis-auth-token-arn`.
2. Set secret `labs-jj-ace-web-redis-url` to `rediss://$TLS_HOST:6379/2` (the host only;
   no token in it).
3. Deploy ace-web (`deploy-ace-web-labs.yml`). Check: the app loads, a run page's live
   updates arrive, and the logs show no `redis`/`ConnectionError`.

**Rollback:** put the secret back to `redis://labs-jj-redis.aceivh.0001.use1.cache.amazonaws.com:6379/2`
and redeploy (`REDIS_AUTH_TOKEN` can stay: a `redis://` URL to a node without AUTH ignores
nothing, but drop it too if in doubt).

## 4. canopy-web (owner yes: "cut canopy-web over")

canopy-web's deploy re-applies its CloudFormation template every release, so this is a
canopy-web PR:

1. `REDIS_URL` as a plain `Environment` value, `rediss://<TLS_HOST>:6379/1`, and removed
   from `Secrets`.
2. Add `- { Name: REDIS_AUTH_TOKEN, ValueFrom: !ImportValue labs-jj-redis-auth-token-arn }`
   to the container's `Secrets`.
3. Deploy (canopy-web "Deploy to Labs (AWS)"). Check: `/health/` ok, a session page streams,
   `CurrConnections` rises on `labs-jj-redis-tls-001`.

Do NOT change the URL by editing the `RedisUrl` secret's `SecretString` in the template.
CloudFormation reads a secret to update it, and canopy-web's deploy role is denied
`GetSecretValue` on purpose (`deploy/aws/deploy_roles.py`: the pipeline writes secrets, the
task role reads them), so the update fails and so does its rollback, leaving the stack in
`UPDATE_ROLLBACK_FAILED`. Recover with `aws cloudformation continue-update-rollback
--stack-name canopy-web --resources-to-skip RedisUrl`. `RedisUrl` stays in the template,
unused and unchanged, until step 6 removes it.

**Rollback:** revert that PR and redeploy.

## 5. connect-labs (owner yes: "cut connect-labs over", in a quiet window)

It is the Celery broker. During the rolling deploy old web tasks still enqueue to the old
node while new workers consume the new one, so a task queued in that minute is stranded.

1. In `deploy/task-definitions/web.json` and `worker.json`: `REDIS_URL` and
   `CELERY_BROKER_URL` to `rediss://$TLS_HOST:6379/0`, and add to `secrets`
   `{"name": "REDIS_AUTH_TOKEN", "valueFrom": "<labs-jj-redis-auth-token ARN>"}`.
2. Pick a window with no audit or AI-review jobs running.
3. Deploy (`deploy-labs.yml`).
4. Check the worker log shows `Connected to rediss://:**@<TLS_HOST>` (the `:**@` is the
   password; without it, see step 0's Celery note) and tasks succeeding.
5. After the rollout, on the OLD node: `LLEN celery` (the default queue; no task routes are
   configured, but check `CELERY_TASK_ROUTES` in case that changed) must be `0`. If it is
   not, re-run those jobs from the UI. Beat is `DatabaseScheduler`, so the schedule itself
   is in Postgres and survives.

**Rollback:** revert the task-definition change and redeploy. The old node is still there.

## 6. Retire the old node (done 2026-12-16)

1. Confirm nothing still connects to it: CloudWatch `NewConnections` on `labs-jj-redis` at 0
   for a day. `CurrConnections` does not reach 0: it holds at about 5 with no client attached
   (it stayed there after the last client, formplayer, moved), so read `NewConnections`.
2. Every client is off it, formplayer included (patch `0012`, `REDIS_SSL`).
3. In canopy-web, delete the unused `RedisUrl` secret resource from
   `deploy/aws/canopy-web.cfn.yaml`.
4. Remove `Redis` (and its `RedisEndpoint` output) from `infra/labs-core.yml`, and drop the
   "Redis has no ... encryption" known gap there and in `infra/README.md` § labs-core.
   `Retain` means the stack update leaves the node running.
5. `aws elasticache delete-cache-cluster --cache-cluster-id labs-jj-redis
--final-snapshot-identifier labs-jj-redis-final-<date>`. Keep the subnet group
   (`labs-jj-redis-subnet`) and security group (`labs-jj-redis-sg`): `labs-jj-redis-tls` uses both.

## Rotating the token

```bash
NEW=$(aws secretsmanager get-random-password --exclude-punctuation --password-length 64 --query RandomPassword --output text)
aws elasticache modify-replication-group --replication-group-id labs-jj-redis-tls \
  --auth-token "$NEW" --auth-token-update-strategy ROTATE --apply-immediately   # old AND new now valid
aws secretsmanager put-secret-value --secret-id labs-jj-redis-auth-token --secret-string "$NEW"
# redeploy all three apps, then drop the old token:
aws elasticache modify-replication-group --replication-group-id labs-jj-redis-tls \
  --auth-token "$NEW" --auth-token-update-strategy SET --apply-immediately
```

Run it as a script so the token is never echoed into a transcript or a log.
