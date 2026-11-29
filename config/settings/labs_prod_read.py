"""The production READ task (``deploy/task-definitions/read.json``): labs' code, none of its keys.

``run-labs-command.yml`` with ``mode: read`` runs a sealed ``manage.py shell -c`` snippet on
this settings module. It is ``labs_aws`` with everything that could act removed:

* the database login is ``labs_prod_reader`` (``connect_labs/labs/prod_reader.py``): SELECT
  only, credential tables denied, read-only by default -- enforced by Postgres, whatever the
  snippet does. The connection asks for a read-only session too.
* no app secret is in the environment, and booting with one refuses (``FORBIDDEN_ENV``): no
  ``LABS_FIELD_ENCRYPTION_KEYS`` (so an ``EncryptedTextField`` -- a person's Connect / HQ / OCS
  tokens, a pool worker's password -- raises ``EncryptionKeyError`` instead of decrypting), no
  OAuth client secrets, API keys, signing keys, the app's ``DATABASE_URL`` or ``SECRET_KEY``.
* no Redis: the cache never holds anything (Django's dummy backend, which reads exactly like
  production with Redis down -- a miss) and Celery has no broker, so ``.delay()`` fails instead
  of queueing work for the worker, which holds every secret. The task's security group cannot
  reach Redis either (``infra/labs-prod-read.yml``).
* no email, no Sentry, and a task role with no AWS permissions (S3 calls are AccessDenied).

``SECRET_KEY`` is random per process: nothing this task signs is valid anywhere else.
Runbook: ``infra/PROD_READ.md``.
"""

import os
import secrets

from django.core.exceptions import ImproperlyConfigured

#: Names that must not be in the read task's environment. Every ``secrets[]`` entry of
#: web.json / worker.json is here (``test_prod_read_task.py`` fails when one is not).
FORBIDDEN_ENV = frozenset(
    {
        "DATABASE_URL",
        "SECONDARY_DATABASE_URL",
        "RDS_PASSWORD",
        "DJANGO_SECRET_KEY",
        "LABS_FIELD_ENCRYPTION_KEYS",
        "LABSDATA_READER_PASSWORD",
        "CONNECT_OAUTH_CLIENT_ID",
        "CONNECT_OAUTH_CLIENT_SECRET",
        "COMMCARE_OAUTH_CLIENT_ID",
        "COMMCARE_OAUTH_CLIENT_SECRET",
        "COMMCARE_OAUTH_CLI_CLIENT_ID",
        "OCS_OAUTH_CLIENT_ID",
        "OCS_OAUTH_CLIENT_SECRET",
        "OCS_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "SCALE_VALIDATION_API_KEY",
        "LABS_SYNTHETIC_GDRIVE_SA_KEY",
        "CANOPY_SIGNING_KEY",
        "EMBED_EXAMPLE_PRIVATE_KEY",
        "UMAMI_ADMIN_PASSWORD",
        "SENTRY_DSN",
        "MAPBOX_TOKEN",
        "CONNECT_WEB_FORMPLAYER_KEY",
        "CONNECT_WEB_PERSONALID_CLIENT_ID",
        "CONNECT_WEB_HQ_CLIENT_ID",
        "CONNECT_WEB_POOL_JSON",
        "REDIS_URL",
        "CELERY_BROKER_URL",
    }
)

_present = sorted(name for name in FORBIDDEN_ENV if os.environ.get(name))
if _present:
    raise ImproperlyConfigured(
        "config.settings.labs_prod_read refuses to start with app secrets in its environment: "
        + ", ".join(_present)
        + ". The read task carries none of them (deploy/task-definitions/read.json)."
    )

# Set before labs_aws reads it, so nothing on the way can sign with an empty key.
os.environ["DJANGO_SECRET_KEY"] = secrets.token_urlsafe(50)

from .labs_aws import *  # noqa: E402,F401,F403
from .labs_aws import env  # noqa: E402

os.environ.pop("DJANGO_SECRET_KEY", None)

#: Read by run_sealed (only ``shell -c`` runs here) and anything else that must know.
LABS_PROD_READ = True

DATABASES = {
    "default": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": env("LABS_PROD_READ_DB_NAME"),
        "USER": env("LABS_PROD_READ_DB_USER", default="labs_prod_reader"),
        "PASSWORD": env("LABS_PROD_READ_DB_PASSWORD"),
        "HOST": env("LABS_PROD_READ_DB_HOST"),
        "PORT": env("LABS_PROD_READ_DB_PORT", default="5432"),
        "CONN_MAX_AGE": 0,
        "ATOMIC_REQUESTS": False,
        # The role's own defaults already say this; the session asks again.
        "OPTIONS": {
            "options": "-c default_transaction_read_only=on",
            "sslmode": env("LABS_PROD_READ_DB_SSLMODE", default="require"),
        },
    }
}
DATABASE_ROUTERS = []
SECONDARY_DB_ALIAS = None

LABS_FIELD_ENCRYPTION_KEYS = []
LABSDATA_READER_PASSWORD = ""

CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
# An address that cannot resolve: a publish fails loudly instead of queueing work somewhere.
CELERY_BROKER_URL = "redis://prod-read-has-no-broker.invalid:6379/0"
CELERY_RESULT_BACKEND = None
CELERY_TASK_ALWAYS_EAGER = False

LABS_EMAIL_ENABLED = False
EMAIL_BACKEND = "connect_labs.utils.email.NotConfiguredEmailBackend"
SENTRY_DSN = ""

for _name in (
    "CONNECT_OAUTH_CLIENT_ID",
    "CONNECT_OAUTH_CLIENT_SECRET",
    "COMMCARE_OAUTH_CLIENT_ID",
    "COMMCARE_OAUTH_CLIENT_SECRET",
    "OCS_OAUTH_CLIENT_ID",
    "OCS_OAUTH_CLIENT_SECRET",
    "OCS_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "CANOPY_SIGNING_KEY",
):
    globals()[_name] = ""
