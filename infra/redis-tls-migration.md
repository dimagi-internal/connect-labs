# Runbook: move the labs apps to a TLS + AUTH Redis

**Status: planned, not started.** Every step below that touches AWS or a deploy waits for
the owner's explicit yes, one step at a time.

## Why

`labs-jj-redis` (infra/labs-core.yml `Redis`) is a standalone ElastiCache node with no
in-transit encryption, no at-rest encryption and no AUTH. Every labs tenant uses it:

| App          | DB index   | What it holds                              | How it gets the URL today                                                                                             |
| ------------ | ---------- | ------------------------------------------ | --------------------------------------------------------------------------------------------------------------------- |
| connect-labs | `/0`       | Celery broker + results, Django cache      | plain `environment` in `deploy/task-definitions/web.json` and `worker.json` (`REDIS_URL`, `CELERY_BROKER_URL`)        |
| canopy-web   | `/1`       | Django cache, Channels layer, presence     | secret `canopy-web/redis-url`, **defined with its value** in canopy-web `deploy/aws/canopy-web.cfn.yaml` (`RedisUrl`) |
| ace-web      | `/2`, `/3` | Channels layer (`/2`), Django cache (`/3`) | secret `labs-jj-ace-web-redis-url` (ace-web `deploy/aws/ace-web.cfn.yaml`)                                            |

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
  no change.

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

canopy-web's `RedisUrl` secret value lives IN its CloudFormation template, and its deploy
re-applies the template every release, so this is a canopy-web PR, merged only after step 1:

1. `RedisUrl.SecretString: "rediss://<TLS_HOST>:6379/1"`.
2. Add `- { Name: REDIS_AUTH_TOKEN, ValueFrom: !ImportValue labs-jj-redis-auth-token-arn }`
   to the container's `Secrets`.
3. Deploy (`deploy-labs.yml`). Check: sign in, a session page streams, presence shows.

**Rollback:** revert that PR and redeploy.

## 5. connect-labs (owner yes: "cut connect-labs over", in a quiet window)

It is the Celery broker. During the rolling deploy old web tasks still enqueue to the old
node while new workers consume the new one, so a task queued in that minute is stranded.

1. In `deploy/task-definitions/web.json` and `worker.json`: `REDIS_URL` and
   `CELERY_BROKER_URL` to `rediss://$TLS_HOST:6379/0`, and add to `secrets`
   `{"name": "REDIS_AUTH_TOKEN", "valueFrom": "<labs-jj-redis-auth-token ARN>"}`.
2. Pick a window with no audit or AI-review jobs running.
3. Deploy (`deploy-labs.yml`).
4. After the rollout, on the OLD node: `LLEN celery` (the default queue; no task routes are
   configured, but check `CELERY_TASK_ROUTES` in case that changed) must be `0`. If it is
   not, re-run those jobs from the UI. Beat is `DatabaseScheduler`, so the schedule itself
   is in Postgres and survives.

**Rollback:** revert the task-definition change and redeploy. The old node is still there.

## 6. Retire the old node (owner yes, after a week on the new one)

1. Confirm nothing still connects to it: CloudWatch `CurrConnections` on `labs-jj-redis`
   at ~0 for a day.
2. Remove `Redis` (and its `RedisEndpoint` output) from `infra/labs-core.yml`, and drop the
   "Redis has no ... encryption" known gap there and in `infra/README.md` § labs-core.
   `Retain` means the stack update leaves the node running.
3. `aws elasticache delete-cache-cluster --cache-cluster-id labs-jj-redis`
   (optionally `--final-snapshot-identifier`).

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
