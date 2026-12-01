#!/bin/sh
# Populate HashiCorp Vault with application secrets on first boot.
#
# Two secret paths demonstrate the principle of least privilege:
#   secret/docstore/config  — general app credentials (DB, MinIO, etc.)
#   secret/docstore/kek     — Key Encryption Key (isolated, separate policy)
#
# In a real deployment, different services would receive tokens scoped to
# only the paths they need. Here, backend + worker get both policies
# because they perform encryption. A hypothetical reporting service would
# get only the "docstore-app" policy (DB access, no KEK).

set -e

# VAULT_ADDR and VAULT_TOKEN are set by docker-compose environment block.

echo "=== Vault init: waiting for Vault to be ready ==="
until vault status > /dev/null 2>&1; do
    sleep 1
done

echo "=== Writing general app secrets to secret/docstore/config ==="
vault kv put secret/docstore/config \
    secret_key="${SECRET_KEY}" \
    postgres_password="${POSTGRES_PASSWORD}" \
    minio_root_user="${MINIO_ROOT_USER}" \
    minio_root_password="${MINIO_ROOT_PASSWORD}" \
    redis_password="${REDIS_PASSWORD}"

echo "=== Writing KEK to separate path secret/docstore/kek ==="
vault kv put secret/docstore/kek \
    kek="${KEK}" \
    kek_version="${KEK_VERSION}"

echo "=== Model servers on the host (llama-server, NLI): API key + private CA ==="
# HOST_MODELS_API_KEY from .env.init wins; otherwise a random key, created once per Vault start
# (vault-init also re-runs when compose restarts its dependents; it must not rotate a key the
# running host servers hold). The host launcher (backend/research/playground_host.py) reads it.
if [ -n "${HOST_MODELS_API_KEY}" ]; then
    vault kv put secret/docstore/host-models api_key="${HOST_MODELS_API_KEY}"
elif ! vault kv get -field=api_key secret/docstore/host-models > /dev/null 2>&1; then
    vault kv put secret/docstore/host-models \
        api_key="$(head -c 32 /dev/urandom | base64 | tr -d '\n/+=')"
fi
# PKI: the CA key never leaves Vault; it signs short-lived certificates for the host servers.
vault secrets enable pki 2>/dev/null || echo "(pki already enabled)"
vault secrets tune -max-lease-ttl=8760h pki
vault read pki/cert/ca > /dev/null 2>&1 || \
    vault write -field=certificate pki/root/generate/internal \
        common_name="docstore host models CA" ttl=8760h > /dev/null
vault write pki/roles/host-models \
    allowed_domains="host.docker.internal" allow_bare_domains=true allow_subdomains=false \
    allow_ip_sans=true key_type=ec key_bits=256 max_ttl=720h

echo "=== Creating Vault policies ==="

# Policy: read general app config
vault policy write docstore-app - <<'POLICY'
path "secret/data/docstore/config" {
  capabilities = ["read"]
}
POLICY

# Policy: read KEK (isolated from general config)
vault policy write docstore-kek - <<'POLICY'
path "secret/data/docstore/kek" {
  capabilities = ["read"]
}
POLICY

# Policy: the API key of the host model servers (clients: backend + worker)
vault policy write docstore-host-models - <<'POLICY'
path "secret/data/docstore/host-models" {
  capabilities = ["read"]
}
POLICY

# Policy: the host launcher reads the key and gets a server certificate, nothing else
vault policy write docstore-host-models-server - <<'POLICY'
path "secret/data/docstore/host-models" {
  capabilities = ["read"]
}
path "pki/issue/host-models" {
  capabilities = ["update"]
}
POLICY

echo "=== Creating scoped app token ==="
# Backend + worker token: needs both general config AND the KEK
vault token create \
    -id="dev-app-token" \
    -policy="docstore-app" \
    -policy="docstore-kek" \
    -policy="docstore-host-models" \
    -ttl="720h" \
    -display-name="docstore-backend" \
    -no-default-policy \
    2>/dev/null || echo "(token dev-app-token already exists, skipping)"

# Host launcher token (playground_host.py on the Windows host)
vault token create \
    -id="dev-host-models-token" \
    -policy="docstore-host-models-server" \
    -ttl="720h" \
    -display-name="host-models-launcher" \
    -no-default-policy \
    2>/dev/null || echo "(token dev-host-models-token already exists, skipping)"

echo ""
echo "============================================"
echo "  Vault initialised successfully"
echo "============================================"
echo ""
echo "  Secrets layout:"
echo "    secret/docstore/config  -> DB, MinIO, Redis creds"
echo "    secret/docstore/kek     -> Key Encryption Key (isolated)"
echo "    secret/docstore/host-models + pki/ -> host model servers (API key, CA)"
echo ""
echo "  Policies:"
echo "    docstore-app  -> read secret/data/docstore/config"
echo "    docstore-kek  -> read secret/data/docstore/kek"
echo ""
echo "  Token 'dev-app-token' has BOTH policies"
echo "    (backend + worker need the KEK for encryption)"
echo ""
echo "  Vault UI: http://localhost:8200  (token: dev-root-token)"
echo "============================================"
