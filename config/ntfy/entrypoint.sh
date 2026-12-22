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

# Transport check (R40). Compose publishes ntfy on ${NTFY_BIND}:2586 and passes the same variable
# in here, so the container refuses to run on an unsafe address. Allowed: loopback, or the
# laptop's Tailscale address (100.64.0.0/10, encrypted overlay). Any other (Wi-Fi/LAN) address
# serves logins and snapshots as cleartext HTTP: only with NTFY_ALLOW_CLEARTEXT_LAN=true, and
# with a warning at every start. Wildcards (0.0.0.0, ::, empty) are always refused.
ntfy_bind="${NTFY_BIND:-127.0.0.1}"
rest="${ntfy_bind#*.}"
second="${rest%%.*}"   # second octet of an IPv4 address
bind_kind=lan
case "$ntfy_bind" in
    0.0.0.0 | "::" | "[::]")
        echo "ntfy entrypoint: NTFY_BIND must not be a wildcard address" >&2
        exit 1 ;;
    127.* | "::1" | "[::1]")
        bind_kind=loopback ;;
    100.*)
        case "$second" in
            6[4-9] | [7-9][0-9] | 1[01][0-9] | 12[0-7]) bind_kind=tailscale ;;
        esac ;;
esac
if [ "$bind_kind" = lan ]; then
    case "${NTFY_ALLOW_CLEARTEXT_LAN:-}" in
        1 | true | TRUE | True | yes | on)
            echo "WARNING: CLEARTEXT LAN MODE: ntfy is published on ${ntfy_bind}:2586 over plain HTTP." >&2
            echo "WARNING: phone logins, alert text and snapshots cross that network unencrypted." >&2
            echo "WARNING: use the laptop's Tailscale 100.x address instead (docs/demo-push.md)." >&2 ;;
        *)
            echo "ntfy entrypoint: NTFY_BIND is a LAN address (cleartext HTTP on that network)." >&2
            echo "Use the laptop's Tailscale 100.x address, or set NTFY_ALLOW_CLEARTEXT_LAN=true" >&2
            echo "for a plain Wi-Fi demo (docs/demo-push.md)." >&2
            exit 1 ;;
    esac
fi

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
