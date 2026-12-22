"""
Labs AWS environment settings (labs.connect.dimagi.com).

This settings file is ONLY for the AWS ECS Fargate deployment.
For local development (even of labs features), use config.settings.local.

Session-based OAuth authentication with no user database storage.
"""

import logging

from .base import *  # noqa
from .base import INSTALLED_APPS, MIDDLEWARE, STORAGES, env

# GENERAL
# ------------------------------------------------------------------------------
SECRET_KEY = env("DJANGO_SECRET_KEY", default="")
# Old keys that still VERIFY (sessions, signed cookies, password-reset tokens) but never sign,
# so SECRET_KEY can rotate without logging everyone out: put the old key here (a Secrets
# Manager secret, comma-separated), the new one in DJANGO_SECRET_KEY, deploy, and drop the old
# one after SESSION_COOKIE_AGE. Stored credentials are not keyed from SECRET_KEY (they use
# LABS_FIELD_ENCRYPTION_KEYS). What fallbacks do NOT cover: app HMACs built from
# settings.SECRET_KEY directly (`grep -rn "settings.SECRET_KEY" connect_labs`: geography and
# supply-chain update links, the gdrive/OCS source stamps, requester pseudonyms) change on
# rotation, so links already sent stop opening.
SECRET_KEY_FALLBACKS = env.list("DJANGO_SECRET_KEY_FALLBACKS", default=[])
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])

# CONN_MAX_AGE defaults to 0 (close after every use) for this ASGI deployment.
# Labs runs under gunicorn UvicornWorker and mounts the FastMCP app OUTSIDE
# Django's ASGIHandler (see config/asgi.py), so Django's request_finished signal
# — which drives close_old_connections — never fires for MCP traffic. A positive
# CONN_MAX_AGE would let those bypassed connections persist and accumulate as
# idle slots on RDS until exhaustion (#667 / #669). The asgi.py boundary
# middleware closes per request, and CONN_MAX_AGE=0 is belt-and-suspenders: no
# persistent connections for any path to hoard. Override via env if a future
# pooled setup (e.g. pgbouncer) makes persistence safe again.
DATABASES["default"]["CONN_MAX_AGE"] = env.int("CONN_MAX_AGE", default=0)  # noqa: F405
# On AWS the Data page's SQL only ever runs as the reader's own login: without its
# password it refuses rather than falling back to SET ROLE (labsdata/reader_login.py).
LABSDATA_READER_LOGIN_REQUIRED = True
# A customer database password must never be stored in clear on AWS.
LABS_FIELD_ENCRYPTION_REQUIRED = env.bool("LABS_FIELD_ENCRYPTION_REQUIRED", default=True)

# SECURITY
# ------------------------------------------------------------------------------
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=False)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
# One year. 3600 was below the 31536000 floor the HSTS preload list requires, so
# the SECURE_HSTS_PRELOAD directive below was being sent with a max-age that
# disqualified it — the header claimed preload eligibility the value denied
# (#1032 item J).
SECURE_HSTS_SECONDS = env.int("DJANGO_SECURE_HSTS_SECONDS", default=31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", default=True)
SECURE_HSTS_PRELOAD = env.bool("DJANGO_SECURE_HSTS_PRELOAD", default=True)
SECURE_CONTENT_TYPE_NOSNIFF = env.bool("DJANGO_SECURE_CONTENT_TYPE_NOSNIFF", default=True)

# Auto-logoff. Django's default is a two-week session with no idle expiry, which
# is a long way from the HIPAA auto-logoff bar for an app that renders PHI
# (#1032 item J). 12 hours with a rolling expiry keeps a working day inside one
# session while closing the "logged in on a shared laptop a fortnight ago" case.
# SESSION_SAVE_EVERY_REQUEST is what makes the expiry *idle* rather than
# absolute — without it the cookie ages from login regardless of activity.
SESSION_COOKIE_AGE = env.int("DJANGO_SESSION_COOKIE_AGE", default=12 * 60 * 60)
SESSION_SAVE_EVERY_REQUEST = env.bool("DJANGO_SESSION_SAVE_EVERY_REQUEST", default=True)

# STORAGES (S3)
# ------------------------------------------------------------------------------
INSTALLED_APPS = list(INSTALLED_APPS)
INSTALLED_APPS += ["storages"]
# No default. This used to fall back to `commcare-connect-media` -- Connect
# PRODUCTION's media bucket, in another AWS account -- so labs, which never set
# the variable, sent every upload there and every one was answered 403. The
# bucket is pinned in deploy/task-definitions/*.json and the task role's grant
# lives in infra/labs-media.yml. Unset, an upload now fails naming the setting.
AWS_STORAGE_BUCKET_NAME = env("DJANGO_AWS_STORAGE_BUCKET_NAME", default=None)
# Public static files use unsigned URLs; media is private and signs its own
# (MediaRootS3Boto3Storage.querystring_auth).
AWS_QUERYSTRING_AUTH = False
_AWS_EXPIRY = 60 * 60 * 24 * 7
AWS_S3_OBJECT_PARAMETERS = {
    "CacheControl": f"max-age={_AWS_EXPIRY}, s-maxage={_AWS_EXPIRY}, must-revalidate",
}
AWS_S3_MAX_MEMORY_SIZE = env.int("DJANGO_AWS_S3_MAX_MEMORY_SIZE", default=100_000_000)
AWS_S3_REGION_NAME = env("AWS_DEFAULT_REGION", default=None)
AWS_S3_CUSTOM_DOMAIN = env("DJANGO_AWS_S3_CUSTOM_DOMAIN", default=None)
aws_s3_domain = AWS_S3_CUSTOM_DOMAIN or f"{AWS_STORAGE_BUCKET_NAME or 'no-media-bucket-configured'}.s3.amazonaws.com"
MEDIA_URL = f"https://{aws_s3_domain}/media/"
STORAGES["default"]["BACKEND"] = "connect_labs.utils.storages.MediaRootS3Boto3Storage"

# EMAIL (SES)
# ------------------------------------------------------------------------------
# Delivery is OFF by default and turns on only when LABS_EMAIL_ENABLED is set,
# because turning it on has prerequisites that live outside this repo: an SES
# domain identity whose DKIM CNAMEs are published in DNS, SES production access
# (the account starts in the sandbox, where you may only send to verified
# addresses), and ses:SendEmail on the ECS task role. infra/labs-email.yml owns
# the AWS half; docs/OUTBOUND_EMAIL.md is the runbook. See #1039.
#
# While it is off, mail routes to NotConfiguredEmailBackend, which logs a
# WARNING and reports 0 sent — deliberately NOT Django's console backend, which
# reports success for mail it threw away.
INSTALLED_APPS += ["anymail"]

LABS_EMAIL_ENABLED = env.bool("LABS_EMAIL_ENABLED", default=False)
LABS_EMAIL_DOMAIN = env("LABS_EMAIL_DOMAIN", default="")
LABS_SES_REGION = env("LABS_SES_REGION", default=env("AWS_DEFAULT_REGION", default="us-east-1"))
# Every send is tagged with this configuration set so SES routes bounce,
# complaint and delivery-delay events to the labs-jj-email-events SNS topic.
# Without it those events go nowhere and the domain's reputation degrades
# unobserved.
LABS_SES_CONFIGURATION_SET = env("LABS_SES_CONFIGURATION_SET", default="labs-jj-email")

if LABS_EMAIL_ENABLED:
    EMAIL_BACKEND = env("DJANGO_EMAIL_BACKEND", default="anymail.backends.amazon_ses.EmailBackend")
    ANYMAIL = {
        # boto3 finds credentials from the ECS task role; only the region needs
        # pinning, since SES identities are per-region.
        "AMAZON_SES_CLIENT_PARAMS": {"region_name": LABS_SES_REGION},
        "AMAZON_SES_CONFIGURATION_SET_NAME": LABS_SES_CONFIGURATION_SET,
    }
else:
    EMAIL_BACKEND = "connect_labs.utils.email.NotConfiguredEmailBackend"
    ANYMAIL = {}

# The inherited default from base.py is 'Connect <noreply@commcare-connect.org>',
# a domain labs does not control and SES has not verified. Default the sender to
# the labs sending domain instead; connect_labs.utils.email.check_email_config
# fails the deploy's system checks if these ever drift apart.
if LABS_EMAIL_DOMAIN:
    DEFAULT_FROM_EMAIL = env("DJANGO_DEFAULT_FROM_EMAIL", default=f"Connect Labs <noreply@{LABS_EMAIL_DOMAIN}>")
    SERVER_EMAIL = env("DJANGO_SERVER_EMAIL", default=DEFAULT_FROM_EMAIL)
EMAIL_SUBJECT_PREFIX = env("DJANGO_EMAIL_SUBJECT_PREFIX", default="[Connect Labs]")

# Django's DEFAULT_LOGGING attaches an AdminEmailHandler to the `django` logger,
# which mails ADMINS on every unhandled 500. base.py sets
# disable_existing_loggers=False and never overrides that logger, so the handler
# survives — it was simply invisible while EMAIL_BACKEND was the console backend,
# which printed the mail to stdout and discarded it.
#
# The moment SES delivery was enabled (#1039) that turned every 500 into real
# outbound mail to dimagi@commcare-connect.org, at roughly one message every two
# minutes, all of it landing in DeliveryDelay. On a freshly verified sending
# domain that is exactly how reputation gets burned.
#
# Errors already go to Sentry and CloudWatch; mailing them is redundant. Empty
# ADMINS is the bulletproof off switch: django.core.mail.mail_admins() returns
# immediately when it is empty, whatever logger the handler is attached to.
ADMINS = []
MANAGERS = []

# SENTRY
# ------------------------------------------------------------------------------
SENTRY_DSN = env("SENTRY_DSN", default="")
# GIT_SHA is set on the task definition by the deploy for the commit it rolled
# out; APP_RELEASE is baked into the image at build time. They differ now that
# CI builds the image on the PR's merge commit and the deploy reuses it by tree
# hash: the baked value names a commit that never existed on main. Prefer the
# deploy's, so a Sentry release always resolves to the commit that is live.
APP_RELEASE = env("GIT_SHA", default=None) or env("APP_RELEASE", default=None)
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration, ignore_logger
    from sentry_sdk.integrations.redis import RedisIntegration

    from connect_labs.utils.sentry import before_breadcrumb as sentry_before_breadcrumb
    from connect_labs.utils.sentry import before_send as sentry_before_send
    from connect_labs.utils.sentry import before_send_transaction as sentry_before_send_transaction

    ignore_logger("django.security.DisallowedHost")
    # One line per request: as breadcrumbs it would crowd every useful one out of
    # Sentry's 100-breadcrumb buffer.
    ignore_logger("connect_labs.telemetry.metrics")
    sentry_logging = LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[sentry_logging, DjangoIntegration(), CeleryIntegration(), RedisIntegration()],
        environment=env("DEPLOY_ENVIRONMENT", default="labs"),
        release=APP_RELEASE,
        traces_sample_rate=env.float("SENTRY_TRACES_SAMPLE_RATE", default=0.0),
        # send_default_pii stays OFF: labs runs next to PHI and that switch also
        # ships cookies, request bodies and client IPs. It is also the reason the
        # Django integration never attached a user (its _set_user_info is gated on
        # it), so every issue read "Users: 0". `before_send` attaches just the
        # acting identity instead — see connect_labs/utils/sentry.py.
        send_default_pii=False,
        max_request_body_size="never",
        # Frame locals are the visit/form/case being processed when it failed:
        # programme data, not debugging data. The stack itself still ships.
        include_local_variables=False,
        # Scrub query strings, request data, cookies, headers (allowlist), user
        # fields other than id, Celery task args, and concrete web paths from
        # events, transactions and breadcrumbs — connect_labs/utils/sentry.py.
        before_send=sentry_before_send,
        before_send_transaction=sentry_before_send_transaction,
        before_breadcrumb=sentry_before_breadcrumb,
    )

# CSRF
# ------------------------------------------------------------------------------
CSRF_TRUSTED_ORIGINS = ["https://*.127.0.0.1"] + env.list("CSRF_TRUSTED_ORIGINS", default=[])
# LABS ENVIRONMENT
# ------------------------------------------------------------------------------
DEPLOY_ENVIRONMENT = "labs"

# OAuth configuration
# "openid" needs labs' application on Connect to have Algorithm = RS256: Connect refuses
# openid at /o/authorize/ (error=invalid_scope) for an app that cannot sign ID tokens
# (commcare-connect#1765, #1781), and that refusal took every labs sign-in down on
# 2026-11-18. Never ship openid here before that application setting is in place.
# "write" lets a workflow action assign Connect tasks (actions.py create_connect_task ->
# POST /export/opportunity/<id>/assigned_tasks/create/, which requires it). Connect defines
# it in OAUTH2_PROVIDER["SCOPES"] and its validator only special-cases openid, so the
# authorize request is accepted. A token issued before this change keeps its old scopes
# (a refresh never widens them): its owner signs out and in once to assign tasks.
LABS_OAUTH_SCOPES = ["openid", "export", "write"]
LOGIN_URL = "/labs/login/"

# The origin MCP clients connect to, named in the sign-in's discovery documents.
LABS_PUBLIC_URL = env("LABS_PUBLIC_URL", default="https://labs.connect.dimagi.com")

# The canopy labs' agent panel talks to (CANOPY_APP_NAME, in base.py, is labs' site
# name there). With these defaults the task definitions carry only the secret,
# CANOPY_SIGNING_KEY; everything else is Labs Admin › Canopy agents.
CANOPY_BASE_URL = env("CANOPY_BASE_URL", default="https://canopy.dimagi.com")
CANOPY_REPORT_ERRORS = env.bool("CANOPY_REPORT_ERRORS", default=True)

# Add labs app
INSTALLED_APPS.append("connect_labs.labs")
INSTALLED_APPS.append("connect_labs.campaign")

# Add labs middlewares after auth.
MIDDLEWARE = list(MIDDLEWARE)
# After the sandbox guard (right after auth in base.py), so nothing below runs for a
# request the guard refuses (connect_labs/utils/sandbox_guard.py).
_auth_idx = MIDDLEWARE.index("connect_labs.utils.sandbox_guard.SandboxOriginGuardMiddleware")
# OAuth session sync runs first so the rest of the stack sees a fresh
# session.labs_oauth (or a logged-out user, if refresh failed). See
# connect_labs/labs/oauth_session.py.
MIDDLEWARE.insert(_auth_idx + 1, "connect_labs.labs.oauth_session.LabsOAuthSessionMiddleware")
MIDDLEWARE.insert(_auth_idx + 2, "connect_labs.labs.context.LabsContextMiddleware")

# Gzip-compress responses on the way out — the microplans footprints endpoint
# ships ~1 MB of GeoJSON polygon coords per ward that compresses 80–90%, but
# every JSON endpoint benefits. It sits at the top of the stack so it sees the
# fully-rendered body. Labs doesn't reflect secrets in response bodies, so
# BREACH-class attacks aren't a concern here.
#
# NOT Django's own, for event streams: Django never flushes the compressor, so
# a stream's events (and its keep-alive heartbeats) sit in zlib until ~180 KB
# accumulates. The subclass compresses them and flushes on a time bound, which
# keeps the 4.8x on a 30 MB pipeline read AND keeps the stream a stream.
#
# This is also the only place gzip is installed, so it is the only place that
# behaviour exists: local and CI run without it.
MIDDLEWARE.insert(0, "connect_labs.utils.gzip.StreamingAwareGZipMiddleware")

# CommCare OAuth configuration
COMMCARE_HQ_URL = env("COMMCARE_HQ_URL", default="https://www.commcarehq.org")
COMMCARE_OAUTH_CLIENT_ID = env("COMMCARE_OAUTH_CLIENT_ID", default="")
COMMCARE_OAUTH_CLIENT_SECRET = env("COMMCARE_OAUTH_CLIENT_SECRET", default="")
COMMCARE_OAUTH_CLI_CLIENT_ID = env("COMMCARE_OAUTH_CLI_CLIENT_ID", default="")

# Open Chat Studio OAuth configuration
OCS_URL = env("OCS_URL", default="https://www.openchatstudio.com")
OCS_OAUTH_CLIENT_ID = env("OCS_OAUTH_CLIENT_ID", default="")
OCS_OAUTH_CLIENT_SECRET = env("OCS_OAUTH_CLIENT_SECRET", default="")

# Allow large POST bodies. Two motivations: (1) snapshot save POSTs the full
# dashData blob; (2) the V2 workflow job-start POST currently round-trips
# pipeline rows back to the server (~65 MB for opp 765's 85k visits).
# The architectural fix is to have the BE re-read pipelines directly so the
# FE → BE body shrinks, but until that fully lands keep this generous to
# avoid silent 500s on opps with >~60k visits.
DATA_UPLOAD_MAX_MEMORY_SIZE = 200 * 1024 * 1024  # 200 MB
