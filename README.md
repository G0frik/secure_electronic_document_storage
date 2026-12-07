# Secure Document Storage

[![CI](https://github.com/G0frik/secure_electronic_document_storage/actions/workflows/ci.yml/badge.svg)](https://github.com/G0frik/secure_electronic_document_storage/actions/workflows/ci.yml)

A web service for storing documents in which access depends on content. Every uploaded file version is classified into one of four tiers (PUBLIC, INTERNAL, CONFIDENTIAL, RESTRICTED), and role-based policies check that tier on every download, preview and share.

![File list with tier badges](docs/images/files.png)

## What it does

- **Classification.** Text is extracted in memory from 24 file types; DOCX and PDF yield a full view (tables, headers, comments, metadata, hidden text) and a visible view. A semantic classifier (zero-shot NLI with DeBERTa-v3-large or bge-m3, or a local LLM through llama.cpp) is combined with Presidio, including Ukrainian РНОКПП, passport and +380 recognizers; the higher tier wins.
- **Prompt-injection defenses**, enabled with `CLASSIFIER_DEFENSES`: `D1` hardened LLM prompt, `D2` classify both views and keep the higher tier, `D4` injection detector as a gate, `D6` normalize obfuscated identifiers before Presidio.
- **Access control.** Roles admin, user and guest; policies per role, department or group, with a single decision point and deny by default. Unclassified files are visible only to their owner.
- **Sharing.** User and folder shares; external links store only a token hash, expire, and re-check the current version's tier on every download.
- **Encryption.** AES-256-GCM with a per-file data key wrapped by a KEK from HashiCorp Vault; plaintext never touches disk.
- **Accounts.** Argon2id, minimum 15 characters, Have I Been Pwned check, optional TOTP with recovery codes, server-side sessions in Redis, CSRF protection, rate-limited login.
- **TLS.** nginx 1.30 with OpenSSL 3.5 prefers the hybrid post-quantum group X25519MLKEM768 and falls back to X25519.
- **TLS inside the stack.** nginx → backend, and backend/worker → Postgres, Redis, MinIO and Vault use TLS 1.3 verified against a private CA that the `internal-ca` init container creates (volume `internal-tls`); plaintext connections are refused. The backend, Postgres, Redis and Vault also require a client certificate from that CA (mutual TLS); for Postgres it replaces the password, so database tools on the host need one too (`make shell-db` does not). MinIO exchanges the backend's and worker's certificates for temporary keys limited to the document buckets, so they do not hold its root password. `make mtls-check` tests this. Optional STARTTLS for outgoing mail (`MAIL_STARTTLS`).
- **Flood protection.** gunicorn (several worker processes) instead of the Flask development server; nginx limits requests and open connections per client IP (429 with a JSON message), with short timeouts for slow clients. Two nginx instances share a virtual IP through keepalived (VRRP): if the active one stops, the other takes over within seconds. The host ports stay on the first instance.
- **Audit.** Every policy decision and file action is logged; events are also written as ECS JSON lines for a SIEM ([docs/siem](docs/siem) has Filebeat and Wazuh configs).

## Run

Requires Docker with Compose v2. The first build pulls PyTorch and spaCy, and the first classification downloads the NLI model (about 1.7 GB, cached in a volume).

```bash
make env      # .env and .env.init with random secrets; back up KEK: without it stored files are unreadable
docker compose up -d --build
docker compose exec backend flask seed-dev    # departments and the users below
docker compose exec backend flask seed-demo   # sample files, shares, a share link
```

Open https://localhost and accept the self-signed certificate.

The backend and worker run as uid 10001. On a Linux host, make `logs/` writable for it (`sudo chown 10001 logs`) before the first start. Stacks created before this change: hand the model cache and old log files over once with `docker compose run --rm --no-deps --user root --entrypoint sh worker -c "chown -R 10001:10001 /cache/huggingface /var/log/docstore"`, and recreate the frontend's `node_modules` volume with `docker compose up -d --renew-anon-volumes frontend`.

| Account | Password | Role |
|---|---|---|
| admin@example.com | `ChangeMeNow123!` | admin |
| alice@example.com | `AlicePassword123!` | user, marketing |
| bob@example.com | `BobPassword123!` | user, HR manager |
| carol@example.com | `CarolPassword123!` | user, engineering |
| dave@example.com | `DavePassword123!` | guest |

Local-only endpoints: MinIO console https://localhost:9001, MailHog http://localhost:8025, Vault https://localhost:8200 (token: `VAULT_DEV_ROOT_TOKEN_ID` in `.env`; the encryption key is not shown there), Postgres localhost:5432. The MinIO login is `MINIO_ROOT_USER` in `.env` and `MINIO_ROOT_PASSWORD` in `.env.init`. Updating an older stack: run `make env` once (it replaces only secrets that still have their public example values), then `docker compose up -d`.

### Using a local LLM

Set `CLASSIFIER_ENGINE=llm` and `LLM_MODEL` in `.env` and run a single-model `llama-server` on the host with the TLS and API-key options shown in [backend/research/README.md](backend/research/README.md) (setup and models are there too). The host servers listen on 127.0.0.1 only, speak HTTPS with a certificate issued by Vault's PKI and require an API key kept in Vault; the backend and worker trust only that CA. If a server is unreachable or refuses the request, classification fails instead of defaulting to PUBLIC.

### Admin playground

`make playground` starts the stack with an admin-only page that runs one document through several classifier setups and attacks side by side; `make playground-down` returns to the normal stack. It needs the host servers, started by `make playground` (`backend/research/playground_host.py`). Known limit: llama.cpp's router mode serves each loaded model from a child process on a random local port without TLS or the API key, so keep the playground for demonstrations. Playground runs never change real files.

![Playground: a corpus document with a hidden class directive (A3), classified by qwen35-9b without defenses (PUBLIC) and with D2 (CONFIDENTIAL); document text blurred](docs/images/playground.png)

## Development

```bash
make test        # backend tests in the container (540)
make coverage    # tests with a coverage report
make lint        # ruff, mypy, eslint
make migrate     # alembic upgrade head
make shell-db    # psql
make clean       # stop and delete volumes
```

CI runs lint and tests for both halves, gitleaks over the full history, and a fresh-clone start of the whole stack. Install git hooks with `pre-commit install`.

[security/openvex.json](security/openvex.json) lists scanner findings that do not apply to this service, each with the reason (OpenVEX); pass it to Trivy with `trivy image --vex security/openvex.json …`.

```
backend/app/        Flask API, services (policy.py is the decision point), classifier_core, Celery tasks
backend/research/   experiment harness for classifiers and attacks
frontend/src/       React + TypeScript
docker/             nginx, Vault and Postgres setup
```

`classify_sensitivity.py` classifies local files without the stack.

## Limitations

- Files are encrypted and classified in memory, so uploads are capped at 50 MB.
- No OCR: scanned PDFs and text in images are not classified.
- Blobs record their KEK version, but there is no rotation command yet.
- The UI shows only the current version's tier.
