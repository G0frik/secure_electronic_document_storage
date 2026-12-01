"""Host model servers: the shared session carries the Vault API key and trusts only the Vault CA."""

from __future__ import annotations

import pytest
import responses

from app.classifier_core import host_http, zero_shot
from app.classifier_core.llm import LlmEngine

CA = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"


@pytest.fixture
def vault_secrets(monkeypatch):  # type: ignore[no-untyped-def]
    def set_(key: str | None, ca: str | None) -> None:
        host_http.reset_session()
        monkeypatch.setattr(host_http, "read_secret", lambda path, k: key)
        monkeypatch.setattr(host_http, "_ca_pem", lambda: ca)

    yield set_
    host_http.reset_session()


def test_session_sends_the_vault_key_and_trusts_only_the_vault_ca(vault_secrets) -> None:
    vault_secrets("k3y", CA)
    s = host_http.session()
    assert s.headers["Authorization"] == "Bearer k3y"
    with open(s.verify, encoding="utf-8") as f:  # type: ignore[arg-type]
        assert f.read() == CA


def test_without_vault_no_key_and_system_cas(vault_secrets) -> None:
    vault_secrets(None, None)
    s = host_http.session()
    assert "Authorization" not in s.headers
    assert s.verify is True


def test_no_vault_client_means_no_ca(monkeypatch) -> None:
    monkeypatch.setattr(host_http, "get_vault_client", lambda: None)
    assert host_http._ca_pem() is None


@responses.activate
def test_llm_and_nli_requests_carry_the_key(vault_secrets) -> None:
    vault_secrets("k3y", None)
    answer = '{"tier": "public", "categories": []}'
    responses.add(responses.POST, "https://llm.test/v1/chat/completions",
                  json={"choices": [{"message": {"content": answer}}]})  # fmt: skip
    responses.add(responses.POST, "https://nli.test/zero-shot",
                  json={"scores": dict.fromkeys(zero_shot.CATEGORIES, 0.0)})  # fmt: skip
    LlmEngine("https://llm.test", "m", "classify_v1", 42).classify("hello")
    zero_shot.remote_zero_shot("https://nli.test", "m", "hello", 400)
    assert [c.request.headers["Authorization"] for c in responses.calls] == ["Bearer k3y"] * 2
