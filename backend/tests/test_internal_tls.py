"""TLS between the containers: URLs built from INTERNAL_TLS_CA, test-DB URL, SMTP STARTTLS."""

from __future__ import annotations

import ssl
from unittest.mock import MagicMock, patch

import pytest

from app.config import Settings, settings
from app.models.notification import Notification
from app.services import vault
from app.tasks import notifications


@pytest.fixture
def component_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for var in ("DATABASE_URL", "TEST_DATABASE_URL", "REDIS_URL",
                "INTERNAL_TLS_CA", "INTERNAL_TLS_CERT", "INTERNAL_TLS_KEY"):  # fmt: skip
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("POSTGRES_PASSWORD", "pw")
    monkeypatch.setenv("REDIS_PASSWORD", "rpw")
    return monkeypatch


def test_without_ca_urls_stay_plaintext(component_env: pytest.MonkeyPatch) -> None:
    s = Settings(_env_file=None)
    assert s.database_url == "postgresql+psycopg://docstore:pw@db:5432/docstore"
    assert s.redis_url == "redis://:rpw@redis:6379/0"


def test_with_ca_urls_verify_the_server(component_env: pytest.MonkeyPatch) -> None:
    component_env.setenv("INTERNAL_TLS_CA", "/tls/ca.crt")
    s = Settings(_env_file=None)
    assert s.database_url.endswith("/docstore?sslmode=verify-full&sslrootcert=/tls/ca.crt")
    assert s.redis_url == (
        "rediss://:rpw@redis:6379/0?ssl_cert_reqs=required&ssl_ca_certs=/tls/ca.crt"
    )
    # the test database keeps the TLS settings (the CA path contains slashes)
    assert s.effective_test_database_url == (
        "postgresql+psycopg://docstore:pw@db:5432/docstore_test"
        "?sslmode=verify-full&sslrootcert=/tls/ca.crt"
    )


def test_with_client_certificate_urls_present_it(component_env: pytest.MonkeyPatch) -> None:
    component_env.setenv("INTERNAL_TLS_CA", "/tls/ca.crt")
    component_env.setenv("INTERNAL_TLS_CERT", "/tls/client.crt")
    component_env.setenv("INTERNAL_TLS_KEY", "/tls/client.key")
    s = Settings(_env_file=None)
    assert s.database_url.endswith(
        "&sslrootcert=/tls/ca.crt&sslcert=/tls/client.crt&sslkey=/tls/client.key"
    )
    assert s.redis_url.endswith(
        "&ssl_ca_certs=/tls/ca.crt&ssl_certfile=/tls/client.crt&ssl_keyfile=/tls/client.key"
    )


def test_explicit_urls_are_used_as_given(component_env: pytest.MonkeyPatch) -> None:
    component_env.setenv("INTERNAL_TLS_CA", "/tls/ca.crt")
    component_env.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h:5432/d")
    assert Settings(_env_file=None).database_url == "postgresql+psycopg://u:p@h:5432/d"


def test_vault_client_presents_the_certificate(monkeypatch: pytest.MonkeyPatch) -> None:
    for var, value in {
        "VAULT_ADDR": "https://vault:8200",
        "VAULT_TOKEN": "t",
        "INTERNAL_TLS_CA": "/tls/ca.crt",
        "INTERNAL_TLS_CERT": "/tls/client.crt",
        "INTERNAL_TLS_KEY": "/tls/client.key",
    }.items():
        monkeypatch.setenv(var, value)
    vault.reset_vault_cache()
    with patch("hvac.Client") as client:
        vault.get_vault_client()
    vault.reset_vault_cache()
    assert client.call_args.kwargs["verify"] == "/tls/ca.crt"
    assert client.call_args.kwargs["cert"] == ("/tls/client.crt", "/tls/client.key")


@pytest.mark.parametrize("starttls", [True, False])
def test_email_starttls_verifies_the_certificate(
    app, db_session, seeded_user, monkeypatch: pytest.MonkeyPatch, starttls: bool
) -> None:
    n = Notification(
        recipient_user_id=seeded_user.id, action_type="test.mail", title="t", body=None,
        severity="info",
    )  # fmt: skip
    db_session.add(n)
    db_session.commit()
    monkeypatch.setattr(notifications, "create_app", lambda: app)
    monkeypatch.setattr(settings, "notifications_email_enabled", True)
    monkeypatch.setattr(settings, "mail_starttls", starttls)
    smtp = MagicMock()
    monkeypatch.setattr(notifications.smtplib, "SMTP", smtp)

    assert notifications.send_email_for_notification(str(n.id)) == "sent"

    server = smtp.return_value.__enter__.return_value
    server.send_message.assert_called_once()
    if starttls:
        ctx = server.starttls.call_args.kwargs["context"]
        assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    else:
        server.starttls.assert_not_called()
