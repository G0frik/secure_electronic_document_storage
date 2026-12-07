#!/bin/sh
# `make env`: creates .env and .env.init from the examples if they are missing, and replaces every
# secret that still has its public example value with a random one. Own values are kept.
set -eu
umask 077
cd "$(dirname "$0")/.."

random() { head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n'; }
value() { sed -n "s/^$2=//p" "$1" | tr -d '\r'; }
# set_value <file> <name> <value>
set_value() {
    { grep -v "^$2=" "$1" || true; echo "$2=$3"; } > "$1.new"
    mv "$1.new" "$1"
    echo "$1: new random $2"
}
# renew <file> <name>...: only if missing or equal to the example
renew() {
    file=$1
    shift
    for name in "$@"; do
        current=$(value "$file" "$name")
        if [ -z "$current" ] || [ "$current" = "$(value "$file.example" "$name")" ]; then
            set_value "$file" "$name" "$(random)"
        fi
    done
}

[ -f .env ] || cp .env.example .env
if [ ! -f .env.init ]; then
    cp .env.init.example .env.init
    set_value .env.init KEK "$(head -c 32 /dev/urandom | base64 | tr -d '\n')"
fi
renew .env VAULT_DEV_ROOT_TOKEN_ID VAULT_TOKEN HOST_MODELS_VAULT_TOKEN
renew .env.init POSTGRES_PASSWORD MINIO_ROOT_PASSWORD REDIS_PASSWORD
if [ -n "$(value .env.init KEK)" ]; then
    renew .env.init SECRET_KEY
else
    # without a KEK the files are encrypted with a key derived from SECRET_KEY
    echo ".env.init: KEK is empty, so SECRET_KEY stays: changing it would make stored files unreadable"
fi
