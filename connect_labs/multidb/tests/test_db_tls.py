"""config/db_tls.py: the DB_SSLMODE switch and the verify-full probe."""

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command

from config.db_tls import RDS_CA_BUNDLE, apply_tls, probe
from config.redis_url import pin_celery_broker_url, with_auth

PG = "django.contrib.gis.db.backends.postgis"


def _dbs():
    return {"default": {"ENGINE": PG, "OPTIONS": {"connect_timeout": 10}}, "other": {"ENGINE": "x.sqlite3"}}


def test_unset_changes_nothing():
    dbs = _dbs()
    assert apply_tls(dbs, "") == _dbs()


def test_verify_full_sets_mode_and_bundle_on_postgres_only():
    dbs = apply_tls(_dbs(), "verify-full")
    assert dbs["default"]["OPTIONS"] == {
        "connect_timeout": 10,
        "sslmode": "verify-full",
        "sslrootcert": str(RDS_CA_BUNDLE),
    }
    assert "OPTIONS" not in dbs["other"]


def test_setting_overrides_url_sslmode_and_rollback_drops_rootcert():
    dbs = _dbs()
    dbs["default"]["OPTIONS"].update(sslmode="disable", sslrootcert="/old.pem")
    assert apply_tls(dbs, "require")["default"]["OPTIONS"]["sslmode"] == "require"
    assert "sslrootcert" not in dbs["default"]["OPTIONS"]


def test_bundle_ships_with_the_code_and_holds_the_labs_rds_ca():
    pem = RDS_CA_BUNDLE.read_text()
    assert pem.count("BEGIN CERTIFICATE") > 10
    # labs-jj-postgres uses rds-ca-rsa2048-g1 (infra/labs-core.yml).
    from cryptography import x509

    subjects = [c.subject.rfc4514_string() for c in x509.load_pem_x509_certificates(pem.encode())]
    assert any("Amazon RDS us-east-1 Root CA RSA2048 G1" in s for s in subjects)


def test_verifying_mode_without_bundle_refuses_to_start(tmp_path):
    with pytest.raises(ImproperlyConfigured, match="missing"):
        apply_tls(_dbs(), "verify-full", tmp_path / "nope.pem")


def test_unknown_mode_refuses():
    with pytest.raises(ImproperlyConfigured):
        apply_tls(_dbs(), "verify_full")


@pytest.mark.django_db
def test_probe_reports_success_without_touching_the_real_connection():
    # The test database has no TLS; "prefer" connects in the clear and still proves the probe
    # opens its own connection with the alias's settings.
    result = probe("default", sslmode="prefer")
    assert result.ok, result.detail
    assert result.line().startswith("DB_TLS_PROBE alias=default ok=true")


@pytest.mark.django_db
def test_probe_reports_a_failure_instead_of_raising():
    # verify-full against a server without TLS (or with a certificate the bundle does not
    # sign) must come back ok=false, never an exception.
    result = probe("default", sslmode="verify-full")
    if result.ok:
        pytest.skip("this test database really does serve a certificate the RDS CA signs")
    assert "ok=false" in result.line()


@pytest.mark.django_db
def test_command_no_fail_always_exits_zero(capsys):
    call_command("db_tls_check", "--no-fail")
    assert "DB_TLS_PROBE alias=default" in capsys.readouterr().out


# --- config/redis_url.py ------------------------------------------------------


@pytest.mark.parametrize(
    "url, token, expected",
    [
        ("redis://h:6379/0", "", "redis://h:6379/0"),
        ("rediss://h:6379/0", "t0k", "rediss://:t0k@h:6379/0"),
        ("rediss://h/2", "a/b+c", "rediss://:a%2Fb%2Bc@h/2"),
        ("rediss://:already@h:6379/0", "t0k", "rediss://:already@h:6379/0"),
        ("rediss://default@h:6379/0", "t0k", "rediss://default:t0k@h:6379/0"),
        ("", "t0k", ""),
    ],
)
def test_redis_with_auth(url, token, expected):
    assert with_auth(url, token) == expected


def test_celery_prefers_the_environment_variable_over_the_setting(monkeypatch):
    """The hazard itself: why the authed setting alone was not enough (2026-12-16)."""
    from celery import Celery

    monkeypatch.setenv("CELERY_BROKER_URL", "rediss://h:6379/0")
    app = Celery("t", set_as_current=False)
    app.conf.broker_url = "rediss://:t0k@h:6379/0"
    assert app.conf.broker_url == "rediss://h:6379/0"


def test_pinned_broker_url_is_what_celery_uses(monkeypatch):
    from celery import Celery

    monkeypatch.setenv("CELERY_BROKER_URL", "rediss://h:6379/0")
    authed = pin_celery_broker_url(with_auth("rediss://h:6379/0", "t0k"))
    app = Celery("t", set_as_current=False)
    app.conf.broker_url = authed
    assert app.conf.broker_url == "rediss://:t0k@h:6379/0"


def test_labs_celery_app_uses_the_broker_setting():
    from django.conf import settings

    from config.celery_app import app

    assert app.conf.broker_url == settings.CELERY_BROKER_URL
