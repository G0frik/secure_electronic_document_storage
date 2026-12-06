#!/bin/sh
# Private CA for TLS between the containers. Runs once per `docker compose up`, idempotent:
# the CA and existing certificates are kept; a missing service certificate is issued.
#
# Volume layout (each service mounts only its own directory via compose `subpath`):
#   ca-private/ca.key   CA key, mounted by no service
#   ca/ca.crt           CA certificate, for clients that only verify (worker, nginx, init jobs)
#   <service>/          server.crt, server.key (owned by the service's uid, mode 600), ca.crt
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

# issue <dir> <uid> <dns name>: server certificate for one service
issue() {
    dir=$1 uid=$2 name=$3
    mkdir -p "$dir"
    if [ ! -f "$dir/server.crt" ]; then
        echo "internal-tls: issuing certificate for $name"
        openssl ecparam -name prime256v1 -genkey -noout -out "$dir/server.key"
        openssl req -new -key "$dir/server.key" -subj "/CN=$name" -out "$dir/server.csr"
        printf 'subjectAltName=DNS:%s,DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=serverAuth\nkeyUsage=critical,digitalSignature\n' \
            "$name" > "$dir/ext.cnf"
        openssl x509 -req -in "$dir/server.csr" -CA ca/ca.crt -CAkey ca-private/ca.key \
            -CAcreateserial -days 825 -sha256 -extfile "$dir/ext.cnf" -out "$dir/server.crt"
        rm -f "$dir/server.csr" "$dir/ext.cnf"
    fi
    cp ca/ca.crt "$dir/ca.crt"
    chown -R "$uid" "$dir"
    chmod 600 "$dir/server.key"
    chmod 644 "$dir/server.crt" "$dir/ca.crt"
}

# uids of the users the images drop to: vault 100, postgres 70, redis 999, backend (app) 10001
issue vault 100 vault
issue db 70 db
issue redis 999 redis
issue backend 10001 backend
issue minio 0 minio
mkdir -p minio/CAs
cp minio/server.crt minio/public.crt
cp minio/server.key minio/private.key
cp ca/ca.crt minio/CAs/ca.crt
chmod 600 minio/private.key
echo "internal-tls: ready"
