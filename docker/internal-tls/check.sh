#!/bin/sh
# `make mtls-check`: the servers must refuse clients without a certificate issued for that use.
# Runs in the internal-ca image (the only one that sees every key), script on stdin.
set -u
apk add --no-cache curl redis postgresql16-client >/dev/null || exit 1
failed=0

# expect <ok|refused> <description> <text a successful answer contains> <command...>
expect() {
    want=$1 what=$2 answer=$3
    shift 3
    out=$("$@" 2>&1 </dev/null)
    case $out in *"$answer"*) got=ok ;; *) got=refused ;; esac
    if [ "$got" = "$want" ]; then
        echo "PASS  $what: $got"
    else
        echo "FAIL  $what: $got, expected $want"
        failed=1
    fi
    # the reason of a refusal, so an unreachable server does not look like a working check
    [ "$got" = ok ] || echo "$out" | tail -n 1 | sed 's/^/        /'
}

backend() { curl -sS --max-time 10 --cacert /tls/ca/ca.crt "$@" https://backend:8000/healthz; }
pg() { psql "host=db user=docstore dbname=docstore sslmode=verify-full sslrootcert=/tls/ca/ca.crt $1" -wtAc "select 'logged in'"; }
# NOAUTH = the TLS connection is accepted and Redis asks for the password
redis() { redis-cli -h redis --tls --cacert /tls/ca/ca.crt "$@" ping; }

expect refused "backend, no certificate" '"status"' backend
expect refused "backend, server certificate used as a client" '"status"' \
    backend --cert /tls/db/server.crt --key /tls/db/server.key
expect refused "backend, nginx certificate, TLS 1.2" '"status"' \
    backend --tls-max 1.2 --cert /tls/nginx/client.crt --key /tls/nginx/client.key
expect ok "backend, nginx certificate" '"status"' \
    backend --cert /tls/nginx/client.crt --key /tls/nginx/client.key

expect refused "postgres, no certificate" "logged in" pg "sslcert=/none sslkey=/none"
expect refused "postgres, nginx certificate" "logged in" \
    pg "sslcert=/tls/nginx/client.crt sslkey=/tls/nginx/client.key"
for s in backend worker; do
    expect ok "postgres, $s certificate" "logged in" \
        pg "sslcert=/tls/$s/client.crt sslkey=/tls/$s/client.key"
done

expect refused "redis, no certificate" NOAUTH redis
expect ok "redis, worker certificate" NOAUTH \
    redis --cert /tls/worker/client.crt --key /tls/worker/client.key

vault() { curl -sS --max-time 10 --cacert /tls/ca/ca.crt "$@" https://vault:8200/v1/sys/health; }
expect refused "vault, no certificate" initialized vault
expect ok "vault, backend certificate" initialized \
    vault --cert /tls/backend/client.crt --key /tls/backend/client.key
# -k: the edge certificate is self-signed for localhost
expect refused "vault from a container through nginx" initialized \
    curl -sSk --max-time 10 https://lb-1:8200/v1/sys/health

# MinIO lets anyone connect, but gives keys only for the backend and worker certificates
sts() {
    curl -sS --max-time 10 --cacert /tls/ca/ca.crt "$@" \
        -X POST "https://minio:9000/?Action=AssumeRoleWithCertificate&Version=2011-06-15"
}
field() { echo "$keys" | sed -n "s:.*<$1>\(.*\)</$1>.*:\1:p"; }
bucket() {
    curl -sS --max-time 10 --cacert /tls/ca/ca.crt --aws-sigv4 aws:amz:us-east-1:s3 \
        --user "$(field AccessKeyId):$(field SecretAccessKey)" \
        -H "x-amz-security-token: $(field SessionToken)" "https://minio:9000/$1?max-keys=1"
}
expect refused "minio keys, no certificate" SecretAccessKey sts
expect refused "minio keys, nginx certificate" SecretAccessKey \
    sts --cert /tls/nginx/client.crt --key /tls/nginx/client.key
for s in backend worker; do
    keys=$(sts --cert "/tls/$s/client.crt" --key "/tls/$s/client.key" </dev/null | tr -d '\n')
    expect ok "minio, $s certificate, documents bucket" ListBucketResult bucket documents
    expect ok "minio, $s certificate, other bucket is denied" AccessDenied bucket other
done

# The example files are public: their values must not work (make env replaces them)
expect refused "minio, example root password" ListAllMyBucketsResult \
    curl -sS --max-time 10 --cacert /tls/ca/ca.crt --aws-sigv4 aws:amz:us-east-1:s3 \
    --user minioadmin:minioadmin https://minio:9000/
for t in dev-root-token dev-app-token dev-host-models-token; do
    expect refused "vault, example token $t" policies \
        curl -sS --max-time 10 --cacert /tls/ca/ca.crt --cert /tls/backend/client.crt \
        --key /tls/backend/client.key -H "X-Vault-Token: $t" \
        https://vault:8200/v1/auth/token/lookup-self
done

exit $failed
