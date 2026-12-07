#!/bin/sh
# Private CA for TLS between the containers. Runs once per `docker compose up`, idempotent:
# the CA and existing certificates are kept; a missing service certificate is issued.
#
# Volume layout (each service mounts only its own directory via compose `subpath`):
#   ca-private/ca.key   CA key, mounted by no service
#   ca/ca.crt           CA certificate, for clients that only verify (init jobs)
#   <service>/          ca.crt and, owned by the service's uid (keys mode 600):
#                       server.crt, server.key   if it accepts connections
#                       client.crt, client.key   if it connects to others (mutual TLS)
#   minio/              public.crt, private.key, CAs/ca.crt (MinIO's --certs-dir layout)
set -eu
cd /tls
mkdir -p ca-private ca
chmod 700 ca-private

if [ ! -f ca-private/ca.key ]; then
    echo "internal-tls: creating CA"
    openssl ecparam -name prime256v1 -genkey -noout -out ca-private/ca.key
    openssl req -x509 -new -key ca-private/ca.key -sha256 -days 3650 \
        -subj "/CN=docstore internal CA" -out ca/ca.crt \
        -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
        -addext "keyUsage=critical,keyCertSign,cRLSign"
fi
chmod 600 ca-private/ca.key
chmod 644 ca/ca.crt

# issue <server|client> <dir> <uid> <name>: certificate valid only for that side of a connection
issue() {
    kind=$1 dir=$2 uid=$3 name=$4
    mkdir -p "$dir"
    if [ ! -f "$dir/$kind.crt" ]; then
        echo "internal-tls: issuing $kind certificate for $name"
        openssl ecparam -name prime256v1 -genkey -noout -out "$dir/$kind.key"
        openssl req -new -key "$dir/$kind.key" -subj "/CN=$name" -out "$dir/$kind.csr"
        printf 'subjectAltName=DNS:%s,DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=%sAuth\nkeyUsage=critical,digitalSignature\n' \
            "$name" "$kind" > "$dir/ext.cnf"
        openssl x509 -req -in "$dir/$kind.csr" -CA ca/ca.crt -CAkey ca-private/ca.key \
            -CAcreateserial -days 825 -sha256 -extfile "$dir/ext.cnf" -out "$dir/$kind.crt"
        rm -f "$dir/$kind.csr" "$dir/ext.cnf"
    fi
    cp ca/ca.crt "$dir/ca.crt"
    chown -R "$uid" "$dir"
    chmod 600 "$dir/$kind.key"
    chmod 644 "$dir/$kind.crt" "$dir/ca.crt"
}

# uids of the users the images drop to: vault 100, postgres 70, redis 999, nginx 101,
# backend and worker (app) 10001
issue server vault 100 vault
issue server db 70 db
issue server redis 999 redis
issue server backend 10001 backend
issue server minio 0 minio
# Postgres accepts only the names backend and worker (docker/postgres/pg_ident.conf)
issue client nginx 101 nginx
issue client backend 10001 backend
issue client worker 10001 worker
issue client redis 999 redis-healthcheck
issue client vault-init 0 vault-init
mkdir -p minio/CAs
cp minio/server.crt minio/public.crt
cp minio/server.key minio/private.key
cp ca/ca.crt minio/CAs/ca.crt
chmod 600 minio/private.key
echo "internal-tls: ready"
