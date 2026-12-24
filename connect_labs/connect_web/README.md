# Connect Web

A mobile-first web version of the CommCare Connect worker app, at `/connect-web/`. A labs user
checks out a worker from labs' **pool of Connect test workers** and does what the Android app
does — see opportunities, start learning, claim, see delivery progress and payments, confirm
payments — with real data landing in the Connect opportunity.

**Status:** the foundation plus **the form player**: Learn and Deliver forms run in the browser on
Formplayer (commcare-core's engine, in its labs mode), and land in HQ → Connect as if from the
phone. See [The form player](#the-form-player). The engine itself — patched formplayer, its build
and its AWS service — is [`formplayer/`](../../formplayer/README.md); `manage.py
connect_web_formplayer_check` checks labs can reach it with the shared key.

## Architecture

Labs' backend acts as the worker's **phone**. The browser only ever talks to labs; labs holds
the worker's PersonalID password and tokens server-side and makes every PersonalID, Connect and
HQ call itself.

| Piece                                                                                                       | File                                                     |
| ----------------------------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| `PoolWorker` (phone, name, device id; encrypted backup code, PIN, PersonalID password and tokens)           | `models.py`                                              |
| `WorkerSession` (who has which worker checked out); `FormSession` (form sessions a checkout opened)         | `models.py`                                              |
| PersonalID client: `start_configuration`, `complete_recovery`, `password_grant`                             | `personalid.py`                                          |
| Connect mobile API client: list, `start_learn_app`, learn/delivery progress, claim, confirm payments        | `connect_api.py`                                         |
| HQ: server from an app's `install_url`, the worker's HQ username, the HQ token                              | `hq.py`                                                  |
| Shared HTTP: pooled clients, time budgets, structured errors, retries on GETs only                          | `http.py`, `errors.py`                                   |
| **The service layer** every page (and the form engine) goes through                                         | `service.py`                                             |
| What labs reuses of the worker's Connect/HQ data, for how long, and what drops it                           | `cache.py`                                               |
| Who may use it                                                                                              | `access.py`                                              |
| Pages: worker picker, My Opportunities, opportunity (About / Learn / Claim / Deliver / Payments), form page | `views.py`, `templates/connect_web/`                     |
| The Formplayer bridge: signing client, build-id resolver, input validation, one function per endpoint       | `formplayer.py`                                          |
| The form player's JSON API (a proxy to Formplayer, scoped on the server)                                    | `api.py`                                                 |
| The form player (React): menus, case list, case detail, form entry, submit                                  | `static/connect_web/`, entry `static/js/connect-web.tsx` |
| Admin for pool workers; `connect_web_add_worker`                                                            | `admin.py`, `management/commands/`                       |
| Fake PersonalID / Connect / HQ for tests (one `httpx.MockTransport`)                                        | `tests/fakes.py`                                         |
| Driving the form engine without a browser (shared by the API, the MCP tools and the journey check)          | `engine.py`, `screens.py`                                |
| MCP tools for agents (`connect_web_*`)                                                                      | `mcp_tools.py`                                           |
| The journey check: command, Celery beat task, `JourneyCheck` records, the picker's Health strip             | `journey.py`, `tasks.py`, `management/commands/`         |

Labs' record of each Connect Worker is `workers.ConnectWorker`, keyed on the PersonalID username;
a pool worker learns that username at its first sign-in (`PoolWorker.personalid_username`) and
`PoolWorker.connect_worker` finds the matching record. PersonalID's base URL is the
`PERSONALID_SERVER_URL` Labs Messaging already uses.

### The service API (the form engine's seam)

```python
service.check_out(user, pool_worker, *, take_over=False) -> WorkerSession
service.release(session) -> None
service.current_session(user) -> WorkerSession | None
service.ensure_signed_in(session) -> str            # PersonalID access token (cached)
service.list_opportunities(session) -> list[dict]   # {"opp": <Connect item>, stage, progress...}
service.opportunity_detail(session, opportunity_id) -> dict
service.progress(session, opportunity_id, kind) -> dict  # one kind, fresh (the post-submit poll)
service.start_learning(session, opportunity_id) -> None
service.claim(session, opportunity_id) -> bool       # guarded: learning must be complete
service.confirm_payment(session, payment_id, confirmed: bool, *, opportunity_id=None) -> None
service.confirm_payments(session, [(payment_id, confirmed), ...], *, opportunity_id=None) -> None
service.form_submitted(session, opportunity_uuid, kind) -> None  # drops what a submit changes
service.hq_token(session, domain, hq_base=None) -> str
service.form_engine_context(session, opportunity, app_kind, *, with_token=True) -> dict
#   -> {hq_base, domain, app_id, install_url, hq_username, hq_token}; app_kind "learn" | "deliver"
```

`opportunity_id` is Connect's `opportunity_id` (uuid) or its numeric `id`; the service always
looks the opportunity up in the worker's own list first and sends Connect's uuid, never the URL's.

## The external call sequence

**Sign-in** (`service.ensure_signed_in`). The PersonalID password, access token and HQ tokens are the
_worker's_ (the phone's), so they live on `PoolWorker` and survive a release: a new checkout signs in
with the saved password, never with a recovery unless PersonalID refuses that password. Cheapest
first:

1. A cached PersonalID access token with more than 60 seconds left.
2. `POST {PERSONALID_SERVER_URL}/o/token/` (form) `grant_type=password, client_id=CONNECT_WEB_PERSONALID_CLIENT_ID, scope=openid, username, password` with the password saved on the worker.
3. Only if that fails with `invalid_grant` or `LOGIN_FROM_DIFFERENT_DEVICE` (a phone signed in as the
   same number since; recovering signs that phone out, #3458), or there is no password yet, full recovery — the
   Android app's flow for an existing account:
   1. `POST /users/start_configuration` (JSON, `Accept: application/json;version=3.0`, no auth)
      `{phone_number, application_id: "org.commcare.dalvik", cc_device_id: <PoolWorker.device_id>, device: "Connect Web (labs)"}` → `{token, required_lock, demo_user, ...}`. No Play
      Integrity headers: connect-id skips that check for numbers ever invited to an opportunity,
      and pool numbers are `+7426` demo numbers, validated without an OTP.
   2. `POST /users/recover/complete_recovery` with `Authorization: Bearer <token>`
      (connect-id's `SessionTokenAuthentication`) and `{method: "backup_code", backup_code}` →
      `{username, password, db_key, invited_user, ...}`. **A wrong code is HTTP 200 with
      `{attempts_left}`** — treated as failure and never retried: the pool worker's sign-in is
      paused (`sign_in_blocked_reason`) until an admin saves a new code, because connect-id locks
      the account after a few wrong codes. Every recovery rotates the worker's password (accepted:
      a phone signed in as the same worker will have to sign in again).
   3. The password grant (step 2) with the new password.

Only one request signs a worker in at a time — a short cache lock (`cw:v1:signin:<worker>`, 60 s,
others wait up to 30 s, then get a retryable "taking longer than usual") — and **no database
transaction is open across a network call**: what a sign-in learns (a rotated password, the
username, a pause) is written in short updates as it goes. If the cache is down, sign-in falls back
to the worker's row lock held across the calls (slower, still never two recoveries).

A Connect call answered 401 drops the cached token (unless another request already replaced it),
signs in again and retries once.

**Connect** (`CONNECT_PRODUCTION_URL`, `Authorization: Bearer <PersonalID token>`,
`Accept: application/json;version=2.0`):

- `GET /api/opportunity/` — the worker's opportunities.
- `POST /users/start_learn_app/` (form `opportunity=<uuid>`) — creates the HQ user in the learn
  domain. A bare 500 (no invite) is shown as "the worker has no invite to this opportunity".
- `GET /api/opportunity/<uuid>/learn_progress`, `GET /api/opportunity/<uuid>/delivery_progress`.
- `POST /api/opportunity/<uuid>/claim` (`{}`) — `OPPORTUNITY_FULL` / `OPPORTUNITY_ENDED` shown
  in plain language. **Connect does not check that learning is complete; `service.claim` does**:
  every learn module completed and an assessment passed, as the app requires.
- `FAILED_USER_CREATE` (400/502) on start_learn_app or claim means HQ refused to create the
  worker's mobile user in that app's project space (learn domain, or deliver domain for a claim).
  Shown as not retryable, naming the domain and the two usual causes on HQ: the project space lacks
  the `COMMCARE_CONNECT` feature flag, or Connect's API key for the opportunity belongs to an HQ web
  user who can't edit mobile workers there (`errors.HQUserNotCreated`).
- `POST /api/payment/confirm` `{"payments": [{"id": <payment uuid or id>, "confirmed": "true"|"false"}]}` — `confirmed` is a string.

**CommCare HQ** (the server is the host of the app's `install_url`, which must be https and on
`CONNECT_WEB_HQ_HOSTS`; with no install_url, `CONNECT_WEB_DEFAULT_HQ_URL`):

- `POST <hq>/oauth/token/` (form) `grant_type=password, client_id=CONNECT_WEB_HQ_CLIENT_ID, scope="mobile_access sync", username=<personalid username, lowercased>@<domain>.commcarehq.org, password=<PersonalID access token>` → about 15 minutes. Cached per (HQ server, domain) on the worker; a
  refreshed token is merged in under the worker's row lock after a re-read (the HTTP call is made
  outside the lock), so two domains refreshed at once both keep their tokens.

**HTTP** (`http.py`): one pooled `httpx.Client` per process (keep-alive, 50 connections / 20 kept
alive) and a separate one for Formplayer, so a page's several calls share TLS connections. Every
operation has a **total** budget (20 s; the connect timeout is 3 s; each attempt's timeout is cut to
what is left, and a retry starts only if there is time for it). Only GETs are retried (connection
errors, 502/503/504, and read timeouts except on Connect's list, which may legitimately take ~10 s
and gets one 18 s read); a POST is sent once.

### What labs caches (`cache.py`)

Namespaced per **pool worker** (the data is the worker's) with a generation counter in every key, so
`bump` drops everything at once. Redis is shared and unencrypted, so **tokens are never cached there**
(they stay in Postgres, encrypted), nor POST results, Formplayer responses or form state, nor errors
(except a 30-second "no released build"). A cache outage degrades to direct fetches, never to an
error.

| Entry                              | TTL     | Dropped by                                                               |
| ---------------------------------- | ------- | ------------------------------------------------------------------------ |
| `opps` (the worker's list)         | 60 s    | start learning, claim, confirm payment, a submitted form                 |
| `learn:<opp>` / `deliv:<opp>`      | 30 s    | start learning (learn); claim (both); confirm payment (deliv); a submit  |
| `target:<opp>:<kind>` (app target) | 10 min  | claim; an engine error or no released build                              |
| `build:<host>:<domain>:<app>`      | 5 min   | an engine error. Shared by all workers; "no released build" kept 30 s    |
| `awaiting:<opp>`                   | 5 min   | set by a submitted form: the opportunity page reads Connect, not cache   |
| `synced:<domain>`                  | 1 day   | when labs last asked Formplayer to `sync-db` the worker (see below)      |
| `warm:<host>:<domain>:<build>`     | 1 day   | shared: labs queued Formplayer's install of that build (see below)       |
| `apps`                             | 14 days | shared: apps of the active opportunities workers' lists showed           |
| `wa:<opp>`                         | 5 min   | a submitted deliver form; the worker's work areas (`work_areas.py`)      |
| `fam:<opp>:<hash>`                 | 10 min  | never; a found family's CommCare case id (`family_cases.py`), not a miss |

Within a request, values are memoised on the `WorkerSession` object, so nothing is fetched twice; a
15-second single-flight lock keeps the player and the progress poll from both fetching the list. A
miss in a cached list is checked once against a fresh list (a new invite shows at once). The claim
guard reads learn progress fresh. Learn and delivery progress are read concurrently.

## Settings

| Setting                             | Default                                           | Notes                                                            |
| ----------------------------------- | ------------------------------------------------- | ---------------------------------------------------------------- |
| `CONNECT_WEB_PERSONALID_CLIENT_ID`  | empty                                             | The PersonalID public client the Android app uses. Required      |
| `CONNECT_WEB_HQ_CLIENT_ID`          | empty                                             | The HQ OAuth client for mobile tokens. Required for HQ           |
| `CONNECT_WEB_FORMPLAYER_URL`        | empty                                             | The labs formplayer (`formplayer/`); empty = no form engine      |
| `CONNECT_WEB_FORMPLAYER_KEY`        | empty                                             | Signs every formplayer request (formplayer's `LABS_AUTH_KEY`)    |
| `CONNECT_WEB_DEFAULT_HQ_URL`        | `https://www.commcarehq.org`                      | HQ for an app with no `install_url`                              |
| `CONNECT_WEB_HQ_HOSTS`              | `www.`, `india.`, `eu.`, `staging.commcarehq.org` | The only hosts a worker's token is sent to                       |
| `CONNECT_WEB_ALLOWED_EMAILS`        | empty                                             | Non-staff labs sign-ins that may use Connect Web                 |
| `CONNECT_WEB_IDLE_TAKEOVER_MINUTES` | `60`                                              | When someone else's checked-out worker may be taken over         |
| `PERSONALID_SERVER_URL`             | `https://connectid.dimagi.com`                    | Shared with Labs Messaging                                       |
| `CONNECT_PRODUCTION_URL`            | `https://connect.dimagi.com`                      | Shared with the rest of labs                                     |
| `LABS_FIELD_ENCRYPTION_KEYS`        | —                                                 | Encrypts the pool's secrets and every token at rest              |
| `CONNECT_WEB_MEDIA_MAX_BYTES`       | 4 MB − 1 KB                                       | Largest photo; never above Formplayer's own limit                |
| `CONNECT_WEB_MEDIA_PROXY_MAX_BYTES` | 16 MB                                             | Largest app media file (image, audio, video) labs relays         |
| `CONNECT_WEB_WARM_APPS`             | `True`                                            | Pre-install builds in Formplayer's shared build cache            |
| `CONNECT_WEB_FORMPLAYER_WAKER`      | empty                                             | The function that wakes a sleeping Formplayer; empty = always on |
| `CONNECT_WEB_CANOPY_POOL`           | `ace/test-worker`                                 | canopy-web pool whose lease each checkout takes; empty = off     |

**Pre-warming builds** (`tasks.py`, formplayer patches `0010`–`0011`): the first time labs resolves
a newly released build it queues `formplayer.warm_app` on Celery (once per build per day), and the
hourly beat `connect-web-warm-apps` warms the apps workers' lists showed in the last two weeks (at
most 40). `manage.py connect_web_warm_apps [--domain D --app-id A | --build-id B] [--hq URL]` does
it by hand. A Formplayer without the endpoint answers 401 or 404 and is treated as "unsupported",
so labs runs on either. A sleeping Formplayer is left asleep (`engine_power.py`). The Celery worker
carries `CONNECT_WEB_FORMPLAYER_URL` / `_KEY` for this (`deploy/task-definitions/worker.json`).

An empty client id fails loudly (`NotConfigured`) before anything is sent — in particular before
a recovery that would rotate the worker's password.

## Access

Dimagi staff (labs' `is_dimagi_staff`: Django `is_staff` or a Dimagi sign-in), plus the emails
in `CONNECT_WEB_ALLOWED_EMAILS`. Labs has no feature-flag library (waffle was removed in the labs
simplification), so the opt-in is that env list. Everyone else gets a 403; anonymous visitors
go to the labs login.

A worker is held by at most one checkout (a database constraint). A labs user has at most one
**default** checkout -- the pages', and an MCP caller's that passes no handle; checking out a second
worker releases the first. An agent passes `holder` to `connect_web_checkout` and gets a **handled**
checkout: a `checkout` handle it passes to every later `connect_web_*` call. A labs user may hold any
number of handled checkouts, so concurrent agent sessions acting as one labs user (every ACE
session is ACE's labs user) no longer share, and silently switch, one slot (ace#3631). A call on a
handle whose checkout has ended fails `CHECKOUT_LOST`, naming who holds the worker now, and does
nothing as the worker. A worker held by any other checkout -- someone else's, or another of your own
-- can be taken over only after `CONNECT_WEB_IDLE_TAKEOVER_MINUTES` of inactivity, and the refusal
names the holder.

### One lock with canopy-web (`canopy_lease.py`)

The pool workers are the same PersonalID accounts ACE's device sessions sign in as, and those
check them out through canopy-web's capability pool (agent `ace`, capability `test-worker`, slots
`worker-1` … `worker-10`). Two locks on one account let a browser and an emulator sign each other
out, so canopy's lease is **the** lock and labs' own checkout follows it:

- **Every checkout takes the slot's lease** (`service.check_out`) -- a person at the picker or an
  agent through `connect_web_checkout`. The slot is found by phone (canopy's slot `phone` is the
  worker's number), else by name. The lease's holder reads `"<person> in connect-web"` for a
  person's checkout and `"<holder> (<labs user>) in connect-web"` for an agent's handled one; the
  labs user's email goes as `person`. The lease is taken before the worker's row lock (no
  transaction is held across the call) and released again if labs then refuses; a no-op
  re-checkout takes none; taking over an idle labs checkout releases its lease first.
- **Canopy refusing is `WORKER_HELD` with canopy's words**: a device session holds the worker
  ("worker-5 is held by ACE device session (ace@…)"), or it is reserved ("held for reservation
  'edesia-demo' …"). A reserved worker is checked out _for_ the reservation: the picker's button
  says "Use for edesia-demo", the MCP tool takes `reservation`; canopy checks the person is one of
  the reservation's holders.
- **Use keeps it**: the once-a-minute `touch` heartbeats the lease. If canopy let it go (idle 15
  minutes) labs takes it again; if canopy has since given the worker to someone else, the
  checkout ends and the call fails `CHECKOUT_LOST` naming them (a page goes back to the picker).
- **Ending a checkout releases it** (release, moving, take-over), after the ending commits.
- **The picker and `connect_web_workers` show canopy's word**: "In use on a device: …" (not
  offered), "Reserved: edesia-demo — reason, until …"; the tool adds per worker
  `canopy: {slot, reservation, held_by, held_elsewhere}` (null when the worker has no slot).
- **Canopy is never why a demo can't start.** With `CONNECT_WEB_CANOPY_POOL` empty, or no
  `CANOPY_SIGNING_KEY` / `CANOPY_BASE_URL`, nothing is sent. Canopy unreachable, a 5xx, the route
  missing, or canopy refusing labs itself (signature, site not allowed on the pool) is logged and
  the checkout goes ahead without a lease (nothing more is sent for 30 s; the next use retries).

The wire is `POST {CANOPY_BASE_URL}/api/sites/capability-leases`, a compact JWS signed with labs'
host-site key (the one its contact updates use), `typ` `canopy-capability-lease+jwt`, 60 s,
single-use `jti`; ops `list` (cached 30 s), `acquire`, `heartbeat`, `release`. Canopy must name
labs' site in the capability's `sites` and let it offer the agent.

The form player's JSON API (`api.py`: photo answers, sync, progress, …) acts as the default
checkout, unless the request carries an `X-Connect-Web-Checkout: <handle>` header: then it acts as
that handled checkout, exactly as the MCP tools do with `checkout`. That is how an agent uploads a
photo (which no MCP tool can) to a form it opened under its handle. Only the labs user's own open
handle resolves; anything else is refused with `CHECKOUT_LOST` / `CHECKOUT_UNKNOWN` (409).

## Adding a pool worker

The worker must already exist in PersonalID with a backup code, on a `+7426` demo number, and
have been invited to at least one opportunity (so connect-id skips the integrity check).

```bash
# Secrets from the environment...
CONNECT_WEB_BACKUP_CODE=... CONNECT_WEB_PIN=... \
  python manage.py connect_web_add_worker --phone +74260000001 --name "Test Worker 1"
# ...or a hidden prompt (no env), or stdin: line 1 backup code, line 2 PIN
python manage.py connect_web_add_worker --phone +74260000001 --name "Test Worker 1" --stdin < secrets.txt
```

Secrets are never taken on the command line. Running it again for the same phone updates the
worker; a new backup code also resumes a sign-in paused by a rejected code. Django admin
(Connect Web › Pool workers) does the same; its backup-code and PIN fields are write-only.

## Security notes

- The pool's backup codes and PINs, the PersonalID password and every token are
  `EncryptedTextField`s on `PoolWorker` (Fernet, `LABS_FIELD_ENCRYPTION_KEYS`). None appears in a
  repr, a str, an admin form, a page, a log line or the cache; errors carry only an HTTP status and
  an `error_code`.
- **The browser never sees a PersonalID or HQ token.** Pages render data labs fetched; the form
  player talks only to labs' API, which adds the HQ token, HQ username, domain and build id itself.
- Releasing a session ends it and forgets its form sessions; the worker's password and tokens stay
  on the worker for the next checkout (they are the worker's, like a phone's). Saving a new backup
  code in the admin resumes a paused sign-in.
- A worker's PersonalID token is only ever sent to PersonalID, to `CONNECT_PRODUCTION_URL` and to
  an allow-listed https HQ host.
- Tests run entirely against `tests/fakes.py`; nothing in the suite can reach a real server.

## The form player

`connect_web:form_entry` (`/connect-web/opportunities/<opp>/form/<learn|deliver>/`) runs the
opportunity's learn or deliver app. "Start learning" (Connect's `start_learn_app`, which creates the
worker's HQ user) goes straight on to it; "Continue learning" and "New visit" open it directly.
Deliver needs a claim (the service refuses otherwise).

```
browser (React, static/connect_web)  --JSON, CSRF-->  labs api.py  --signed-->  Formplayer (labs mode)  -->  CommCare HQ  ~~async~~>  Connect
```

### The engine contract (Formplayer `docs/labs-mode.md`, `auth/LabsAuthFilter.java`)

- `POST <CONNECT_WEB_FORMPLAYER_URL>/<endpoint>`, JSON. `X-Labs-Signature` (v1) = padded base64
  HMAC-SHA256(`CONNECT_WEB_FORMPLAYER_KEY`, the exact body bytes sent); for `answer_media`, of the
  multipart's `application/json` part (`answer`), the file part unsigned. `X-Labs-HQ-Token` = the
  worker's HQ token (`service.hq_token`), fresh each request.
- **Signature v2**, sent alongside v1: `X-Labs-Timestamp` (unix seconds) and `X-Labs-Signature-V2` =
  base64 HMAC-SHA256(key, `"v2\n" + "POST" + "\n" + "/<endpoint>" + "\n" + ts + "\n" +
sha256hex(hq token) + "\n" + <the X-Labs-HQ-Host value, or ""> + "\n" + <the signed bytes>`) — so a
  captured request can't be replayed later, aimed at another endpoint, or reused with another token
  or HQ server. Formplayer verifies v2 when present (±300 s) and falls back to v1 alone only while
  configured to; labs sends both, so either side can deploy first. `formplayer.sign_v2`; the test
  vector is pinned in `tests/test_foundation.py`.
- Time budgets (one attempt each): navigate and `sync-db` 75 s (they may restore the worker and
  install the app), `submit-all` 60 s, everything else 30 s. The player gives up at 80 s / 35 s with
  a retryable error, so a hung request never blocks its queue.
- Every body has `username` (the HQ username) and `domain`, set by `formplayer.Formplayer` after
  anything else, so a caller can't change them; `restoreAs` is always dropped.
- **`app_id` is the released build id**, not Connect's `cc_app_id`: `resolve_build_id` reads
  `GET <hq>/a/<domain>/apps/download/<cc_app_id>/media_profile.ccpr?latest=true` (no auth) and takes
  the id from the `PostURL` property (`/receiver/secure/<build_id>/`); cached 5 minutes per (HQ,
  domain, app). No release → "no released build" (`NO_RELEASED_BUILD`).
- Formplayer reports most failures as HTTP 200 `{"status": "error", "exception": ...}`: a lost form
  session ("Could not find form with id") becomes `SESSION_EXPIRED` (410, "start the form again");
  any other is shown as "The form engine reported a problem: <its text, cut short>". 401 is a key
  mismatch (`ENGINE_AUTH_FAILED`), 423 a per-user lock (`ENGINE_BUSY`, retryable). A `submit-all`
  HQ refused is a normal result (`status: "error"`, `notification.message`), shown with "nothing
  was saved, try again".

### The API (`api.py`; all JSON; POST + CSRF except progress)

| Route (`/connect-web/api/opportunities/<opp>/…`)                                          | Formplayer endpoint                                                                  |
| ----------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| `<kind>/navigate/` `{selections[], offset?, search_text?, cases_per_page?}`               | `navigate_menu_start` (no selections) / `navigate_menu`                              |
| `<kind>/details/` `{selections[]}` (ending in the case id)                                | `get_details` (response key `details`)                                               |
| `<kind>/answer/` `{session_id, ix, answer}`                                               | `answer`                                                                             |
| `<kind>/answer-media/` multipart `session_id, ix, file` (JPEG/PNG by magic bytes, ≤ 4 MB) | `answer_media`                                                                       |
| `<kind>/new-repeat/`, `<kind>/delete-repeat/` `{session_id, ix}`                          | `new-repeat`, `delete-repeat`                                                        |
| `<kind>/change-locale/` `{session_id, locale}`                                            | `change_locale`                                                                      |
| `<kind>/submit/` `{session_id, answers{ix: answer}, meta_location?}`                      | `submit-all` (`prevalidated: true`)                                                  |
| `<kind>/sync/`                                                                            | `sync-db`                                                                            |
| `progress/?kind=learn\|deliver` (GET)                                                     | — (Connect progress of that kind, fresh: the post-submit poll)                       |
| `<kind>/media/?path=jr://file/...` (GET)                                                  | — (the app's media file, from HQ: see [Media](#media-images-audio-video-menu-icons)) |

Scoping: the opportunity must be in the worker's own list; domain, HQ username, build id and token
come from `formplayer.target_for` (cached 10 minutes in the worker's namespace; the form page fills
it, so the first navigation makes no Connect call). A form session id is accepted only if a
navigation in the same checkout opened it for the same opportunity and kind — a `FormSession` row,
not the Django session (which every request re-saves whole, so a second tab could write back a copy
without the first tab's form). A request whose `Content-Length` is over the limit (2 MB JSON; the
photo limit plus 64 KB for an upload) is refused with 413 before its body is read — the API views
run the CSRF check themselves, after that check, because the middleware reads a multipart body.
Player calls also keep the checkout's last-used time fresh (at most one write a minute). Inputs are
validated (`formplayer.clean_*`): form index syntax,
menu path items, answer shapes and sizes, `meta_location` ranges, time zone. Errors are
`{"error": {code, message, retryable}}` with 400 / 403 / 409 / 410 / 502 / 503.

### The player (`static/connect_web`)

- **Layout: one screen per question, as on the phone.** A `field-list` group is one screen (the app
  author's way of saying "these together"); a plain group's questions are screens of their own,
  titled with the group's caption; a repeat (its instances and "add another") is one screen. Sticky
  Back / Next; Next refuses to pass an unanswered required question; a final "ready to submit"
  screen. "Show all questions" switches to one scrolling page (remembered per device).
- Questions (`tree.widgetFor`): text, phone/`numeric`, int, long, decimal, date, time, datetime,
  select (big radio rows), `minimal` select (dropdown), `combobox` (and any select over 30 choices:
  type to search), multi-select, labels with markdown (escaped, then a few tags), groups, field-lists,
  repeats (add / remove), geopoint (`navigator.geolocation`, or placed on a map: see [Maps](#maps-case-lists-geopoints-work-areas)), photo (`capture=environment`, shrunk
  in the browser to fit Formplayer's 4 MB), barcode as text. **Signature, audio, video and document
  upload say "can't be captured on the web yet"**; if one is required the form says it can't be
  submitted here. Case search (`type: "query"`) and multi-select case lists aren't supported yet.
- Irrelevant questions are simply absent from Formplayer's tree, so the tree is shown as sent and
  replaced after every answer; the player keeps its place by form index. Text is saved 0.7 s after
  typing stops (and on blur); everything else on change; requests go one at a time.
- Required and constraint errors show inline; submit-all validation errors jump to the first.
- **Submit** asks the browser for its location and sends it as `meta_location` ("lat lon alt
  accuracy"). Denied on a deliver form → a warning that the visit may be flagged "GPS missing", with
  "Try again" / "Submit without location"; a learn form just submits. Success shows HQ's message,
  then returns to the opportunity page with `?submitted=<kind>`, which says "Submitted — waiting for
  Connect to process" and polls `progress/` (3 s … 60 s, about three minutes) against the numbers the
  player saw before submitting, reloading once Connect shows the form.
- States: loading skeletons, retry on network errors, engine not configured (server-rendered and
  from the API), session expired ("Start the form again"), offline banner, leave-form confirm.

### Media (images, audio, video, menu icons)

Formplayer reports an app's media as the form's own `jr://file/...` paths: `caption_image`,
`caption_audio`, `caption_video` and `help_*` on a question (`PromptToJson`), `imageUri` /
`audioUri` on a menu command, and `![alt](jr://file/...)` inside `caption_markdown`. HQ Web Apps
maps a path through the app document's `multimedia_map` to `/hq/multimedia/file/<type>/<id>/<name>`
(`cloudcare/js/formplayer/app.js`, `resourceMap`); labs has no HQ web session, so `media.py` reads
the same map from the build the worker runs:

- `GET <hq>/a/<domain>/apps/download/<build_id>/media_suite.xml` (no auth, like the media profile):
  each resource's local location (`./commcare/image/x.png` = `jr://file/commcare/image/x.png`) and
  remote one. Only a remote location on the same HQ server under `/hq/multimedia/file/` is kept.
  Cached a day per (HQ, domain, build) in the shared cache — a build never changes.
- `GET <hq>/hq/multimedia/file/<type>/<id>/<name>`: public on HQ, immutable (the id names one file).

The player asks `GET /connect-web/api/opportunities/<opp>/<kind>/media/?path=jr://file/...`
(`api.MediaView`): scoped like every API call (the worker's opportunity; deliver needs a claim),
the type chosen by labs from the extension and HQ media type (images, audio, video; anything else
is a 404), at most `CONNECT_WEB_MEDIA_PROXY_MAX_BYTES` (16 MB; 413 past it), `nosniff` and a
sandboxing CSP (an SVG can't run as a page on labs' origin), `Cache-Control: private, max-age=600`
(the URL names a path, not a build, so a new release shows within minutes) and the multimedia id
as ETag (a revalidation is a 304 with no HQ call), single `Range` requests
(Safari plays video only with them). No credential is involved anywhere. The player shows images
under the caption (outside the label), `<audio>` / `<video>` controls, help media inside "Help",
menu icons in place of the folder icon, and markdown images only for `jr://file` paths (an
`http(s)` image becomes a link; nothing is loaded from a third party). Not yet: case-list image
columns, and media on select choices (Formplayer sends choices as text only).

### Restore freshness

Formplayer keeps each worker's restored case data between requests and re-reads HQ only when asked,
so cases created elsewhere (a phone, another tool, a case another worker changed) would stay stale
until a new app build. Labs asks: the player's **first navigation after a page load** carries
`start: true`, and if labs hasn't synced the worker in that domain for 10 minutes — or doesn't know
(a cold cache counts as stale) — it calls Formplayer `sync-db` first. Best effort: a failed sync is
logged and the player carries on with what Formplayer has. A successful sync (also the manual
`<kind>/sync/`) is recorded in the cache (`synced:<domain>`).

Not verified against a real Formplayer yet (none is deployed): the request/response shapes come from
its source and are pinned in `tests/fixtures/formplayer_responses.json`.

## Maps (case lists, geopoints, work areas)

Parity with the phone's `EntityMapActivity` / `GeoPointMapActivity` and Connect microplanning's
work areas. The map is **Leaflet** (`static/connect_web/mapview.tsx`), loaded with `import()` only
when a map shows: its chunk is ~43 KB gzipped, against ~450 KB for the mapbox-gl labs' dashboards
use; it needs no WebGL (a low-end phone still gets a map) and no `blob:` workers for the CSP, and
HQ Web Apps' case-list map is Leaflet too. Tiles: Mapbox raster streets + satellite (a layer
switch) with labs' `MAPBOX_TOKEN` — passed to the page only if it is a public `pk.` token, as every
labs map page already ships it — else OpenStreetMap's own tiles. Tiles are images (`img-src https:`)
and the token-less API is labs', so `utils/csp.py` needs nothing new. Everything that decides what
is drawn is pure and unit-tested: `geo.ts` (`geo.test.js`), and its server copy `geo.py`.

**Which columns are the map's** (`geo.mapFields` / `geo.map_fields`), as the phone reads its detail
(commcare-android `gis/EntityMapUtils.kt`):

| The phone's template form | In Formplayer's case list                         | Connect Web                                              |
| ------------------------- | ------------------------------------------------- | -------------------------------------------------------- |
| `address`                 | `styles[i].displayFormat == "Address"`            | the location ("lat lon [alt acc]"; lat and lon are read) |
| `address-popup`           | `displayFormat == "AddressPopup"`                 | the selected case's subtitle (as HQ Web Apps' map)       |
| `geo_boundary`            | **dropped** — `Style` has no case for it (`null`) | the column whose every value is a ring or WKT polygon    |
| `geo_boundary_color_hex`  | dropped likewise                                  | the column whose every value is `#RRGGBB` / `#AARRGGBB`  |

A boundary is the phone's (and Connect's `bounding_box`) "lat1 lon1 lat2 lon2 …" ring — three
vertices at least, closed if open — or WKT `POLYGON` / `MULTIPOLYGON` in lon-lat order (Connect's
`bounding_box_wkt`). Because Formplayer drops the boundary forms, the column is found by content,
preferring a header that says so. A list with no `address` column but a column headed "GPS",
"Location", "Centroid"… whose every value is a point is mapped from it too.

- **Case list map view.** A list with a location or boundary column gets a **List / Map** toggle
  (the list stays the default and the accessible fallback; the choice is remembered per device).
  The map loads the list's first 100 cases with the same search (Formplayer's largest page; the
  phone maps every case), pins clustered on a 64 px grid above 25 pins, boundaries filled in their
  colour, the worker's position on request ("My location": a watch, ended when the map closes). A
  pin or an area selects its case; the card under the map has **Open**, which does what tapping the
  case's card does (details → Continue).
- **Geopoint map picker.** Besides "Use my location", **Pick on map**: tap to place the point, drag
  the pin, "Move to my GPS"; the live GPS fix shows with its accuracy circle. **Use this point**
  answers `[lat, lon, altitude, 10]` — the phone's map picker records a map-picked point with
  accuracy 10 and the altitude it had (`GeoPointMapActivity`), so an app's accuracy check sees what
  it would on Android.
- **My work areas** (the Deliver tab, once claimed). Connect pushes each work area assigned to the
  worker to HQ as a `work-area` case they own (`microplanning/serializers.py`), so it is in their
  restore. `work_areas.py` reads it from there — `GET <hq>/a/<domain>/phone/restore/?version=2.0
&skip_fixtures=true&device_id=connect-web-labs-work-areas` with the worker's own HQ token (never
  from the browser; a device id of its own, so Formplayer's and a phone's sync state are untouched),
  at most 40 MB, DTDs refused — and keeps the open `work-area` cases: name, `wa_status`, centroid,
  outline (`bounding_box_wkt`, else `bounding_box`), expected visits, buildings, ward / LGA / state.
  `GET /connect-web/api/opportunities/<opp>/work-areas/` (`?fresh=1` skips the 5-minute cache) feeds
  the map: polygons coloured by status, labelled at their centre, a status legend with counts, a
  List view. Nothing shows when there are none. **Open in the app** goes to the deliver player with
  `?case=<id>`, which walks the app's menus (not forms, two levels, at most 12 navigations) for the
  case list that holds the case and opens it there; Connect's mobile API has no work-area endpoint,
  and Formplayer none that lists cases by type.
- **`work_area_update`** (Connect's `form_receiver/processor.py`: `work_area_id`, `status`,
  `reason`, `photo_evidence` naming one of the form's attachments) needs nothing of its own: the
  photo goes through `answer_media`, Formplayer stores it under a generated name and answers the
  question with that name, and submits the file under it — so `photo_evidence` matches by
  construction (pinned in `tests/test_maps.py`).
- **MCP.** A case-list screen says which columns its map reads (`map`), and each row carries its
  `location` [lat, lon] and `boundary` (centre, vertex count, a 24-vertex outline, colour);
  `connect_web_work_areas(opportunity_id)` lists the work areas.

- **A surface's look.** The maps are the same on every surface: the data hooks in `maps.tsx`
  (`useCaseMap`, `usePointPicker`, `useWorkAreas`, `useFix`) and the drawing in `mapview.tsx`.
  What differs is a `MapLook` (pin, cluster, selection and GPS colours, pin sizes, the label
  class, the frame class): connect-default draws with `DEFAULT_LOOK`, unchanged. Aiki
  (`static/connect_web/aiki/AikiMaps.tsx`, styles `akmap-` in `aiki/aiki.css`) draws People's map
  view, the location question's "Pick on the map" and Today's work areas with `AIKI_LOOK`: its
  palette (work-area statuses too), Noto Sans, round pins sized for a thumb, Leaflet's controls as
  Aiki controls, a Map / List switch, and the selected person or area as an Aiki card.

Not yet, against Android: the map shows the first 100 cases (the phone shows all); the phone's
`geo_points` / `geo_points_colors_hex` extra points; a terrain/hybrid layer (map and satellite
only); custom marker icons from an `image` column; reading the boundary column by its template form
(needs Formplayer to send it — `Style` would have to keep `geo_boundary`).

## Messaging and notifications (`messaging.py`, `inbox.py`, `static/connect_web/inbox`)

Connect Web is a PersonalID messaging **client**, exactly like the phone, so it works with any
message server (labs' own `connect_labs/messaging`, Open Chat Studio, Connect). The full contract
is `messaging.py`'s docstring; in short:

- `sync` (at most once per `SYNC_MIN_SECONDS` per worker): `retrieve_notifications` +
  `retrieve_messages` with the worker's token → `MessageChannel` / `ChannelMessage` /
  `WorkerNotification`, then `update_notification_received` and `update_received` (the receipt the
  message server hears). connect-id only returns what was not acknowledged, so labs keeps it.
- A channel's key is fetched from the channel's own `key_url` with the worker's token (only for a
  channel with consent, an https URL, retried at most once a minute after a failure) and stored
  **encrypted at rest** on the channel row. Messages are stored as the ciphertext PersonalID relayed
  (encrypted again at rest) and decrypted only to answer a read. Nothing goes to Redis but the throttle.
- `send` encrypts (AES-256-GCM, `connect_labs.messaging.crypto`) and posts `send_message` with a
  browser-made uuid, so a retry is never sent twice; `set_consent` posts `update_consent` and then
  fetches the key; `attachment` streams `messages/<id>/attachments/<id>/` (capped at 2.5 MiB) and
  decrypts it; it is served `nosniff` + `sandbox`, inline only for png/jpeg/gif/webp/audio/video.
- The browser never sees a token, a key or a ciphertext. The Inbox (`/connect-web/inbox/`) polls
  (15 s list, 8 s conversation, exponential backoff to 2 min on failure, nothing while the tab is
  hidden: `poller.ts`); the top bar's badge is a small React-free bundle (`connect-web-badge`).
  Notifications deep-link by their `action` to the opportunity's tab (`messaging.ACTION_TABS`).
- No push: the web has no FCM, so a message shows on the next poll.
- **Cards** (connect-id `format: card-html`, what labs messaging sends for an agent's fenced
  ` ```card-html ` block, `messaging/canopy_bridge/cards.py`): the message's attachment named
  `index.html` is a small web page, and its text (`rich_text`) is the caption. `_message_out` gives
  `format` and `card: {attachment_id}`; the Inbox shows the caption and frames the page inline from
  the attachment endpoint, which serves a card's page (and only that) as HTML with an enforced
  policy (`inbox.CARD_CSP`): `sandbox allow-scripts` with no `allow-same-origin` (an opaque
  origin), no network, no forms, framable by labs only, and one script allowed by its hash — the
  height reporter labs appends, which posts `{type: 'cw-card-height', height}` so the frame is as
  tall as the card. The card's own scripts never run. A card that never reports its height (a
  failed fetch, an expired attachment) is replaced by "This card couldn't be shown here" with a
  link; the channel list previews it with a card icon (`last_message.kind: "card"`).

MCP: `connect_web_messages_channels`, `connect_web_messages_read(channel)`,
`connect_web_messages_send(channel, text)`, `connect_web_messages_consent(channel, consent)`
(a channel by id or exact name; each syncs first).

## Surfaces (`surfaces.py`)

The worker pages render through a _surface_, a whole look over the same backend (views, service,
api.py, inbox.py). `surfaces.templates(request, "<page>.html")` returns
`connect_web/<surface>/<page>.html`, then the default surface's template as a fallback. Choosing one:
`?surface=<id>` on any page (remembered for the browser's session; `?surface=default` forgets it),
then the session (`?surface=connect-default` pins the default even where another is configured),
then `surfaces.configured_surface`, then the default. The player and Inbox configs carry `surface`.

**Configured surfaces** live in labs Settings, namespace `connect_web` (`{"surface": "<id>"}`), on two
layers: an **opportunity** (by its numeric Connect id) and a **person** (their labs username, which
wins over the opportunity's). A page with an opportunity in its URL reads that opportunity's; a page
without one (the home list, the Inbox) reads the first of the worker's active opportunities that has
one. Only Dimagi staff may change it (`surfaces._check_writer`). Set it at
`/labs/settings/opportunity/<id>/` (a select), with `connect_web_surface_set(surface, opportunity_id |
username)`, or with `labs_config_set(namespace="connect_web", ...)`; every change is attributed and
undoable (`labs_config_undo`). A stored surface that no longer exists, or a failed read, draws the
default.

| Surface           | What it is                                                                                                                                                                                   |
| ----------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `connect-default` | The default: a replica of CommCare Android's Connect and CommCare screens (`templates/connect_web/connect-default/`, `static/connect_web/connect-default/`, CSS scope `.cw-connect-default`) |
| `aiki`            | A worker app designed from the worker's day (`templates/connect_web/aiki/`, `static/connect_web/aiki/`)                                                                                      |
| `sprouts`         | A custom app with routes of its own (`x/sprouts/`); choosing it sends the worker's home to its entry page                                                                                    |

### aiki: Start visit, menu icons, quick questions

- **Start visit** on a family (Today's next visits, Visits) opens the deliver player at
  `?family=<entity key>&name=<name>`. Connect's delivery `entity_id` is computed by the app's form,
  not the CommCare case id, so the player (only a skin with `opensFamilies`) asks
  `POST api/opportunities/<opp>/deliver/family-case/` `{family, name}` → `{case_id}`:
  `family_cases.py` reads the worker's restore (as `work_areas.py` does) and finds the case whose
  name or property is the key, or which spells it as two of its values (`concat(child_name,
mothers_phone_number)`), or the only case with the family's name — never a guess between two.
  The player then walks the menus to the case as `?case=` does and goes on to its form; no case
  shows the app's menu with "Couldn't find <name> in the app".
- **Menu tiles** show the app's own menu image (an image that fails shows the icon), else an
  icon per kind of module (`logic.ts` `menuIcons`), never the same one twice on a menu.
- **Quick questions** in a conversation: `GET api/aiki/asks/` (`worker_day.quick_asks`, read after
  the page draws, from the same cached reads Today makes) — the next family's visit, a payment to
  confirm or still owed, a visit to fix, learning not finished — plus "stock running low" from the
  conversation itself; generic questions fill the rest (`logic.ts` `chipsFor`).

### Aiki's languages: English and Hausa

Aiki's own interface words (not an app's questions, which keep the app's own languages and the
form's language switch) come in English and Hausa (`ha`). **The Hausa strings need native-speaker
review**: they are a careful first draft, and Lily Olson's team has been asked who writes the Hausa.
Until then treat every Hausa line as provisional.

| File                                    | What it is                                                                                                |
| --------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| `aiki_strings.py`                       | **The strings file**: one row per key, English and Hausa side by side, the reviewer's notes at the top    |
| `templatetags/aiki_tags.py`             | `{% ak "key" name=value %}`, `{% akn "key" count %}`, `{% ak_date %}`, `{% ak_lang %}`, the switch's link |
| `static/connect_web/aiki/strings.json`  | The browser's copy, generated: `python -m connect_labs.connect_web.aiki_strings > …/aiki/strings.json`    |
| `static/connect_web/aiki/strings.ts`    | `t(key, values)` / `tn(key, count)` for the player, the maps and messages                                 |
| `templates/connect_web/aiki/_lang.html` | The switch on Today and a job's page: the other language, named in itself                                 |

Which language (`aiki_strings.language_for`): `?lang=ha` / `?lang=en` on any page (remembered for the
browser's session), else the one remembered, else the phone's own language (its `Accept-Language`:
the first of English or Hausa it lists), else English. The page says it in `<html lang>`, which the
scripts read. A line missing in Hausa falls back to English; `tests/test_aiki_strings.py` and
`static/connect_web/aiki/strings.test.js` check that every Hausa key has an English one, that the
placeholders match, that the JSON is current and that every key a template or script uses exists.
connect-default is never translated (it is the Android app's English).

### connect-default: the Android replica

`connect-default` is a replica of CommCare
Android 2.65's Connect (PersonalID) screens: layout, spacing, colours, Roboto type, the app's own
icons (`static/connect_web/connect-default/icons.json`, converted from its vector drawables) and its
wording (quoted from commcare-android `res/values/strings.xml`). Each template names the layout it
copies. Web tooling (who is being acted as, "Switch worker", custom-page links such as Sprouts)
sits outside the app column and is not part of the replica.

- **Connect home** (`opportunities.html`; `connect_job_list_item.xml`): sections _In Progress_,
  _New Opportunities_ and _Completed / Expired Opportunities_, each card with its expiry date and
  the learn/delivery progress ring.
- **Opportunity** (`opportunity.html` + `_opp_*.html` partials; `views.android_screen` picks the
  screen). The `?tab=` keys stay stable, because the player's back link, the action redirects and
  messages land on them:

  | `?tab=`    | Screen (Android layout)                                                                                                   |
  | ---------- | ------------------------------------------------------------------------------------------------------------------------- |
  | `about`    | job intro (`fragment_connect_job_intro`), the default for an untouched invite; CTA starts learning                        |
  | `learn`    | learning progress (`view_connect_learn_progress`), or learn-complete once learning is done                                |
  | `claim`    | learn-complete with the certificate (`view_connect_learn_complete`); its CTA claims                                       |
  | `deliver`  | delivery Dashboard (`fragment_connect_delivery_dashboard`), the default once claimed; the work-areas map mounts here      |
  | `payments` | Payment (`fragment_connect_delivery_payment`): Earned / Transferred, "Received" / "Revert" dialogs POST `confirm_payment` |
  | `visits`   | Visits per payment unit; `&unit=<key>[&status=approved\|rejected\|pending]` is the visit list                             |
  | `more`     | More: tasks, Revisit Learning                                                                                             |

  A delivery tab asked for before a claim falls back to the stage's own screen. The data-testid
  `cw-tab-<key>` names the tab asked for.

- **Navigation drawer** (`base.html`): Opportunities, Messaging and Notifications. The phone's
  CommCare Apps, Work History, Manage Profile and About CommCare have no web equivalent and are
  left out.

## Present mode (`present.py`)

For showing Connect Web on a laptop or a projector: `?present=1` on any Connect Web page turns it on
for the browser's labs session (`?present=0`, or the "Exit present mode" link, turns it off). A page
opened in the window is then a shell (`templates/connect_web/present.html`): a phone (390 x 844
CSS px) with a status bar (live time, signal, wifi, battery), centred on a soft branded background
and scaled to fit a short screen, whose screen is an iframe of the page itself. Inside the frame
every page is exactly the phone layout (media queries included); the shell keeps the address bar
and title on the page the phone shows, so a reload stays put. Below 768 px wide the frame fills the
window with no phone around it. A request is the frame's when the browser says so
(`Sec-Fetch-Dest: iframe`) or carries `cw_frame=1`; only then, and only in present mode, is the page
framable (`X-Frame-Options: SAMEORIGIN`). The JSON API is never wrapped.

## Driving Connect Web without a browser

`engine.py` is the one server-side path to the form engine. The browser player's API (`api.py`), the
MCP tools and the journey check all go through it, so what one proves the others do too:
`engine.run` resolves the app target from the worker's own list (`formplayer.target_for`), signs the
client with the worker's HQ token, and drops the target after an engine error; `record_form_session`
/ `form_session` keep the `FormSession` scoping table. A form driven without a browser also keeps its
latest question tree on its `FormSession` row (`last_tree`, encrypted: it holds answers), because a
submit sends every answer and such a caller holds no tree of its own. `screens.py` is the minimal
Python port of the player's reading of Formplayer's JSON (`state.ts` `screenFromNavigation`,
`tree.ts` `widgetFor`): menus, case lists and forms rendered compactly for an agent.

### The MCP tools (`mcp_tools.py`)

On labs' MCP server (`/mcp/`), for the same people as the pages (`access.can_use`; never a
restricted "no user visit data" call). They act as the worker of **the caller's checkout**: the
handled checkout named by `checkout` (an agent passes `holder` to `connect_web_checkout` and gets
one; every tool below except `connect_web_workers` takes `checkout`), else the labs user's default
checkout — the same `WorkerSession` the pages use, so a checkout made by an agent shows on the
worker picker. Agents should always use a handle: every ACE session acts as one labs user, and
without handles they share one default slot (ace#3631; § Access). Results never carry a token, a domain or a build id, nor an HQ username outside the form
instance XML below. Writes (checkout, release, start learning, claim, confirm payment, submit,
discard) are rate-limited and argument-logged like
every MCP write.

| Tool                                                                                 | Does                                                                    |
| ------------------------------------------------------------------------------------ | ----------------------------------------------------------------------- |
| `connect_web_workers()`                                                              | The pool, who holds each worker, and canopy's word (`canopy`)           |
| `connect_web_checkout(worker, take_over=false, holder?, checkout?, reservation?)`    | Act as a worker; `holder` → a handle; takes canopy's lease too          |
| `connect_web_release(checkout?)`                                                     | Stop acting as them (that handle, else your default checkout)           |
| `connect_web_opportunities()`                                                        | The worker's opportunities: stage and progress                          |
| `connect_web_opportunity(opportunity_id)`                                            | Learn modules, assessments, `can_claim`; deliveries and payments        |
| `connect_web_start_learning(opportunity_id)`                                         | Connect's `start_learn_app`                                             |
| `connect_web_claim(opportunity_id)`                                                  | Claim (refused until learning is complete, as the app does)             |
| `connect_web_confirm_payment(opportunity_id, payment_id, confirmed=true)`            | Confirm or dispute a payment                                            |
| `connect_web_form_open(opportunity_id, app_kind)`                                    | Open the learn/deliver app: the first screen (resyncs the worker first) |
| `connect_web_form_select(opportunity_id, app_kind, selection, path, page?, search?)` | Pick a menu item / case / case-list action on the screen at `path`      |
| `connect_web_form_answer(session_id, ix, answer)`                                    | Answer a question; the form as it is now, or why it was refused         |
| `connect_web_form_repeat(session_id, ix, action)`                                    | Add (`add`) or remove (`delete`) a repeat instance                      |
| `connect_web_form_submit(session_id, location?)`                                     | Submit with every answer the form holds: HQ's message or the errors     |
| `connect_web_form_instance(session_id)`                                              | The open form's instance XML (read-only; never submits)                 |
| `connect_web_form_discard(session_id)`                                               | Close the form without submitting it                                    |
| `connect_web_work_areas(opportunity_id, fresh?)`                                     | The worker's Connect work areas: status, centroid, outline, counts      |

A screen is `{"screen": "menu" | "case_list" | "form" | "unsupported", "path": [...], ...}`. A menu's
`items` and a case list's `rows` / `actions` each carry a `select` value: pass it with the screen's
`path` to `connect_web_form_select`. A form has `session_id` and `questions`, each with `ix`,
`label`, `type` (the player's widget: text, int, decimal, date, select, multiselect, geo, …),
`required`, `answer`, `answer_format`, `choices` (`[{value, label}]`, 1-based), and `error` when
refused; plus `required_unanswered` and any `repeats`. A select may be answered by its number or its
label. Photos, signatures, audio and case search are not supported through MCP (nor on the web, for
the last three).

**Worked example — a Learn module, answered and submitted:**

```text
connect_web_workers()                     → {"workers": [{"worker_id": 4, "name": "ACE Test 4", "state": "available"}, …]}
connect_web_checkout(worker="ACE Test 4", holder="ace journey check")
                                          → {"checked_out": "ACE Test 4", "worker_id": 4, "checkout": "9c1e…", …}
# every call below also passes checkout="9c1e…" (omitted for brevity)
connect_web_opportunities()               → {"opportunities": [{"opportunity_id": "3f2a…", "name": "Malaria nets", "stage": "learn", "progress": "1/2 modules", …}]}
connect_web_start_learning(opportunity_id="3f2a…")       # once, if the invite isn't accepted yet
connect_web_form_open(opportunity_id="3f2a…", app_kind="learn")
  → {"screen": "menu", "path": [], "items": [{"select": "0", "label": "Module 1: Intro"}, {"select": "1", …}]}
connect_web_form_select(opportunity_id="3f2a…", app_kind="learn", path=[], selection="0")
  → {"screen": "menu", "path": ["0"], "items": [{"select": "0", "label": "Lesson"}, {"select": "1", "label": "Assessment"}]}
connect_web_form_select(opportunity_id="3f2a…", app_kind="learn", path=["0"], selection="1")
  → {"screen": "form", "session_id": "6a0c…", "questions": [
       {"ix": "0", "label": "Welcome", "type": "label", …},
       {"ix": "1", "label": "Which net is treated?", "type": "select", "required": true,
        "choices": [{"value": 1, "label": "Blue"}, {"value": 2, "label": "White"}], "answer": null}, …],
     "required_unanswered": ["1"]}
connect_web_form_answer(session_id="6a0c…", ix="1", answer="Blue")     # or answer=1
  → {"accepted": true, "form": {… "required_unanswered": []}}
connect_web_form_submit(session_id="6a0c…")
  → {"submitted": true, "message": "Thanks for submitting …", "next": "… read connect_web_opportunity …"}
connect_web_opportunity(opportunity_id="3f2a…")                         # a minute later: progress moved
connect_web_release()
```

Submitting is real: the form reaches CommCare HQ and Connect as if from the phone. Use a test
opportunity.

**Reading a form's instance without submitting it.** `connect_web_form_instance(session_id)` returns
`{session_id, opportunity_id, app_kind, xmlns, instance_xml}`: the XML Formplayer holds for the open
form right now (its `get-instance`, irrelevant nodes left out), with the answers, case blocks and
`meta` (`instanceID`, `timeStart`, `userID`, and the worker's HQ `username`, which can name the
domain and which Connect needs to attribute a submission). It is the form as a submit would send it
before finalising, so `timeEnd` is empty and a photo answer is the file name Formplayer gave it. It
never submits and the form stays open. `connect_web_form_discard(session_id)` then closes it without submitting: labs forgets the
session (answer, submit and instance on it say "start the form again"); Formplayer's own copy is
never sent anywhere, since only `connect_web_form_submit` sends a form to HQ.

## Custom pages: the headless API (`headless.py`) and Sprouts

Connect Web can carry a fully custom UI that still reads and writes a Connect opportunity's
CommCare app as the checked-out worker. Underneath is a headless JSON API over `engine.py` (the
one server-side path to Formplayer), with the player API's scoping (the worker's own opportunity,
a claim for deliver, server-chosen user / domain / build / token), CSRF, the 2 MB body limit and
plain-language errors (404 for a menu, form or question the app doesn't have):

| Route (`/connect-web/api/opportunities/<opp>/<kind>/…`)                                 | Does                                                                                                                                                                                                                                                                                                                                                                                     |
| --------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `cases/` `{module, form?, fresh?}`                                                      | Walks the menus by label to the module's case list (through the follow-up `form` when the module shows forms first), reads every page (100 a page, at most 50) and returns `{title, columns, cases: [{case_id, <header>: value}]}`. `fresh` resyncs from HQ first.                                                                                                                       |
| `fill-form/` `{module, form, case_id?, answers: {question id: answer}, meta_location?}` | Opens the form on the case (or a registration form, also as a case-list action), answers by question id (the last segment of the question's binding; a select by label or number), only what changes, one at a time so the form's logic runs, then submits with every answer the form holds. `{submitted, message, errors?}`; a submit drops what it changes (`service.form_submitted`). |

A second path reads and saves **without Formplayer** (deliver app only), at
`…/deliver/direct/<route>/` (`api.Direct*View` → `direct.py`; each view's docstring has its request and answer):

| Route               | Does                                                                            |
| ------------------- | ------------------------------------------------------------------------------- |
| `forms`, `contract` | The app's forms; one form's questions, choices and case changes                 |
| `cases`, `case`     | The worker's cases, from their restore                                          |
| `search`            | HQ's remote search, for the worker's own cases only                             |
| `query`             | A saved query the screen names                                                  |
| `form-search`       | A search the form's own design opens it from                                    |
| `check`             | What the form makes of the answers so far. Saves nothing                        |
| `submit`            | Checks the answers, then saves the form, with its photos                        |
| `project`           | Whether the worker's project has what the screen needs, each thing with why not |

A **custom screen** is a labs page or workflow that calls these from the page sandbox
(`components/workflow/sandbox/routes.ts`; a save asks the person first). It must start with a `labs-screen`
block naming its forms, case types, ways of reading and saved queries
([`workspace_core/screen.py`](../workspace_core/screen.py)). Labs reads the block from the code it keeps, not
from the browser, and refuses anything else (`NOT_DECLARED`, `QUERY_NOT_ALLOWED`; `screen_requests.py`).

The released XForm is compiled into a submission contract, the answers are checked by the form's own binds, and
the instance is POSTed to HQ's secure receiver as the worker. The rules and the form engine live in
`connect_labs/workspace_core/` (its `__init__.py` says what each module does), tested against
commcare-core without a database; `direct.py` here is labs' `Source` for them (HQ over HTTP, build files
cached a day). `tests/test_direct.py` holds the contract to Formplayer, instance for instance.
A form that asks a web address, or reads stock levels, is refused (`FORM_NOT_DIRECT`).
A caseload of 1,000 cases or more is kept, encrypted, and brought up to date with what changed on
every request, instead of being downloaded again: [`docs/CASE_READS.md`](../../docs/CASE_READS.md).

**Sprouts** (`/connect-web/x/sprouts/`, `/connect-web/x/sprouts/report/<facility_month case id>/`;
`views.SproutsPageView`, `templates/connect_web/sprouts.html`, `static/connect_web/sprouts/`, entry
`static/js/connect-web-sprouts.tsx`) is the first such page: a newborn-screening coordinator's home
and a hospital's monthly report, desktop-only, with its own look (`sprouts.css`, Nunito). It uses the
worker's claimed opportunity whose deliver app has a "Babies" menu (a "Sprouts" one tried first), or
`?opportunity=<uuid>`. Everything shown comes from `baby` and `facility_month` cases (`model.ts`,
unit-tested in `model.test.js`); "Save report" submits one "Update screens" per changed baby and one
"Update monthly report" (with a "Report updated" history entry), then reads both lists back. The
coordinator's name in the home header and the rail's icons are fixed text.

## The journey check (`journey.py`)

The regressions that matter here — Formplayer refusing a restore, a stale or missing player bundle,
an opportunity on another HQ server — surface only when a worker actually opens a form. The journey
check does that on the server, through the same `service` and `engine` code the pages use:

checkout (the pool worker `CONNECT_WEB_JOURNEY_WORKER`, default **ACE Test 9**, as the labs user
`connect-web-journey-check`) → sign_in → opportunities → opportunity (learn / delivery progress) →
player_bundle (the bundle is in the deployed static files) → `learn_open` / `learn_form` /
`learn_answer` and, once claimed, the same for deliver (open the player — HQ token, restore, install
— walk the first menu item / case each time to a form, answer one question with its current answer
again, so nothing changes) → release. Every step is timed: `{step, ok, ms, detail}`. A worker someone
else holds is left alone (the run is **skipped**); `take_over` takes it from an idle holder and puts
their checkout back afterwards.

**It never submits a form**, so nothing reaches HQ or Connect.

```bash
manage.py connect_web_journey_check                      # step table; non-zero exit on failure (2 = skipped)
manage.py connect_web_journey_check --worker "ACE Test 9" --opportunity <uuid or id> --json --record
```

- **Scheduled:** Celery beat `connect-web-journey-check` (`tasks.journey_check`, minute 29 every six
  hours, on the worker service — `deploy/task-definitions/worker.json` carries the Formplayer URL and
  the three Connect Web secrets for it). Never submits. Each run is a `JourneyCheck` row. While
  Formplayer sleeps, a run is left out if one ran in the last 23 hours; the daily one wakes it, so
  a problem that starts while nobody uses it is found within a day rather than six hours.
- **Alerting:** a failed run is an `ERROR` log line (`[connect_web] journey check FAILED for <worker>
at <step>: …`), which labs' Sentry logging integration reports — the repo's alert path (as
  `effectiveness.check_model_sheets` does). A skipped run is a warning. The default worker must be
  one that no canopy reservation sets aside, or every run is skipped (ACE Test 4 was reserved in December 2026).
- **Shown:** the worker picker has a **Health** strip for staff: the last run's result, when, and
  each step.
- **After a deploy:** `deploy-labs.yml` has no post-deploy verification step to hang this on (it ends
  at "services stable on this run's task definitions"), so it isn't wired in there. Run it read-only
  from the web task definition (`run-labs-command.yml`, through a read path such as Hal's
  `bin/hal-labs-prod-read`), e.g.
  `from connect_labs.connect_web import journey; print(journey.format_table(journey.run()))`.
  The bundle step only proves the bundle is deployed, not that it is current: after a change under
  `static/connect_web/`, still check the served bundle for a new string.
