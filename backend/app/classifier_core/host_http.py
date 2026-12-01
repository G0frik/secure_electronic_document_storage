"""HTTP session for the model servers on the host (llama-server, research/nli_server.py).

Both secrets come from Vault: the bearer API key (KV `docstore/host-models`) and the private CA
that issued the servers' certificate (PKI). Only that CA is trusted for these servers. Without
Vault the session sends no key and trusts only the system CAs, so a real host server refuses the
request and classification fails closed.
"""

from __future__ import annotations

import tempfile

import requests

from app.logging_config import get_logger
from app.services.vault import get_vault_client, read_secret

log = get_logger(__name__)

_session: requests.Session | None = None


def _ca_pem() -> str | None:
    client = get_vault_client()
    if client is None:
        return None
    try:
        return str(client.secrets.pki.read_ca_certificate())
    except Exception as exc:  # no PKI mount: fall back to system CAs
        log.warning("host_http.ca_unavailable", error=str(exc))
        return None


def session() -> requests.Session:
    """One shared session per process: bearer key + CA file from Vault."""
    global _session
    if _session is None:
        s = requests.Session()
        key = read_secret("docstore/host-models", "api_key")
        if key:
            s.headers["Authorization"] = f"Bearer {key}"
        ca = _ca_pem()
        if ca:
            # requests wants a path; the CA certificate is public, so a temp file is fine
            with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as f:
                f.write(ca)
            s.verify = f.name
        _session = s
    return _session


def reset_session() -> None:
    """For tests: drop the cached session."""
    global _session
    _session = None
