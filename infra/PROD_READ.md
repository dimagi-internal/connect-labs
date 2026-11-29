# The production read path (`run-labs-command.yml` `mode: read`)

Reading production — an `AuditEvent`, a user's email, `pg_stat_activity` — used to mean
running a snippet on the **web** task definition: the app's own `DATABASE_URL` (a login that
can write), every app secret (including `LABS_FIELD_ENCRYPTION_KEYS`, which opens every stored
Connect / CommCare HQ / OCS token), and the app's task role. "Read-only" was a convention, and
then a prelude in the caller (hal's `bin/hal-labs-prod-read`) that a snippet could step around.

`mode: read` makes it a boundary:

| What a read snippet might try              | What stops it                                                                                                                            |
| ------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------- |
| INSERT / UPDATE / DELETE / TRUNCATE / DDL  | Postgres: the login is `labs_prod_reader`, granted SELECT only. "permission denied", even in a READ WRITE transaction                    |
| a fresh psycopg connection as the app      | there is no app login in the task: `DATABASE_URL` is absent, and the settings refuse to boot with it                                     |
| reading a person's stored tokens           | `LABS_FIELD_ENCRYPTION_KEYS` is absent: `EncryptedTextField` raises `EncryptionKeyError`                                                 |
| tokens stored in clear                     | those tables are revoked: Django sessions, DRF/OAuth tokens, HQ API keys, share-link tokens, the de-id key (`prod_reader.DENIED_MODELS`) |
| calling Connect / HQ / OCS / OpenAI as us  | no client secret, API key or signing key is in the task (`labs_prod_read.FORBIDDEN_ENV`)                                                 |
| queueing a Celery task (runs with secrets) | no broker; the security group cannot reach Redis                                                                                         |
| S3 / SES / ECS / any AWS API               | the task role `labs-jj-prod-read-task-role` has no policy                                                                                |
| running a management command               | the workflow and `run_sealed` accept only `shell -c <snippet>` in read mode                                                              |
| printing rows into a public log            | output is sealed to the caller's key; read mode refuses to run without one                                                               |

The pieces:

- `config/settings/labs_prod_read.py` — `labs_aws` minus everything that can act; refuses to
  start with any app secret in its environment.
- `deploy/task-definitions/read.json` — family `labs-jj-prod-read`, container `read`. Registered
  by every deploy next to web/worker (same pinned image); a failed registration is a warning,
  never a failed deploy.
- `connect_labs/labs/prod_reader.py` — the role, its grants, the credential deny list, `check()`
  and `probe()`. `manage.py prod_reader_setup` applies it; every `migrate` re-applies the grants
  (`post_migrate`), and a change to `prod_reader.py` makes the deploy run `migrate`.
- `infra/labs-prod-read.yml` (stack `labs-jj-prod-read`) — the task role (no permissions), the
  security group (no ingress; egress 5432 to RDS, 443 out), the RDS ingress rule, the log group
  `/ecs/labs-jj-prod-read`, the deploy role's PassRole for it, and the one-off
  `labs-jj-prod-read-setup` task.

**Until the steps below are done, `mode: read` fails at once** ("labs-jj-prod-read-sg does not
exist"); `mode: admin`, the default, is unchanged.

What the reader still sees: every other table in `public`, in full — visit data, worker names,
audit events, users' emails and password hashes. It is a read path for people and agents
already allowed to read production, not a way to give someone less than that. Encrypted
columns read as ciphertext; `probe()` counts any value stored before its column was encrypted
(those are clear text, and readable).

## Setup (once)

Prerequisites: the merge that added this file is **deployed** (the setup task runs the
`:latest` image, and the read task needs `config.settings.labs_prod_read`). Every command is
`--profile labs --region us-east-1` (SSO admin; canopy's `labs-readwrite` can do all of them).

```bash
export AWS_PROFILE=labs AWS_REGION=us-east-1
```

0. **Read-only checks** (no approval): the deployed image includes this change, and nothing
   exists yet.

   ```bash
   aws ecs describe-task-definition --task-definition labs-jj-web \
     --query 'taskDefinition.containerDefinitions[0].image' --output text   # :<sha> at or after the merge
   aws secretsmanager describe-secret --secret-id labs-jj-app-prod-reader-password 2>&1 | head -1   # ResourceNotFound
   aws cloudformation describe-stacks --stack-name labs-jj-prod-read 2>&1 | head -1                  # does not exist
   ```

1. **Create the reader's password** (WRITE). Random hex, never printed; the value is never read
   back by a person.

   ```bash
   READER_SECRET_ARN=$(aws secretsmanager create-secret \
     --name labs-jj-app-prod-reader-password \
     --description "labs_prod_reader Postgres password (connect-labs infra/PROD_READ.md)" \
     --secret-string "$(openssl rand -hex 32)" \
     --query ARN --output text)
   echo "$READER_SECRET_ARN"
   ```

2. **Deploy the stack** (WRITE: creates an IAM role, a security group, an ingress rule on
   `labs-jj-rds-sg`, a log group, an inline policy on `github-actions-connect-labs-deploy`, a task
   definition).

   ```bash
   aws cloudformation deploy \
     --stack-name labs-jj-prod-read \
     --template-file infra/labs-prod-read.yml \
     --capabilities CAPABILITY_NAMED_IAM \
     --parameter-overrides ReaderPasswordSecretArn="$READER_SECRET_ARN"
   ```

3. **Create the login** (WRITE: runs `prod_reader_setup --set-login` with the app's login, in the
   web service's network so it reaches RDS). Exit 0 and a last line `labs_prod_reader: OK (...)`.

   ```bash
   NET=$(aws ecs describe-services --cluster labs-jj-cluster --services labs-jj-web \
     --query 'services[0].networkConfiguration' --output json)
   TASK=$(aws ecs run-task --cluster labs-jj-cluster --launch-type FARGATE \
     --task-definition labs-jj-prod-read-setup --network-configuration "$NET" \
     --query 'tasks[0].taskArn' --output text)
   aws ecs wait tasks-stopped --cluster labs-jj-cluster --tasks "$TASK"
   aws ecs describe-tasks --cluster labs-jj-cluster --tasks "$TASK" \
     --query 'tasks[0].[containers[0].exitCode, stoppedReason]' --output text
   aws logs get-log-events --log-group-name /ecs/labs-jj-prod-read \
     --log-stream-name "setup/setup/${TASK##*/}" --query 'events[].message' --output text
   ```

   A `warning: could not grant pg_read_all_stats` line is not a failure: reads of
   `pg_stat_activity` then show only the reader's own sessions.

4. **Register the read task definition** (WRITE). The next deploy does this by itself; to use
   read mode before then, register it from the live web image exactly as the deploy does:

   ```bash
   WEB_TD=$(aws ecs describe-services --cluster labs-jj-cluster --services labs-jj-web \
     --query 'services[0].taskDefinition' --output text)
   IMAGE=$(aws ecs describe-task-definition --task-definition "$WEB_TD" \
     --query 'taskDefinition.containerDefinitions[0].image' --output text)
   jq --arg img "$IMAGE" --arg sha "${IMAGE##*:}" '
     .containerDefinitions[0].image = $img
     | .containerDefinitions[0].environment += [{"name": "GIT_SHA", "value": $sha}]
   ' deploy/task-definitions/read.json > /tmp/taskdef-read.json
   aws ecs register-task-definition --cli-input-json file:///tmp/taskdef-read.json \
     --query 'taskDefinition.taskDefinitionArn' --output text
   ```

5. **Verify** (read only, through the read path itself — below).

## Verification

Run through hal's tool (which dispatches `mode: read`; from a hal checkout that has it), or by
dispatching `run-labs-command.yml` with `mode=read`, a `recipient` and
`command=shell -c "<snippet>"`:

```python
from connect_labs.labs import prod_reader
print("\n".join(prod_reader.probe()))
```

Expect, line by line:

- `login: labs_prod_reader (default_transaction_read_only=on, statement_timeout=2min)`
- `SELECT django_migrations: ok (N rows)` — reads work;
- `INSERT: refused by privilege (permission denied for table django_migrations)`, and the same
  for `UPDATE`, `DELETE`, `CREATE TABLE` (`permission denied for schema public`) and
  `SELECT django_session` — each tried inside an explicit `BEGIN READ WRITE`, so it is the grant
  that refuses, not the read-only default;
- `LABS_FIELD_ENCRYPTION_KEYS: ABSENT (setting has 0 key(s))`;
- `decrypt: refused (A value is encrypted but LABS_FIELD_ENCRYPTION_KEYS is not set.)`;
- `encrypted columns: N checked; values stored in clear (readable here): none` — anything else
  names a column holding legacy clear values: re-save those rows (with keys) on the admin path;
- `cache backend: django.core.cache.backends.dummy.DummyCache`.

And from the app's side (admin mode; reads only):
`python manage.py prod_reader_setup --check` → `labs_prod_reader: OK (...)`.

## Operating it

- **Rotate the password:** `aws secretsmanager put-secret-value --secret-id
labs-jj-app-prod-reader-password --secret-string "$(openssl rand -hex 32)"`, then rerun step 3.
  A read task started in between fails to log in; nothing else uses the login.
- **A new table:** readable at once (default privileges). A new model with a credential-looking
  field fails `test_prod_reader.py` until it is encrypted, hashed, denied in
  `prod_reader.DENIED_MODELS`, or explicitly allowed; the deploy that ships it re-applies the
  grants.
- **Turn it off:** delete the stack (`aws cloudformation delete-stack --stack-name
labs-jj-prod-read`); read mode then refuses at once. `DROP ROLE` is not needed for that (the
  task cannot reach RDS without the security group), but is clean: as the app,
  `DROP OWNED BY labs_prod_reader; DROP ROLE labs_prod_reader;`.
