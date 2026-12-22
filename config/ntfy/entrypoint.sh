#!/bin/sh
# Provision the two ntfy accounts from the environment, then run the server.
#
# The users are declared through ntfy's provisioned-users settings (NTFY_AUTH_USERS /
# NTFY_AUTH_ACCESS / NTFY_AUTH_TOKENS, https://docs.ntfy.sh/config/), which take bcrypt
# hashes. The passwords arrive as environment variables and reach `ntfy user hash` on stdin
# (printf is a shell builtin), so they never appear in any process's argv. ntfy re-applies the
# provisioned users on every start: changing a password or the topic in .env and restarting the
# service is enough, and users removed here are deleted from the auth DB.
set -eu

: "${NTFY_TOPIC:?NTFY_TOPIC must be set}"
: "${NTFY_PUBLISHER_USER:?NTFY_PUBLISHER_USER must be set}"
: "${NTFY_PUBLISHER_PASSWORD:?NTFY_PUBLISHER_PASSWORD must be set}"
: "${NTFY_PHONE_USER:?NTFY_PHONE_USER must be set}"
: "${NTFY_PHONE_PASSWORD:?NTFY_PHONE_PASSWORD must be set}"

hash_password() {
    # ntfy asks for the password twice; the hash is the only "$2..." token in its output.
    printf '%s\n%s\n' "$1" "$1" | ntfy user hash 2>&1 | grep -o '\$2[aby]\$[^[:space:]]*' | tail -n 1
}

umask 077
mkdir -p /var/lib/ntfy/attachments

pub_hash=$(hash_password "$NTFY_PUBLISHER_PASSWORD")
phone_hash=$(hash_password "$NTFY_PHONE_PASSWORD")
if [ -z "$pub_hash" ] || [ -z "$phone_hash" ]; then
    echo "ntfy entrypoint: could not hash the passwords" >&2
    exit 1
fi

NTFY_AUTH_USERS="${NTFY_PUBLISHER_USER}:${pub_hash}:user,${NTFY_PHONE_USER}:${phone_hash}:user"
NTFY_AUTH_ACCESS="${NTFY_PUBLISHER_USER}:${NTFY_TOPIC}:wo,${NTFY_PHONE_USER}:${NTFY_TOPIC}:ro"
export NTFY_AUTH_USERS NTFY_AUTH_ACCESS
if [ -n "${NTFY_PUBLISHER_TOKEN:-}" ]; then
    export NTFY_AUTH_TOKENS="${NTFY_PUBLISHER_USER}:${NTFY_PUBLISHER_TOKEN}:sitewatch-console"
fi
# The secrets are no longer needed by anything the server could expose.
unset NTFY_PUBLISHER_PASSWORD NTFY_PHONE_PASSWORD NTFY_PUBLISHER_TOKEN

exec ntfy serve --config /etc/ntfy/server.yml
