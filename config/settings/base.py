"""
Base settings to build other settings files upon.
"""

import os
import sys
from pathlib import Path

import environ
from celery.schedules import crontab

BASE_DIR = Path(__file__).resolve(strict=True).parent.parent.parent

# GDAL Configuration for GeoDjango
# ------------------------------------------------------------------------------
# On Windows, GDAL must be installed separately (e.g., via OSGeo4W)
# Set GDAL_LIBRARY_PATH to point to the GDAL DLL
# This must be set BEFORE Django tries to import GDAL
GDAL_LIBRARY_PATH = None
GEOS_LIBRARY_PATH = None

if sys.platform == "darwin":
    # macOS: GDAL installed via Homebrew
    homebrew_gdal = Path("/opt/homebrew/lib/libgdal.dylib")
    if homebrew_gdal.exists():
        GDAL_LIBRARY_PATH = str(homebrew_gdal)
    homebrew_geos = Path("/opt/homebrew/lib/libgeos_c.dylib")
    if homebrew_geos.exists():
        GEOS_LIBRARY_PATH = str(homebrew_geos)

elif sys.platform == "win32":
    # Common OSGeo4W installation paths
    osgeo4w_paths = [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\OSGeo4W\bin"),
        r"C:\OSGeo4W\bin",
        r"C:\OSGeo4W64\bin",
        r"C:\Program Files\GDAL\bin",
        r"C:\Program Files\GDAL",  # GISInternals / winget GDAL: DLLs live here directly
    ]
    for osgeo_path in osgeo4w_paths:
        if Path(osgeo_path).exists():
            # Add to PATH so dependent DLLs can be found
            os.environ["PATH"] = osgeo_path + os.pathsep + os.environ.get("PATH", "")

            # Find GDAL DLL
            gdal_dlls = list(Path(osgeo_path).glob("gdal*.dll"))
            main_gdal = next((d for d in gdal_dlls if d.stem.replace("gdal", "").isdigit()), None)
            if not main_gdal:
                # GISInternals / winget GDAL ships an unversioned gdal.dll
                main_gdal = next((d for d in gdal_dlls if d.stem == "gdal"), None)
            if main_gdal:
                GDAL_LIBRARY_PATH = str(main_gdal)

            # Find GEOS DLL
            geos_dlls = list(Path(osgeo_path).glob("geos_c.dll"))
            if geos_dlls:
                GEOS_LIBRARY_PATH = str(geos_dlls[0])

            if GDAL_LIBRARY_PATH:
                break
# connect_labs/
APPS_DIR = BASE_DIR / "connect_labs"

env = environ.Env()

env.read_env(str(BASE_DIR / ".env"))

# GENERAL
# ------------------------------------------------------------------------------
DEBUG = env.bool("DJANGO_DEBUG", False)
TIME_ZONE = "UTC"
LANGUAGE_CODE = "en-us"
SITE_ID = 1
USE_I18N = True
USE_TZ = True
LOCALE_PATHS = [str(BASE_DIR / "locale")]

# DATABASES
# ------------------------------------------------------------------------------
DATABASES = {
    "default": env.db(
        "DATABASE_URL",
        default="postgres:///connect_labs",
    ),
}
DATABASES["default"]["ENGINE"] = "django.contrib.gis.db.backends.postgis"

# DATABASES staging/production
# ------------------------------------------------------------------------------
if env("RDS_HOSTNAME", default=None):
    DATABASES = {
        "default": {
            "ENGINE": "django.contrib.gis.db.backends.postgis",
            "NAME": env("RDS_DB_NAME"),
            "USER": env("RDS_USERNAME"),
            "PASSWORD": env("RDS_PASSWORD"),
            "HOST": env("RDS_HOSTNAME"),
            "PORT": env("RDS_PORT"),
        }
    }

SECONDARY_DB_ALIAS = None
if env("SECONDARY_DATABASE_URL", default=None):
    SECONDARY_DB_ALIAS = "secondary"
    DATABASES[SECONDARY_DB_ALIAS] = env.db("SECONDARY_DATABASE_URL")
    DATABASES[SECONDARY_DB_ALIAS]["ENGINE"] = "django.contrib.gis.db.backends.postgis"
    DATABASE_ROUTERS = ["connect_labs.multidb.db_router.ConnectDatabaseRouter"]

DATABASES["default"]["ATOMIC_REQUESTS"] = True

# TLS to Postgres. Unset = libpq's default (encrypted, certificate NOT checked). verify-full
# checks the RDS certificate against config/certs/rds-global-bundle.pem. Staged rollout and
# the one-setting rollback: config/db_tls.py.
from config.db_tls import apply_tls as _apply_db_tls  # noqa: E402

_apply_db_tls(DATABASES, env("DB_SSLMODE", default=""), env("DB_SSLROOTCERT", default=None))

# The Data page's SQL logs in as its own Postgres role, labs_data_reader, with this
# password (connect_labs/labsdata/reader_login.py). Unset, it switches to that role
# from the app's login instead (development and tests).
LABSDATA_READER_PASSWORD = env("LABSDATA_READER_PASSWORD", default="")
# Fernet keys for EncryptedTextField (connect_labs/utils/encrypted_fields.py), newest first,
# comma-separated in the environment. Required where a secret is stored (customer database
# credentials); an environment that sets REQUIRED refuses to save one without a key.
LABS_FIELD_ENCRYPTION_KEYS = env.list("LABS_FIELD_ENCRYPTION_KEYS", default=[])
LABS_FIELD_ENCRYPTION_REQUIRED = env.bool("LABS_FIELD_ENCRYPTION_REQUIRED", default=False)
LABSDATA_READER_LOGIN_REQUIRED = False


# URLS
# ------------------------------------------------------------------------------
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
# The MCP server (FastMCP 3.x Streamable-HTTP) requires ASGI + lifespan, so
# the deploy entrypoint serves config.asgi:application under an ASGI worker.
ASGI_APPLICATION = "config.asgi.application"

# APPS
# ------------------------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.sites",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "django.contrib.humanize",  # Handy template tags
    "django.contrib.admin",
    "django.contrib.gis",
    # Required from Django 6.0: a model using ArrayField (or any other
    # postgres-only field) is a system-check ERROR without it — postgres.E005.
    # It was working on 5.2 only because nothing checked.
    "django.contrib.postgres",
    "django.forms",
]
THIRD_PARTY_APPS = [
    "crispy_forms",
    "crispy_tailwind",
    "django_celery_beat",
    "rest_framework",
    "rest_framework.authtoken",
    "corsheaders",
    "drf_spectacular",
    "oauth2_provider",
    "django_tables2",
    "pghistory",
    "pgtrigger",  # added for pghistory
    # The canopy SDK's host half (app label `canopy_host`): the delegated-token
    # and used-jti tables behind the jwt-bearer grant. See connect_labs/labs/canopy.py.
    "canopy_sdk.django",
]

LOCAL_APPS = [
    "connect_labs.effectiveness",
    "connect_labs.ops",
    "connect_labs.ai",
    "connect_labs.tasks",
    "connect_labs.audit",
    "connect_labs.audit_trail",
    "connect_labs.benchmarks",
    "connect_labs.audit_reviews",
    "connect_labs.workflow",
    "connect_labs.flags",
    "connect_labs.commcarehq",  # stub: HQServer model for FK references
    "connect_labs.communications",
    "connect_labs.labs.admin_boundaries",
    "connect_labs.labs.indicators",
    "connect_labs.labs.synthetic",
    "connect_labs.labsdata",
    "connect_labs.map_views",
    "connect_labs.marketplace",
    "connect_labs.mcp",
    "connect_labs.multidb",
    "connect_labs.opportunity",
    "connect_labs.organization",
    "connect_labs.program",
    "connect_labs.microplans",
    "connect_labs.hqdata",
    "connect_labs.mopup",
    "connect_labs.pulse",
    "connect_labs.scope_config",
    "connect_labs.embed",
    "connect_labs.embed_example",
    "connect_labs.solicitations",
    "connect_labs.supply_chain",
    "connect_labs.users",
    "connect_labs.web",
    "connect_labs.workers",
    "connect_labs.messaging",
    "connect_labs.messaging.canopy_bridge",
    "connect_labs.connect_web",
]
INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# MIGRATIONS
# ------------------------------------------------------------------------------
MIGRATION_MODULES = {"sites": "connect_labs.contrib.sites.migrations"}

# AUTHENTICATION
# ------------------------------------------------------------------------------
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
]
AUTH_USER_MODEL = "users.User"
LOGIN_REDIRECT_URL = "/labs/overview/"
LOGIN_URL = "/labs/login/"

# Multi-site host contract. Labs and each standalone satellite site (any
# future site) share ONE Django auth realm — one users.User
# table and one session cookie — so being logged into any site authenticates
# you everywhere. LabsOAuthSessionMiddleware is the labs boundary: it logs out
# any authenticated request to a labs path that lacks a live labs OAuth session,
# so a satellite login never becomes a labs login. Each satellite MUST list its
# URL prefix here (next to its INSTALLED_APPS + urls.py entries) or its own
# users get logged out on every request to it. See docs/multi-site-auth.md.
# /hq/ is the CommCare pages' old address: it only redirects.
LABS_SATELLITE_URL_PREFIXES = ["/commcare/", "/hq/"]

# PASSWORDS
# ------------------------------------------------------------------------------
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# MIDDLEWARE
# ------------------------------------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # The session never answers a sandboxed page frame (workflow/sandbox.py), whatever
    # a browser's cookie rules: Origin: null and cross-site writes are refused.
    "connect_labs.utils.sandbox_guard.SandboxOriginGuardMiddleware",
    # Another system's frame acting as its person, on its own routes only (embed/). After
    # the labs auth and context middlewares, which each settings module inserts right
    # after the guard above: it replaces what they settled, for that request only.
    "connect_labs.embed.middleware.EmbedSessionMiddleware",
    # One user's sandboxed render code, across every frame and tab, has at most
    # LABS_SANDBOX_USER_IN_FLIGHT requests in flight (#2769). After the request's user
    # is final (auth, labs session, embed above), before any view holds a DB connection.
    "connect_labs.utils.sandbox_inflight.SandboxInFlightLimitMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "connect_labs.utils.middleware.NoIndexMiddleware",
    "connect_labs.utils.middleware.CustomErrorHandlingMiddleware",
    "connect_labs.utils.middleware.CurrentVersionMiddleware",
    "connect_labs.utils.middleware.CustomPGHistoryMiddleware",
    # HIPAA-bar audit context: buffers data-access events per request and
    # flushes them after the response (outside ATOMIC_REQUESTS). Must run
    # after AuthenticationMiddleware.
    "connect_labs.audit_trail.middleware.AuditTrailMiddleware",
    # Report-only to start — see connect_labs/utils/csp.py for why, and for how
    # to tighten it into an enforcing policy (#1032 item H).
    "connect_labs.utils.csp.ContentSecurityPolicyMiddleware",
    # A supply tab a programme has turned off in Settings explains itself (process_view only,
    # so it sees the settled labs context whatever its position).
    "connect_labs.supply_chain.hidden_tabs.HiddenSupplyTabMiddleware",
    "connect_labs.supply_chain.retired_pages.RetiredPagesMiddleware",
    "connect_labs.supply_chain.compact_templates.CompactLayoutMiddleware",
]

# Per-request cost telemetry, prepended so it is the OUTERMOST middleware and
# therefore times the whole request — including the audit-trail flush and every
# other middleware — rather than just the view. request.user is still readable
# because it is only inspected after get_response() returns, by which point
# AuthenticationMiddleware has run further in.
MIDDLEWARE.insert(0, "connect_labs.utils.request_telemetry.RequestTelemetryMiddleware")

# The unbiased telemetry sample. Env-settable because the population worth sampling
# changes with whatever is being investigated, and 0.0 means the pre-existing
# threshold-gated behaviour exactly. See the request_telemetry module docstring for
# why a threshold-gated stream cannot be compared across load levels at all.
TELEMETRY_SAMPLE_RATE = env.float("TELEMETRY_SAMPLE_RATE", default=0.0)
# Comma-separated path prefixes to sample (empty = every path), and prefixes to
# leave out of the sample (health checks are most of the tier's requests).
TELEMETRY_SAMPLE_PATH_PREFIX = env("TELEMETRY_SAMPLE_PATH_PREFIX", default="")
TELEMETRY_SAMPLE_EXCLUDE_PREFIX = env("TELEMETRY_SAMPLE_EXCLUDE_PREFIX", default="/health/,/static/")
# Per-request route metric (CloudWatch EMF, namespace Labs/Requests). On by default;
# False is a kill switch. Pin it in deploy/task-definitions/web.json if you set it.
TELEMETRY_ROUTE_METRICS = env.bool("TELEMETRY_ROUTE_METRICS", default=True)

# SSE bodies are served as ASYNC iterators, so a stream is actually a stream:
# Django drains a SYNC iterator in full before sending any of it, so every labs
# SSE view delivered its whole body in one batch at the end. Set False to fall
# back to that pre-#1859 sync wrapper -- a kill switch that does not need a
# revert and a code deploy, which is what the first attempt at this needed
# (#1859 -> #1888). Pin it in deploy/task-definitions/*.json if you set it:
# env vars are wiped on deploy.
LABS_SSE_ASYNC_STREAMING = env.bool("LABS_SSE_ASYNC_STREAMING", default=True)

# STATIC
# ------------------------------------------------------------------------------
STATIC_ROOT = str(BASE_DIR / "staticfiles")
STATIC_URL = "/static/"
STATICFILES_DIRS = [str(APPS_DIR / "static")]

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
WHITENOISE_MANIFEST_STRICT = False  # don't 500 on missing staticfiles

# MEDIA
# ------------------------------------------------------------------------------
MEDIA_ROOT = str(APPS_DIR / "media")
MEDIA_URL = "/media/"

# TEMPLATES
# ------------------------------------------------------------------------------
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [str(APPS_DIR / "templates")],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.template.context_processors.i18n",
                "django.template.context_processors.media",
                "django.template.context_processors.static",
                "django.template.context_processors.tz",
                "django.contrib.messages.context_processors.messages",
                "connect_labs.labs.context.labs_org_data_context",
                "connect_labs.labs.chrome.chrome_context",
                "connect_labs.marketplace.menu.marketplace_rail_context",
                "connect_labs.web.context_processors.page_settings",
                "connect_labs.web.context_processors.analytics_context",
                "connect_labs.web.context_processors.chat_widget_context",
                "connect_labs.supply_chain.history.as_of.as_of_context",
            ],
        },
    }
]

FORM_RENDERER = "django.forms.renderers.TemplatesSetting"
CRISPY_TEMPLATE_PACK = "tailwind"
CRISPY_ALLOWED_TEMPLATE_PACKS = "tailwind"

# FIXTURES
# ------------------------------------------------------------------------------
FIXTURE_DIRS = (str(APPS_DIR / "fixtures"),)

# SECURITY
# ------------------------------------------------------------------------------
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
CSRF_USE_SESSIONS = True
X_FRAME_OPTIONS = "DENY"
# Pin SameSite explicitly rather than relying on Django's implicit "Lax" default,
# so the CSRF mitigation for session-authenticated endpoints is intentional and
# can't silently drift if a future change touches cookie config.
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

# EMAIL
# ------------------------------------------------------------------------------
# The console backend is the right default for local dev and CI. It is NOT a
# safe default for a deployed environment — it reports success for mail it
# discards — so config/settings/labs_aws.py overrides it with either the SES
# backend or a fail-loud one. See connect_labs/utils/email.py and #1039.
EMAIL_BACKEND = env(
    "DJANGO_EMAIL_BACKEND",
    default="django.core.mail.backends.console.EmailBackend",
)
# Who may own an audit review (connect_labs/audit_reviews/service.py OWNER_POOLS): "dimagi.com" =
# people who sign in to Labs with an @dimagi.com address. A wider rule is added there, then named here.
AUDIT_REVIEWS_OWNER_POOL = env("AUDIT_REVIEWS_OWNER_POOL", default="dimagi.com")

# Real delivery is opt-in per environment; only labs_aws.py flips this on.
LABS_EMAIL_ENABLED = False
LABS_EMAIL_DOMAIN = ""
# Kept low on purpose: nothing may block a request on SES. All sending goes
# through connect_labs.utils.email.send_labs_email, which dispatches to Celery.
EMAIL_TIMEOUT = 5
DEFAULT_FROM_EMAIL = env(
    "DJANGO_DEFAULT_FROM_EMAIL",
    default="Connect <noreply@commcare-connect.org>",
)
SERVER_EMAIL = env("DJANGO_SERVER_EMAIL", default=DEFAULT_FROM_EMAIL)
EMAIL_SUBJECT_PREFIX = env(
    "DJANGO_EMAIL_SUBJECT_PREFIX",
    default="[Connect]",
)

# ADMIN
# ------------------------------------------------------------------------------
ADMIN_URL = env("DJANGO_ADMIN_URL", default="admin/")
ADMINS = ["dimagi@commcare-connect.org"]
MANAGERS = ADMINS

# LOGGING
# ------------------------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "%(levelname)s %(asctime)s %(name)s %(message)s",
        },
        "json_message": {
            "format": "%(message)s",
        },
    },
    "filters": {
        # Outbound-request lines keep method/host/path shape/status but lose
        # query strings and id segments (connect_labs/utils/log_scrub.py).
        "scrub_outbound_urls": {"()": "connect_labs.utils.log_scrub.OutboundUrlScrubFilter"},
    },
    "handlers": {
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
        # Message-only formatter: each audit line is pure JSON so CloudWatch
        # metric filters / Logs Insights can parse it.
        "audit_stream": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "json_message",
        },
        "null": {
            "class": "logging.NullHandler",
        },
    },
    "root": {"level": "INFO", "handlers": ["console"]},
    "loggers": {
        # Filters sit on the LOGGERS, not a handler: a logger filter runs before
        # any handler (so Celery's hijacked root handler and Sentry's breadcrumb
        # hook both see the scrubbed record). No handlers here -- they propagate.
        **{
            name: {"filters": ["scrub_outbound_urls"], "propagate": True}
            for name in ("httpx", "httpcore", "urllib3", "requests")
        },
        "django.template": {
            "handlers": ["console"],
            "level": env("DJANGO_TEMPLATE_LOG_LEVEL", default="WARN"),
            "propagate": False,
        },
        # Structured audit-event stream (see connect_labs/audit_trail/service.py).
        # Kept out of Sentry breadcrumbs and the human-readable root handler.
        "connect_labs.audit_trail.stream": {
            "handlers": ["audit_stream"],
            "level": "INFO",
            "propagate": False,
        },
        # Per-request cost telemetry (connect_labs/utils/request_telemetry.py).
        # Reuses the message-only formatter so each line is pure JSON and Logs
        # Insights can parse it without a regex. Only fires for requests that
        # breach a threshold, so this stream is low-volume by construction.
        "connect_labs.telemetry.request": {
            "handlers": ["audit_stream"],
            "level": "WARNING",
            "propagate": False,
        },
        # One CloudWatch EMF line per request (request_telemetry.emit_route_metric):
        # message-only, so each line is a bare JSON object CloudWatch extracts into
        # the Labs/Requests metrics. Every request, so INFO and high-volume by design.
        "connect_labs.telemetry.metrics": {
            "handlers": ["audit_stream"],
            "level": "INFO",
            "propagate": False,
        },
        "django.security.DisallowedHost": {
            "handlers": ["null"],
            "propagate": False,
        },
        "connect_labs.ai": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        # Suppress GEOS geometry warnings (self-intersection notices from admin boundary data)
        "django.contrib.gis": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
    },
}

# Celery
# ------------------------------------------------------------------------------
if USE_TZ:
    CELERY_TIMEZONE = TIME_ZONE
from config.redis_url import pin_celery_broker_url as _pin_celery_broker_url  # noqa: E402
from config.redis_url import with_auth as _redis_with_auth  # noqa: E402

# REDIS_AUTH_TOKEN (a Secrets Manager secret) is spliced into both URLs' password, so the
# URLs themselves stay plain environment. Unset = the URLs as given.
# Celery reads the CELERY_BROKER_URL environment variable BEFORE this setting, so the authed
# URL is written back into the variable too (see pin_celery_broker_url).
_REDIS_AUTH_TOKEN = env("REDIS_AUTH_TOKEN", default="")
CELERY_BROKER_URL = _pin_celery_broker_url(
    _redis_with_auth(env("CELERY_BROKER_URL", default="redis://localhost:6379/0"), _REDIS_AUTH_TOKEN)
)
CELERY_RESULT_BACKEND = CELERY_BROKER_URL
# A rediss:// URL (TLS ElastiCache, AUTH token in the URL's password) is refused by Celery
# unless it is told how to check the certificate; ElastiCache's chain is in the system CA
# store, so require it. redis:// URLs are untouched. Runbook: infra/redis-tls-migration.md.
if CELERY_BROKER_URL.startswith("rediss://"):
    import ssl as _ssl

    CELERY_BROKER_USE_SSL = {"ssl_cert_reqs": _ssl.CERT_REQUIRED}
    CELERY_REDIS_BACKEND_USE_SSL = {"ssl_cert_reqs": _ssl.CERT_REQUIRED}
CELERY_RESULT_EXTENDED = True
CELERY_RESULT_BACKEND_ALWAYS_RETRY = True
CELERY_RESULT_BACKEND_MAX_RETRIES = 10
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
# CELERY_TASK_TIME_LIMIT = 5 * 60
# CELERY_TASK_SOFT_TIME_LIMIT = 60
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
CELERY_WORKER_SEND_TASK_EVENTS = True
CELERY_TASK_SEND_SENT_EVENT = True
CELERY_TASK_TRACK_STARTED = True

# django-rest-framework
# -------------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        # The toolkit's OAuth2Authentication, minus MCP tokens: an MCP sign-in
        # consents to the MCP tools, not to this API, and no view here checks a
        # scope. See connect_labs.mcp.oauth.MCPAwareOAuth2Authentication.
        "connect_labs.mcp.oauth.MCPAwareOAuth2Authentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_VERSIONING_CLASS": "rest_framework.versioning.AcceptHeaderVersioning",
    "DEFAULT_VERSION": "1.0",
    "ALLOWED_VERSIONS": ["1.0", "2.0"],
    "EXCEPTION_HANDLER": "connect_labs.utils.exceptions.drf_permission_denied_handler",
}

CORS_URLS_REGEX = r"^/api/.*$"

SPECTACULAR_SETTINGS = {
    "TITLE": "Connect API",
    "DESCRIPTION": "Documentation of API endpoints of Connect",
    "VERSION": "1.0.0",
    "SERVE_PERMISSIONS": ["rest_framework.permissions.IsAdminUser"],
}

CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": _redis_with_auth(env("REDIS_URL", default="redis://localhost:6379/0"), _REDIS_AUTH_TOKEN),
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "IGNORE_EXCEPTIONS": True,
        },
    }
}

DJANGO_TABLES2_TEMPLATE = "base_table.html"
DJANGO_TABLES2_TABLE_ATTRS = {
    "class": "table table-bordered mb-0",
    "thead": {
        "class": "",
    },
    "tfoot": {
        "class": "table-light fw-bold",
    },
}

# ------------------------------------------------------------------------------
# Connect Settings...
# ------------------------------------------------------------------------------
# HQ integration settings
COMMCARE_HQ_URL = env("COMMCARE_HQ_URL", default="https://staging.commcarehq.org")
COMMCARE_API_KEY = env("COMMCARE_API_KEY", default="")
COMMCARE_USERNAME = env("COMMCARE_USERNAME", default="")

# ConnectID integration settings
CONNECTID_URL = env("CONNECTID_URL", default="http://localhost:8080")

CONNECTID_CLIENT_ID = env("cid_client_id", default="")
CONNECTID_CLIENT_SECRET = env("cid_client_secret", default="")

# Labs Messaging (connect_labs/messaging): labs is its own PersonalID message server, sending to
# and hearing from Connect Workers over PersonalID messaging. OFF unless MESSAGING_ENABLED: every
# endpoint under /messaging/personalid/ answers 404 and nothing is sent. The client id and secret are
# the MessageServer credentials connect-id issues for labs; see connect_labs/messaging/README.md.
MESSAGING_ENABLED = env.bool("MESSAGING_ENABLED", default=False)
PERSONALID_SERVER_URL = env("PERSONALID_SERVER_URL", default="https://connectid.dimagi.com")
PERSONALID_MESSAGING_CLIENT_ID = env("PERSONALID_MESSAGING_CLIENT_ID", default="")
PERSONALID_MESSAGING_CLIENT_SECRET = env("PERSONALID_MESSAGING_CLIENT_SECRET", default="")
# How long labs waits after a worker's message for more before answering, so a reply sent as
# three quick messages is read as one.
MESSAGING_DEBOUNCE_SECONDS = env.int("MESSAGING_DEBOUNCE_SECONDS", default=8)
# A thread an agent answers: the worker waits for the reply from the end of this pause, so it is
# only long enough to gather one burst of messages (router.inbound.debounce_seconds).
MESSAGING_AGENT_DEBOUNCE_SECONDS = env.int("MESSAGING_AGENT_DEBOUNCE_SECONDS", default=2)
# The PersonalID usernames `manage.py messaging_simulate` may run a conversation for, on the
# recorder transport (transport/simulated.py). Test users only (a +7426 demo number); empty: none.
MESSAGING_SIMULATION_WORKERS = env.list("MESSAGING_SIMULATION_WORKERS", default=[])

# Canopy agents in Labs Messaging (connect_labs/messaging/canopy_bridge): the `workers` surface of
# labs' ONE canopy host site (CANOPY_APP_NAME, signed with CANOPY_SIGNING_KEY, below), through which
# labs relays a Connect Worker's PersonalID conversation to a canopy agent and is the system of
# record for that worker (S1-S6). OFF unless MESSAGING_ENABLED and the site is configured (its key,
# CANOPY_BASE_URL, LABS_PUBLIC_URL and the canopy workspace labs learns at Labs Admin › Canopy
# agents): no agent conversation, no profile push, and its MCP and reply webhook answer 404.
# Where canopy pushes an agent's reply (S5): {LABS_PUBLIC_URL}<path> is CANOPY_HOST["REPLY_URL"], which
# labs' site.json declares as site.reply_url and canopy adopts as the site's reply webhook. With
# CANOPY_MESSAGING_REPLY_WEBHOOK off, labs polls canopy for replies first (and still polls, later, as a
# safety net when it is on).
CANOPY_MESSAGING_REPLY_WEBHOOK_PATH = env("CANOPY_MESSAGING_REPLY_WEBHOOK_PATH", default="/messaging/canopy/replies/")
CANOPY_MESSAGING_REPLY_WEBHOOK = env.bool("CANOPY_MESSAGING_REPLY_WEBHOOK", default=False)
# site.retention_days in labs' site.json: how many days canopy keeps the conversations of labs'
# contacts, the Connect Workers it relays (the shorter of this and the canopy workspace's own rule
# wins). Unset: canopy's rules.
CANOPY_CONTACT_RETENTION_DAYS = env.int("CANOPY_CONTACT_RETENTION_DAYS", default=None)
# How long an agent's turn may take before the thread goes to a person.
CANOPY_MESSAGING_TURN_TIMEOUT_SECONDS = env.int("CANOPY_MESSAGING_TURN_TIMEOUT_SECONDS", default=600)

# Connect Web (connect_labs/connect_web): a labs user acts as a pool test worker, with labs' backend
# as the worker's phone. Signs in at PERSONALID_SERVER_URL (above) and calls CONNECT_PRODUCTION_URL.
# The two client ids are the public OAuth clients the Android app uses at PersonalID and at HQ:
# no default in code; empty means Connect Web refuses to sign in / fetch HQ tokens, loudly.
# See connect_labs/connect_web/README.md.
CONNECT_WEB_PERSONALID_CLIENT_ID = env("CONNECT_WEB_PERSONALID_CLIENT_ID", default="")
CONNECT_WEB_HQ_CLIENT_ID = env("CONNECT_WEB_HQ_CLIENT_ID", default="")
# The labs formplayer (formplayer/, infra/labs-formplayer.yml): its base URL, and the key labs signs
# every request to it with (X-Labs-Signature, HMAC-SHA256 of the body; formplayer's LABS_AUTH_KEY).
# Empty means no form engine. `manage.py connect_web_formplayer_check` checks the pair end to end.
CONNECT_WEB_FORMPLAYER_URL = env("CONNECT_WEB_FORMPLAYER_URL", default="")
CONNECT_WEB_FORMPLAYER_KEY = env("CONNECT_WEB_FORMPLAYER_KEY", default="")
# The HQ server for an app with no install_url, and the only hosts a worker's PersonalID token
# may be sent to for an HQ token (an app's server is its install_url's host).
CONNECT_WEB_DEFAULT_HQ_URL = env("CONNECT_WEB_DEFAULT_HQ_URL", default="https://www.commcarehq.org")
CONNECT_WEB_HQ_HOSTS = env.list(
    "CONNECT_WEB_HQ_HOSTS",
    default=["www.commcarehq.org", "india.commcarehq.org", "eu.commcarehq.org", "staging.commcarehq.org"],
)
# Beyond Dimagi staff, the labs sign-in emails that may use Connect Web (labs has no feature flags).
CONNECT_WEB_ALLOWED_EMAILS = env.list("CONNECT_WEB_ALLOWED_EMAILS", default=[])
# Someone else's checked-out pool worker may be taken over once their session is idle this long.
CONNECT_WEB_IDLE_TAKEOVER_MINUTES = env.int("CONNECT_WEB_IDLE_TAKEOVER_MINUTES", default=60)
# canopy-web's pool whose lease every checkout takes, "<agent>/<capability>" (connect_web/canopy_lease.py):
# one lock with ACE's device sessions on the same test workers. Empty turns it off (checkouts as before).
CONNECT_WEB_CANOPY_POOL = env("CONNECT_WEB_CANOPY_POOL", default="ace/test-worker")
# The largest photo a form may attach (connect_web/formplayer.py); never above Formplayer's own
# limit (4 MB less 1 KB).
CONNECT_WEB_MEDIA_MAX_BYTES = env.int("CONNECT_WEB_MEDIA_MAX_BYTES", default=4 * 1048576 - 1024)
# The journey check (connect_web/journey.py, every 6 h; it never submits a form): the pool worker it
# acts as, and the opportunity it drives (empty: the worker's first claimed one).
CONNECT_WEB_JOURNEY_WORKER = env("CONNECT_WEB_JOURNEY_WORKER", default="ACE Test 4")
CONNECT_WEB_JOURNEY_OPPORTUNITY = env("CONNECT_WEB_JOURNEY_OPPORTUNITY", default="")
# Pre-install app builds in Formplayer's shared build cache (connect_web/tasks.py): when labs first
# resolves a newly released build, and hourly for the apps workers can see. Needs the Celery worker
# to carry CONNECT_WEB_FORMPLAYER_URL / _KEY (deploy/task-definitions/worker.json).
CONNECT_WEB_WARM_APPS = env.bool("CONNECT_WEB_WARM_APPS", default=True)

# OAuth Settings
CONNECTID_CREDENTIALS_CLIENT_ID = env("CONNECTID_CREDENTIALS_CLIENT_ID", default="")
CONNECTID_CREDENTIALS_CLIENT_SECRET = env("CONNECTID_CREDENTIALS_CLIENT_SECRET", default="")
OAUTH2_PROVIDER = {
    "ACCESS_TOKEN_EXPIRE_SECONDS": 1209600,  # seconds in two weeks
    "RESOURCE_SERVER_INTROSPECTION_URL": f"{CONNECTID_URL}/o/introspect/",
    "RESOURCE_SERVER_INTROSPECTION_CREDENTIALS": (
        CONNECTID_CLIENT_ID,
        CONNECTID_CLIENT_SECRET,
    ),
    "SCOPES": {
        "read": "Read scope",
        "write": "Write scope",
        "export": "Allow exporting data to other platforms using export API's.",
        # The standard MCP sign-in (connect_labs/mcp/oauth.py). Only MCP clients
        # can hold this scope, and they can hold nothing else -- see MCPScopes.
        "mcp": "Use Connect Labs tools as you, from an MCP client",
        "mcp:no-uservisit-data": (
            "Use Connect Labs tools as you, from an MCP client, without access to user visit data"
        ),
    },
    "SCOPES_BACKEND_CLASS": "connect_labs.mcp.oauth.MCPScopes",
    "OAUTH2_VALIDATOR_CLASS": "connect_labs.mcp.oauth.MCPOAuth2Validator",
}
OAUTH2_PROVIDER_APPLICATION_MODEL = "oauth2_provider.Application"

# The public origin clients reach labs at. The MCP sign-in's discovery documents
# name it, so it must be the URL a client connected to -- not the scheme and host
# a request arrives with from behind the load balancer.
#
# No default here, deliberately: each environment sets its own (see labs_aws.py
# and local.py). A shared default would make a dev or staging instance advertise
# PRODUCTION's authorize and token endpoints, sending a developer's sign-in to
# prod and handing back a token their own server then rejects. Unset means the
# MCP sign-in is simply not offered on this instance and it stays PAT-only.
LABS_PUBLIC_URL = env("LABS_PUBLIC_URL", default="")
# Other systems framing labs (connect_labs/embed/, docs/superpowers/specs/2026-10-23-
# embedding-labs-design.md). Nothing is framable until a client is registered; this is the
# emergency switch that turns every embed endpoint and session off at once.
LABS_EMBED_ENABLED = env.bool("LABS_EMBED_ENABLED", default=True)
# The live reference embedder (connect_labs/embed_example/): a stand-in for another system,
# at /embed-example/. Inert until its private key is set; see embed_example/config.py.
EMBED_EXAMPLE_PRIVATE_KEY = env("EMBED_EXAMPLE_PRIVATE_KEY", default="")
EMBED_EXAMPLE_CLIENT_ID = env("EMBED_EXAMPLE_CLIENT_ID", default="labs-example")
EMBED_EXAMPLE_LABS_URL = env("EMBED_EXAMPLE_LABS_URL", default="")
EMBED_EXAMPLE_BASE_URL = env("EMBED_EXAMPLE_BASE_URL", default="")
EMBED_EXAMPLE_RESOURCES = env.json("EMBED_EXAMPLE_RESOURCES", default=[])
# Pages' render code runs in a sandboxed frame (workflow/sandbox.py). An emergency switch
# back only; there is no per-page opt-out.
LABS_PAGE_SANDBOX = env.bool("LABS_PAGE_SANDBOX", default=True)
# The Data page's agent on an ordinary runner when the page is opened on generated synthetic
# data only (labs/canopy_panel.py:synthetic_data_page_agent); "" turns it off.
LABS_SYNTHETIC_DATA_AGENT = env("LABS_SYNTHETIC_DATA_AGENT", default="labsdata-nozdr")
# Workflows' render code in the same frame (phase 2): "all" (every workflow, the
# default) | "opt_in" (a checked template, or config.sandbox: true) | "off" (the
# emergency switch back). See workflow/sandbox.py.
LABS_WORKFLOW_SANDBOX = env("LABS_WORKFLOW_SANDBOX", default="all")
# Outside DEBUG, either switch above takes render code out of the sandbox ONLY when this
# names a reason (who, when, why); otherwise it is ignored, logged and reported by
# `manage.py check` (workflow/sandbox.py, "The production guard").
LABS_SANDBOX_OFF_EMERGENCY = env("LABS_SANDBOX_OFF_EMERGENCY", default="")

# Connect Production OAuth (for audit data extraction)
CONNECT_PRODUCTION_URL = env("CONNECT_PRODUCTION_URL", default="https://connect.dimagi.com")
CONNECT_OAUTH_CLIENT_ID = env("CONNECT_OAUTH_CLIENT_ID", default="")
CONNECT_OAUTH_CLIENT_SECRET = env("CONNECT_OAUTH_CLIENT_SECRET", default="")

# Labs synthetic sample data
# Set LABS_SYNTHETIC_GDRIVE_SA_KEY (env var, JSON blob or filesystem path) to
# enable the synthetic-opportunity feature. See docs/SYNTHETIC_OPPS.md.
# LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID is the Drive folder ID where dump output lands.
LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID = env("LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID", default="")

# Run each synthetic job (profiling, generation, cloning) on a standalone ECS Fargate
# task of its own, which a deploy does not stop (labs/synthetic/ecs_runner.py). Off
# locally and in tests; the labs worker task definition turns it on.
SYNTHETIC_JOBS_ON_ECS = env.bool("SYNTHETIC_JOBS_ON_ECS", default=False)
SYNTHETIC_ECS_CLUSTER = env("SYNTHETIC_ECS_CLUSTER", default="labs-jj-cluster")
SYNTHETIC_ECS_SERVICE = env("SYNTHETIC_ECS_SERVICE", default="labs-jj-worker")
SYNTHETIC_ECS_REGION = env("SYNTHETIC_ECS_REGION", default="us-east-1")
# Fargate task size per job (8 vCPU / 32 GB: a cohort profiles its opportunities in
# parallel, one process per vCPU) and how many may run at once.
SYNTHETIC_ECS_CPU = env("SYNTHETIC_ECS_CPU", default="8192")
SYNTHETIC_ECS_MEMORY = env("SYNTHETIC_ECS_MEMORY", default="32768")
SYNTHETIC_ECS_MAX_TASKS = env.int("SYNTHETIC_ECS_MAX_TASKS", default=6)
# Profile an opportunity with stream_profile (visits on disk, the case pool written as it
# is sampled) instead of profiler.profile (everything in memory). The same bundle either
# way (test_stream_profile, and byte-identical at 8k/16k/35k cases on a job machine).
# On by default; set it false to go back to the in-memory profiler.
SYNTHETIC_STREAM_PROFILE = env.bool("SYNTHETIC_STREAM_PROFILE", default=True)
# A job's own machine stops after this long, whatever the job is doing (the job is
# marked failed). A standalone task has no lifetime of its own, and the Celery time
# limits do not reach it. Six hours: an 8-opportunity cohort profile was still going
# at 2h20m on 2026-10-13.
SYNTHETIC_ECS_MAX_RUNTIME_SECONDS = env.int("SYNTHETIC_ECS_MAX_RUNTIME_SECONDS", default=6 * 3600)

# Long-running MCP tools run as durable jobs (connect_labs/mcp/jobs.py, which explains
# how a job survives a deploy). Worker jobs run under a soft limit kept below the Redis
# broker's one-hour visibility timeout; a tool that needs longer declares
# job_runner="standalone" and runs on a Fargate task of its own, which is available
# wherever synthetic jobs' is (the worker task definition sets SYNTHETIC_JOBS_ON_ECS).
MCP_JOBS_RUN_INLINE = env.bool("MCP_JOBS_RUN_INLINE", default=False)
# The most JSON one kept MCP result (`mcp_kept_result`, connect_labs/mcp/kept_results.py)
# may hold; a bigger one is refused ("ask for fewer rows") rather than kept.
KEPT_RESULT_MAX_BYTES = env.int("KEPT_RESULT_MAX_BYTES", default=5 * 1024 * 1024)
MCP_JOBS_ON_ECS = env.bool("MCP_JOBS_ON_ECS", default=SYNTHETIC_JOBS_ON_ECS)
MCP_JOB_SOFT_TIME_LIMIT = env.int("MCP_JOB_SOFT_TIME_LIMIT", default=45 * 60)
MCP_JOB_WAIT_SECONDS = env.float("MCP_JOB_WAIT_SECONDS", default=30)
MCP_JOB_LEASE_SECONDS = env.int("MCP_JOB_LEASE_SECONDS", default=120)
MCP_JOB_HEARTBEAT_SECONDS = env.int("MCP_JOB_HEARTBEAT_SECONDS", default=30)
MCP_JOB_MAX_ATTEMPTS = env.int("MCP_JOB_MAX_ATTEMPTS", default=3)
MCP_JOB_MAX_LIVE_PER_USER = env.int("MCP_JOB_MAX_LIVE_PER_USER", default=5)
MCP_JOB_RETENTION_DAYS = env.int("MCP_JOB_RETENTION_DAYS", default=7)
MCP_JOB_STANDALONE_CPU = env("MCP_JOB_STANDALONE_CPU", default="4096")
MCP_JOB_STANDALONE_MEMORY = env("MCP_JOB_STANDALONE_MEMORY", default="16384")
MCP_JOB_STANDALONE_MAX_RUNTIME_SECONDS = env.int("MCP_JOB_STANDALONE_MAX_RUNTIME_SECONDS", default=6 * 3600)
# LABS_SYNTHETIC_STOCK_IMAGES_FOLDER_ID is the Drive folder ID for stock images.
LABS_SYNTHETIC_STOCK_IMAGES_FOLDER_ID = env("LABS_SYNTHETIC_STOCK_IMAGES_FOLDER_ID", default="")
# Drive folders a workflow pipeline may read (data_source.type "gdrive"). A source's
# file or folder must sit somewhere under one of these; data a workflow should see is
# copied there. Empty = Drive pipeline sources are off. See gdrive_fetcher.py.
LABS_WORKFLOW_GDRIVE_ROOT_IDS = env.list("LABS_WORKFLOW_GDRIVE_ROOT_IDS", default=[])

# Labs admin allowlist — LOCAL DEV ONLY fallback for Connect test accounts that
# have no email address configured (e.g. username='matt', email='').
# In production, Dimagi staff are identified automatically by their @dimagi.com
# email returned from Connect OAuth introspection — no config needed there.
# Only set this in your local .env if your dev Connect account has no email.
# Example: LABS_ADMIN_USERNAMES=matt
LABS_ADMIN_USERNAMES = env.list("LABS_ADMIN_USERNAMES", default=[])

# The labs accounts that AI agents sign in as. A supply write made by one of
# them is recorded with actor_is_agent=True (supply_chain/history/calls.py), so
# its history can say an agent made the change, and weekly usage counts what they
# do on the web as agents' (ops/area_usage.py). Not a secret; the default is every
# agent that has a labs account today. Add one when an agent first signs in.
LABS_AGENT_ACCOUNT_EMAILS = env.list(
    "LABS_AGENT_ACCOUNT_EMAILS", default=["ace@dimagi-ai.com", "eva@dimagi-ai.com", "hal@dimagi-ai.com"]
)

# S3 bucket for exporting audit/workflow records as CSV backups.
# When None (default), all export calls are silently skipped.
LABS_EXPORTS_BUCKET = env("LABS_EXPORTS_BUCKET", default=None)

# AWS credentials for S3 export. On ECS the task IAM role is used instead
# (leave these unset in production). Set in .env for local testing.
LABS_AWS_ACCESS_KEY_ID = env("LABS_AWS_ACCESS_KEY_ID", default=None)
LABS_AWS_SECRET_ACCESS_KEY = env("LABS_AWS_SECRET_ACCESS_KEY", default=None)
LABS_AWS_SESSION_TOKEN = env("LABS_AWS_SESSION_TOKEN", default=None)
LABS_AWS_DEFAULT_REGION = env("LABS_AWS_DEFAULT_REGION", default="us-east-1")

# Open Chat Studio OAuth (for OCS API access)
OCS_URL = env("OCS_URL", default="https://www.openchatstudio.com")
OCS_OAUTH_CLIENT_ID = env("OCS_OAUTH_CLIENT_ID", default="")
OCS_OAUTH_CLIENT_SECRET = env("OCS_OAUTH_CLIENT_SECRET", default="")


# Twilio settings
TWILIO_ACCOUNT_SID = env("TWILIO_SID", default=None)
TWILIO_AUTH_TOKEN = env("TWILIO_TOKEN", default=None)
TWILIO_MESSAGING_SERVICE = env("TWILIO_MESSAGING_SERVICE", default=None)
MAPBOX_TOKEN = env("MAPBOX_TOKEN", default=None)

OPEN_EXCHANGE_RATES_API_ID = env("OPEN_EXCHANGE_RATES_API_ID", default=None)

# Waffle Settings
WAFFLE_FLAG_MODEL = "flags.Flag"
WAFFLE_CREATE_MISSING_FLAGS = True

WAFFLE_CREATE_MISSING_SWITCHES = True

# Self-hosted Umami analytics (first-party — no third-party trackers; GA4 was
# rejected: Google signs no BAA and OCR's authenticated-page tracking guidance
# applies to the whole app). Empty values disable tracking.
UMAMI_HOST_URL = env("UMAMI_HOST_URL", default="")
UMAMI_WEBSITE_ID = env("UMAMI_WEBSITE_ID", default="")
# Umami admin credentials for the labs-embedded analytics dashboard
# (/labs/analytics/ reads the Umami REST API server-side so viewers ride labs
# OAuth). Password injected from Secrets Manager in the deployed environment.
UMAMI_ADMIN_USERNAME = env("UMAMI_ADMIN_USERNAME", default="admin")
UMAMI_ADMIN_PASSWORD = env("UMAMI_ADMIN_PASSWORD", default="")

# OCS (Open Chat Studio) API Configuration
# ------------------------------------------------------------------------------
OCS_BASE_URL = env("OCS_BASE_URL", default="")
OCS_API_KEY = env("OCS_API_KEY", default="")
# Keys for OCS teams other than OCS_API_KEY's, by team slug: a JSON object, e.g.
# {"<team-slug>": "<key>"}. An ocs_sessions pipeline names its team (data_source.ocs_team)
# and reads with that team's key; the key itself never sits in a schema.
OCS_TEAM_API_KEYS = env.json("OCS_TEAM_API_KEYS", default={})
# The Open Chat Studio chatbot (public id) supply update links are sent through, offered as the
# default when a link is issued. Empty = the issuer must choose one.
SUPPLY_LINK_OCS_BOT = env("SUPPLY_LINK_OCS_BOT", default="")

# Supply's relationship ACL, phase 1: log what a relationship-based scope WOULD hide from a
# partner-standing reader, change nothing (supply_chain/access_shadow.py). One read in
# SUPPLY_ACL_SHADOW_SAMPLE is observed; 1 observes every read.
SUPPLY_ACL_SHADOW = env.bool("SUPPLY_ACL_SHADOW", default=True)
SUPPLY_ACL_SHADOW_SAMPLE = env.int("SUPPLY_ACL_SHADOW_SAMPLE", default=20)

# Scale Image Validation API Configuration (KMC weight verification)
# ------------------------------------------------------------------------------
SCALE_VALIDATION_API_URL = env(
    "SCALE_VALIDATION_API_URL",
    default="https://image-pipeline-scale-gw-4pc8jsfa.uc.gateway.dev",
)
SCALE_VALIDATION_API_KEY = env("SCALE_VALIDATION_API_KEY", default="")

# Duplicate-photo detection assessment
# ------------------------------------------------------------------------------
# Uses the SAME gateway host + key as scale validation (POST /detect_duplicates).
# The detector fetches images by presigned URL from Connect's
# /export/opportunity/<opp>/attachment_signed_url/ exporter, minted just-in-time.
# Hard cap on images sent per (FLW, day, photo-type) detection call.
DUPLICATE_DETECTION_MAX_IMAGES_PER_DAY = env.int("DUPLICATE_DETECTION_MAX_IMAGES_PER_DAY", default=40)

# Chatbot Widget Settings
# The CEA Feedback log Sheet, read live by Changes and feedback (connect_labs/effectiveness/feedback_log.py). The
# labs service account needs Viewer on it; empty = the page says the log is not connected.
CEA_FEEDBACK_LOG_SHEET = env("CEA_FEEDBACK_LOG_SHEET", default="")
CHATBOT_ID = env("CHATBOT_ID", default="")
CHATBOT_EMBED_KEY = env("CHATBOT_EMBED_KEY", default="")

# Labs MCP rate limits (per-user, per-time-window)
MCP_WRITE_RATE_LIMIT = env("MCP_WRITE_RATE_LIMIT", default="30/m")
# The ops_* reads of production's own statistics and audit trail (connect_labs/ops).
MCP_OPS_RATE_LIMIT = env("MCP_OPS_RATE_LIMIT", default="120/h")

# Sandboxed render code: requests in flight at once per USER, across all their open
# frames and tabs (connect_labs/utils/sandbox_inflight.py). Equal to one frame's own
# budget (RATE.workflow.inFlight in components/workflow/sandbox/protocol.ts), so a single
# frame never reaches it. 0 turns it off.
LABS_SANDBOX_USER_IN_FLIGHT = env.int("LABS_SANDBOX_USER_IN_FLIGHT", default=24)

# Canopy agent panel (the chat overlay on marketplace pages)
# ------------------------------------------------------------------------------
# Labs vouches for the signed-in person by SIGNING a statement about them, and
# canopy hands back a short-lived token for that visitor. The private half of
# the key pair lives here and never reaches a browser; canopy holds only the
# public half. See docs/canopy-agent-panel.md.
#
# Only WHERE labs and canopy meet, and the one secret, are settings. Everything
# else -- which agents labs shows, which may work with sensitive data, the default agent
# (which also names the canopy tenant), the runner flags, and whether canopy may
# act as the visitor at labs' MCP -- is chosen at Labs Admin › Canopy agents
# (labs/canopy_settings.py). Until someone saves there, no agent is offered.
#
# The panel is off unless all three below are set. Fail-closed on purpose: a
# partly configured panel is a launcher that opens on an error nobody can read
# from the page, so it should not render at all.
CANOPY_BASE_URL = env("CANOPY_BASE_URL", default="")
CANOPY_APP_NAME = env("CANOPY_APP_NAME", default="connect-labs")
# PEM. RSA-4096 (signs PS256) is what the crypto policy asks for; a legacy Ed25519
# / P-256 key still works (EdDSA / ES256). `manage.py canopy_signing_key` makes one;
# docs/canopy-agent-panel.md § Rotating the signing key is the order. Newlines
# survive an env var as literal "\n", which is how a task definition and a .env can
# both carry one.
CANOPY_SIGNING_KEY = env("CANOPY_SIGNING_KEY", default="").replace("\\n", "\n")
# Public halves of signing keys a rotation retired, pipe-separated PEMs: still
# published at /labs/canopy/jwks/ (and still verifying labs' own ID-JAGs) while
# canopy's caches and in-flight assertions age out. Not secret.
CANOPY_RETIRED_PUBLIC_KEYS = env("CANOPY_RETIRED_PUBLIC_KEYS", default="").replace("\\n", "\n")
# The JWS algorithms labs accepts on what canopy signs (its client assertion, DPoP
# proofs, statements, replies) and on its own ID-JAGs: comma-separated, a subset of
# the canopy SDK's contract.GRANT_ALGORITHMS. Empty = all of them. Narrowed to
# "PS256" once canopy and labs have both moved to RSA keys.
CANOPY_ACCEPTED_JWS_ALGORITHMS = env.list("CANOPY_ACCEPTED_JWS_ALGORITHMS", default=[])
# What the canopy SDK (`canopy_sdk.django`) reads. Not a second copy of the
# values above: a callable the SDK resolves on every read, so it sees them (and
# LABS_PUBLIC_URL, which later settings modules override, and the saved agent
# settings) as they are NOW, plus labs' page and scope registries. canopy's client
# id (the grant) is derived from CANOPY_BASE_URL there.
CANOPY_HOST = "connect_labs.labs.canopy.host_settings"
# Tell canopy which errors labs has, by class and place only (connect_labs/ops/error_reports.py).
# On in labs_aws, off elsewhere; CANOPY_REPORT_ERRORS=false is the off switch.
CANOPY_REPORT_ERRORS = env.bool("CANOPY_REPORT_ERRORS", default=False)

# Audit trail (HIPAA-bar access/change logging — see docs/AUDIT_LOGGING.md)
# ------------------------------------------------------------------------------
# S3 bucket for the immutable long-term archive (Object Lock, 6-year
# retention). When None, the nightly archive task is a no-op.
AUDIT_TRAIL_ARCHIVE_BUCKET = env("AUDIT_TRAIL_ARCHIVE_BUCKET", default=None)
# Days audit events stay hot in Postgres before the prune task removes rows
# whose day has a verified S3 archive object.
AUDIT_TRAIL_HOT_RETENTION_DAYS = env.int("AUDIT_TRAIL_HOT_RETENTION_DAYS", default=400)

# Prior-audit projection: may a STALE projection be served while its full rebuild
# runs on a worker, instead of the reader rebuilding it inline?
#
# Default False is EXACTLY today's behaviour, so the mechanism lands without
# changing production. It is off rather than on because what it buys is a
# question about production load, and the measurement that settles it needs real
# audit traffic against the current deploy (#1162) -- not a number picked from a
# plausible argument. Turning it on moves the full fetch-and-rebuild of every
# completed session off `/audit/api/<id>/bulk-data/`; it does NOT add a schedule
# or a service account -- see prior_audit_projection.schedule_stale_refresh,
# which is why it does not re-open the decision recorded in CELERY_BEAT_SCHEDULE
# below against a scheduled prior-audit job.
PRIOR_AUDIT_ASYNC_STALE_REFRESH = env.bool("PRIOR_AUDIT_ASYNC_STALE_REFRESH", default=False)

# Periodic audit-pipeline jobs. django_celery_beat's DatabaseScheduler syncs
# these entries into its DB-backed schedule at beat startup.
CELERY_BEAT_SCHEDULE = {
    # The area manifest and the last complete weeks of area usage, sent to canopy (ops/canopy_report.py).
    # Mondays, once the week has closed (UTC) and the nightly warehouse jobs are done.
    # Skips where labs is not a canopy site.
    "canopy-area-usage": {
        "task": "connect_labs.ops.tasks.report_to_canopy",
        "schedule": crontab(day_of_week=1, hour=5, minute=25),
    },
    # Messaging (connect_labs/messaging): queue again what a lost task left behind -- connect-id's
    # posts not yet processed, messages still queued. Returns at once while MESSAGING_ENABLED is off.
    "messaging-sweep": {
        "task": "connect_labs.messaging.tasks.sweep",
        "schedule": crontab(minute="*/5"),
    },
    # Messaging's schedule playbooks (each program's `messaging.playbooks`, trigger schedule): hourly,
    # once per period each (`PlaybookRun`). Nothing runs while MESSAGING_ENABLED is off.
    "messaging-schedules": {
        "task": "connect_labs.messaging.tasks.run_schedules",
        "schedule": crontab(minute=7),
    },
    # Canopy agents in Messaging (messaging/canopy_bridge): keep canopy's profile cache of each messaged
    # Connect Worker current (S2), and poll for agent replies a lost task or webhook left behind.
    # Return at once while the bridge is off.
    "canopy-bridge-sweep": {
        "task": "connect_labs.messaging.canopy_bridge.tasks.sweep",
        "schedule": crontab(minute="*/2"),
    },
    # Messaging: a summary for every thread that closed or timed out with none, so the next
    # conversation's brief is never blind to it (messaging/canopy_bridge/summaries.py). Returns at
    # once while MESSAGING_ENABLED is off.
    "messaging-fallback-summaries": {
        "task": "connect_labs.messaging.canopy_bridge.tasks.summarize_closed_threads",
        "schedule": crontab(minute="*/10"),
    },
    # Resume scheduled workflow runs whose worker died mid-job. Every deploy
    # hard-kills every task on both services with no drain (see
    # deploy-labs.yml's "Deploy services (hard cutover)" step -- a deliberate
    # tradeoff after three overlapping graceful deploys left 0 healthy tasks
    # behind the ALB), and dual-track audit batches run for hours, so a batch
    # being killed part-way through is routine rather than exceptional. Ten
    # minutes because the cost of a tick is one read per enabled schedule, and
    # the sweep can only act once a run has already been silent for
    # JOB_STALE_SECONDS (45m) anyway -- a finer tick wouldn't notice anything
    # sooner.
    # Delete the copied run behind public links past their expiry (workflow/public_shares.py).
    # Place every modelled opportunity's visits in their most local areas for the
    # cost-effectiveness pages (connect_labs/effectiveness/places.py). About a minute of
    # database time, so every six hours; pages only read the stored result.
    "impact-refresh-opportunity-places": {
        "task": "connect_labs.effectiveness.tasks.refresh_opportunity_places",
        "schedule": crontab(minute=23, hour="*/6"),
    },
    # Has a live model Sheet moved away from the vendored copy? (connect_labs/effectiveness/sheet_drift.py)
    # The Sheets are hand-edited by their owner, so the only way Labs hears of a change is to read them.
    # Make the places behind a scenario's answer before anyone waits for them (effectiveness/warm.py): a deploy, a data
    # load or a lapsed entry leaves them missing, and a page that finds them missing takes seven seconds to open.
    "effectiveness-warm-people": {
        "task": "connect_labs.effectiveness.tasks.warm_people",
        "schedule": crontab(minute="*/10"),
    },
    "effectiveness-check-model-sheets": {
        "task": "connect_labs.effectiveness.tasks.check_model_sheets",
        "schedule": crontab(minute=12, hour=6),
    },
    # Build the area picker's place list of every country organisations work in (solicitations/tasks.py),
    # so nobody waits ten seconds for the first look at one. Each list is built again weekly.
    "solicitations-prepare-place-lists": {
        "task": "connect_labs.solicitations.tasks.prepare_place_lists",
        "schedule": crontab(hour=1, minute=35),
    },
    # Connect Web: keep Formplayer's shared build cache warm for the apps workers can see, so a
    # worker's first open of a build costs only their restore (connect_web/tasks.py). A build that
    # already has a template costs Formplayer milliseconds; a redeployed Formplayer starts empty.
    "connect-web-warm-apps": {
        "task": "connect_labs.connect_web.tasks.warm_seen_apps",
        "schedule": crontab(minute=41),
    },
    "sweep-public-run-shares": {
        "task": "connect_labs.workflow.tasks.sweep_public_run_shares",
        "schedule": crontab(minute=17),
    },
    "resume-stale-workflow-runs": {
        "task": "connect_labs.workflow.tasks.sweep_stale_workflow_runs",
        "schedule": crontab(minute="*/10"),
    },
    # Stop synthetic jobs' own machines that overran their limit, and fail jobs whose
    # machine stopped without recording how it ended (labs/synthetic/ecs_runner.reap).
    # Ten minutes: ECS lists a stopped task for about an hour.
    "reap-synthetic-job-tasks": {
        "task": "connect_labs.labs.synthetic.tasks.reap_synthetic_job_tasks",
        "schedule": crontab(minute="*/10"),
    },
    # Queue each persistent CommCare project whose sync interval has elapsed
    # (connect_labs/hqdata/tasks.py). The tick is cheap: one query, a task per due project.
    "hqdata-sync-due-projects": {
        "task": "connect_labs.hqdata.tasks.sync_due_projects",
        "schedule": crontab(minute="*/5"),
    },
    # Keep the slow computed sources of kept-up-to-date CommCare projects computed, so their pages (campaign
    # coverage) are ready when opened instead of computing for their first viewer (connect_labs/hqdata/computed.py).
    "hqdata-refresh-computed-sources": {
        "task": "connect_labs.hqdata.tasks.refresh_computed_sources",
        "schedule": crontab(minute="*/10"),
    },
    # Long-running MCP jobs: fail ones that were lost, stop standalone tasks that overran
    # or record ones whose machine died, prune finished jobs past retention (mcp/jobs.py).
    "mcp-job-housekeeping": {
        "task": "connect_labs.mcp.tasks.mcp_job_housekeeping",
        "schedule": crontab(minute="*/2"),
    },
    # Kept tool results (labs-result://, connect_labs/mcp/kept_results.py) live a day; an
    # expired one already reads as `expired`, so hourly is only about not keeping rows.
    "sweep-kept-results": {
        "task": "connect_labs.mcp.tasks.sweep_kept_results",
        "schedule": crontab(minute=41),
    },
    "audit-trail-archive": {
        "task": "connect_labs.audit_trail.tasks.archive_audit_events",
        "schedule": crontab(hour=2, minute=15),
    },
    "audit-trail-canary": {
        "task": "connect_labs.audit_trail.tasks.emit_canary_event",
        "schedule": crontab(minute="*/30"),
    },
    # Example Claude calls through canopy, with invented inputs (ai/canopy_examples.py): is that
    # path up from labs, and how fast. One log line each. Skips where labs is not a canopy site.
    "claude-through-canopy-canary": {
        "task": "connect_labs.ai.tasks.try_claude_through_canopy",
        "schedule": crontab(minute="*/30"),
    },
    # De-identified exports (labsdata/exports.py): delete a signed-off file once it expires
    # and withdraw one nobody signed off. Hourly, because an expiry is a promise to delete.
    "sweep-space-exports": {
        "task": "connect_labs.labsdata.tasks.sweep_space_exports",
        "schedule": crontab(minute=23),
    },
    # Data spaces someone is working in (labsdata/upkeep.py): keep their visits and pipeline
    # output (p_*) loaded and their kept tables built, as the person, for the working day.
    # Each held space is its own task; a space nobody read for 12 hours costs nothing.
    "space-upkeep": {
        "task": "connect_labs.labsdata.tasks.space_upkeep",
        "schedule": crontab(minute="*/10"),
    },
    # NO prior-audit reconciliation entry, deliberately. It used to live here,
    # running daily under a named person's stored Connect token. The projection
    # is now populated just-in-time by the request that needs it -- authorised by
    # that request, with live credentials -- and staleness is bounded by
    # prior_audit_projection.STALE_AFTER, so a missed dual-write self-heals on the
    # next read. A scheduled job would add a standing credential grant to buy
    # something the read path already does.
    # Pulse ingest. Two speeds because user_visits costs 16KB/row on the wire
    # (99% discarded form_json) while the metadata endpoints cost ~560B/row —
    # see connect_labs/pulse/ingest.py. The FULL backfill remains a manual
    # one-shot (pulse_backfill_history) that must never stall the live tail;
    # history that is missing arrives through the nightly warehouse reconcile.
    # Every 15 min, not every 5. Timed inside the running worker rather than
    # inferred from task duration, because the first attempt at this note got it
    # wrong twice:
    #
    #   opp_org_program_list   4.0-5.1s   (four samples, consistent)
    #   a user_visits tail     0.091s     same client, same network
    #   token refresh          0.004s     cached, not a per-task cost
    #   mirroring 510 opps     0.791s     509 of them genuinely change each poll
    #   whole task, called     5.2-7.6s
    #   whole task, per Celery 8.3-14.1s
    #
    # So the list call is ~4.5s and NOT the 16s the task reports; the difference
    # between calling the task directly and Celery's own timing is dispatch
    # overhead, which for a task this short is comparable to the work itself.
    # At */5 this was ~40 min/day of worker time on a list whose contents change
    # on the order of days.
    #
    # The wider point for anyone tuning this: Pulse's remaining worker cost is
    # dominated by the NUMBER of task invocations, not by what any one of them
    # does. The tails fire 90 times in 90 minutes and each pays that same
    # few-second overhead.
    #
    # Nothing a viewer sees gets staler: the headline counts live events on top
    # of this baseline and the tails run every minute, so the baseline being 15
    # minutes old is invisible. The menus it feeds change when an opportunity is
    # created, not between polls.
    # Connect Workers (connect_labs/workers/tasks.py): which opportunities the sync identity
    # reads, hourly; and the cheap tier for each opportunity whose turn it is (30 min while
    # active, 6 h once its visits go dormant, daily when inactive), every five minutes.
    # Connect Web (connect_labs/connect_web/journey.py): drive the worker journey through the same
    # service + Formplayer code the UI uses -- sign in, list, open the player, answer one question,
    # never submit -- so a broken restore, token or engine is an ERROR (Sentry) within six hours, not
    # a person's discovery. Recorded as JourneyCheck rows; the worker picker shows staff the latest.
    "connect-web-journey-check": {
        "task": "connect_labs.connect_web.tasks.journey_check",
        "schedule": crontab(minute=29, hour="*/6"),
    },
    "workers-refresh-opportunities": {
        "task": "connect_labs.workers.tasks.refresh_opportunities",
        "schedule": crontab(minute=17),
    },
    "workers-sync-due": {
        "task": "connect_labs.workers.tasks.sync_due",
        "schedule": crontab(minute="*/5"),
    },
    "pulse-cheap-tier": {
        "task": "connect_labs.pulse.tasks.poll_cheap_tier",
        "schedule": crontab(minute="*/15"),
    },
    # Rates, derived country and the delivery-type resync. Hourly, not every
    # five minutes: their inputs move in hours, and each costs one query per
    # opportunity against a million-row table whether or not anything differs.
    # Partner identity is owned by the team that edits the LLO Directory, not
    # by whoever last deployed. Daily, early, so a correction made during the
    # working day is on the board the next morning.
    "pulse-partner-directory": {
        "task": "connect_labs.pulse.tasks.import_partner_directory",
        "schedule": crontab(hour=4, minute=20),
    },
    # Rounds still taking applications are re-read three more times a day, so the
    # round page keeps up with a busy call: four reads a day with the full one above.
    "marketplace-open-rounds": {
        "task": "connect_labs.marketplace.tasks.refresh_open_rounds",
        "schedule": crontab(hour="10,16,22", minute=20),
    },
    "pulse-slow-maintenance": {
        "task": "connect_labs.pulse.tasks.poll_slow_maintenance",
        "schedule": crontab(minute=7),
    },
    "pulse-visit-tail": {
        "task": "connect_labs.pulse.tasks.poll_visit_tail",
        "schedule": crontab(minute="*"),
    },
    # completed_works: ~53 B/row gzipped vs 1,346 for user_visits, so this
    # stream carries full history (~87MB for everything) while the visit tail
    # stays a rolling window.
    "pulse-works": {
        "task": "connect_labs.pulse.tasks.poll_works",
        "schedule": crontab(minute="*/2"),
    },
    # The warehouse reconcile (connect_labs/warehouse/reconcile.py): the core's visits
    # brought into line with Connect -- review status changes applied, deleted visits
    # removed. Two hours a night, resumable, by activity tier; done before the
    # 03:20 transforms that rebuild from it.
    "warehouse-reconcile": {
        "task": "connect_labs.pulse.tasks.warehouse_reconcile",
        "schedule": crontab(hour=21, minute=30),
        "kwargs": {"max_seconds": 7200},
    },
    # The warehouse transforms (connect_labs/warehouse/transforms.py): every table
    # derived from the synced core -- rollups, the night map's grid, Where we work --
    # rebuilt from it each night, in order, with each result recorded.
    "warehouse-transforms": {
        "task": "connect_labs.pulse.tasks.warehouse_transforms",
        "schedule": crontab(hour=3, minute=20),
    },
    # Recompute the cached display summary before its TTL lapses, so the
    # ~18s full-history aggregation never runs on a viewer's first paint.
    "pulse-summary-warm": {
        "task": "connect_labs.pulse.tasks.warm_summary_cache",
        "schedule": 60.0,
    },
    # The network directory's delivery answer aggregates the whole pulse spine.
    # It is cached in Redis for 30 minutes; refreshing every 10 means a filter
    # click never pays for it. See marketplace.queries.spine_first_service.
    "marketplace-network-warm": {
        "task": "connect_labs.marketplace.tasks.warm_network",
        "schedule": crontab(minute="*/10"),
    },
    # The nightly history catch-up (`backfill_visits`) is retired: the warehouse
    # reconcile walks every opportunity's export from its first visit and adds what is
    # missing, so a new opportunity, or one whose export the poller has just been given
    # access to, gets its whole history on its first reconcile. `pulse_backfill` stays as
    # a manual command.
    #
    # Works (`completed_works`) are re-read the same way: later status, payment date and
    # deletions only arrive on a re-read, and the whole stream is small (~87 MB).
    # Boundaries stay current: GRID3 and COD-AB checked monthly for a newer release than Labs
    # holds (connect_labs/labs/admin_boundaries/releases.py); ops_warehouse_status reports it.
    "boundary-releases": {
        "task": "connect_labs.pulse.tasks.boundary_releases",
        "schedule": crontab(day_of_month=1, hour=5, minute=0),
    },
    "warehouse-reconcile-works": {
        "task": "connect_labs.pulse.tasks.warehouse_reconcile_works",
        "schedule": crontab(hour=0, minute=0),
        "kwargs": {"max_seconds": 3600},
    },
}

# How long a computed display summary may be served from cache. The warmer
# refreshes every 60s, so viewers see data at most ~1 minute older than the
# poller has; 0 disables caching entirely (tests).
PULSE_SUMMARY_CACHE_SECONDS = env.int("PULSE_SUMMARY_CACHE_SECONDS", default=180)
# The 60s warm cadence is only for while someone is watching (a summary request
# in the last WATCHED seconds). Unwatched, the warmer refreshes every IDLE
# seconds -- it was ~80% of the shared database's CPU warming for nobody.
# 0 restores the unconditional 60s warm.
PULSE_SUMMARY_WATCHED_SECONDS = env.int("PULSE_SUMMARY_WATCHED_SECONDS", default=900)
PULSE_SUMMARY_IDLE_WARM_SECONDS = env.int("PULSE_SUMMARY_IDLE_WARM_SECONDS", default=900)
# The summary's full-history scans (the works spine and the connectivity window pass,
# ~15s of database time) are shared across warms for this long, so a watched display's
# 60s warm stops re-running them every minute. Money and the weekly trends can be this
# much older than the poller; live event counts and the hourly strip are not affected.
# 0 computes them on every build (tests).
PULSE_SUMMARY_SLOW_SECONDS = env.int("PULSE_SUMMARY_SLOW_SECONDS", default=600)

# Seconds to wait between pages of a history backfill. A full walk is ~1.6M rows
# off a production export endpoint that serialises every visit's form JSON, so
# the point is to be a steady trickle rather than to finish quickly. At the
# measured ~330 rows/sec and a 100-row page, 0.25s roughly halves the request
# rate; raise it if prod is under load, set 0 only for a one-opportunity catch-up.
PULSE_BACKFILL_PAGE_PAUSE = env.float("PULSE_BACKFILL_PAGE_PAUSE", default=0.25)

# How long visit-level rows survive AFTER being folded into the anonymous grid.
# Visits are the finest-grained records Pulse holds -- they carry no names or
# phone numbers (see pulse/models.py) but do carry per-visit GPS, timestamp and
# a worker hash, which is more resolvable than the ~1 km grid the map reads.
#
# Set to 0 to retain them indefinitely, which turns the table into a local fact
# store: any NEW aggregate becomes a query over local rows instead of a fresh
# ~1.6M-row pull over an API that ships each visit's full form JSON (~1 hour,
# ~2 GB). Storage is not the constraint -- no form_json is stored, so all
# history is roughly 300 MB. The trade is purely how much a compromise of the
# labs database would expose.
PULSE_EVENT_RETENTION_DAYS = env.int("PULSE_EVENT_RETENTION_DAYS", default=0)

# The Connect user Pulse polls as; their org membership defines what the
# dashboard can see. Must have logged into labs in a browser at least once so a
# refresh token exists. Refresh tokens have an absolute lifetime — if this user
# stops logging in, ingest stops, and PulseIngestHealth surfaces it.
#
# Named explicitly, and deliberately not derived from whoever happens to hold a
# token: the first prod deploy did derive it, picked an account with narrower
# org membership, and understated every headline figure ~5x without erroring.
#
# `jonathan` is Jonathan Jackson's labs account (jjackson@dimagi.com). The name
# is worth stating because it is not the obvious one — labs usernames come from
# Connect OAuth, so they are Connect handles, not email local-parts or GitHub
# names. There is no `jjackson` user on labs; `jjackson-admin` and
# `jjackson+test` exist but hold no Connect token. Confirm before changing it:
# `manage.py pulse_poller --list`.
#
# A stopgap until Pulse has a service account of its own. Overridable
# per-environment by the env var, or at runtime without a redeploy via
# `manage.py pulse_poller --set <username>`.
PULSE_POLLER_USERNAME = env("PULSE_POLLER_USERNAME", default="jonathan")
# The labs user the Connect Worker sync (connect_labs/workers) reads Connect as. Empty: Pulse's
# poller, whose org membership already defines what Pulse covers. A worker's profile covers exactly
# the opportunities this identity can read, and says so.
# The scheduled sync (beat) is off until switched on per deployment: its first run backfills
# every opportunity the sync identity can see, so turning it on is a deliberate act.
# Manual runs (manage.py connect_worker_sync, the worker_sync tool) work either way.
WORKERS_SYNC_ENABLED = env.bool("WORKERS_SYNC_ENABLED", default=False)
WORKERS_SYNC_USERNAME = env("WORKERS_SYNC_USERNAME", default="")
# A Connect Worker last active within this many days is "delivering"; after it, "inactive".
WORKERS_ACTIVE_DAYS = env.int("WORKERS_ACTIVE_DAYS", default=14)
# "30/m" → 30 writes per minute per user. Reads uncapped.
