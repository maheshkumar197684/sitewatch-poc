#!/bin/sh
# Generate the Mosquitto password file from MQTT_USER / MQTT_PASSWORD, then run the broker.
#
# The password never appears on a command line (`ps`): the plaintext "user:password" line is
# written to a 0600 file in a 0700 directory and hashed in place with `mosquitto_passwd -U`.
# The same directory holds 0600 option files for the in-container clients (healthcheck,
# test injection): XDG_CONFIG_HOME=/mosquitto/run/client mosquitto_sub|mosquitto_pub ...
set -eu

: "${MQTT_USER:?MQTT_USER must be set}"
: "${MQTT_PASSWORD:?MQTT_PASSWORD must be set}"

case "$MQTT_USER" in
  *:* | *[[:space:]]*)
    echo "MQTT_USER must not contain ':' or whitespace" >&2
    exit 1
    ;;
esac
case "$MQTT_PASSWORD" in
  *[[:space:]]*)
    echo "MQTT_PASSWORD must not contain whitespace (generate it with secrets.token_urlsafe)" >&2
    exit 1
    ;;
esac

umask 077
rm -rf /mosquitto/run
mkdir -p /mosquitto/run/client
# printf is a shell builtin: its arguments are not visible to other processes.
printf '%s:%s\n' "$MQTT_USER" "$MQTT_PASSWORD" > /mosquitto/run/passwd
mosquitto_passwd -U /mosquitto/run/passwd
for tool in mosquitto_sub mosquitto_pub; do
  printf '%s\n' "-u $MQTT_USER" "-P $MQTT_PASSWORD" > "/mosquitto/run/client/$tool"
done
chown -R mosquitto:mosquitto /mosquitto/run
chmod 0700 /mosquitto/run /mosquitto/run/client
chmod 0600 /mosquitto/run/passwd /mosquitto/run/client/mosquitto_sub /mosquitto/run/client/mosquitto_pub

exec mosquitto -c /mosquitto/config/mosquitto.conf
