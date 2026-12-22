#!/bin/sh
# Generate the Mosquitto password file from MQTT_USER / MQTT_PASSWORD, then run the broker.
set -eu

: "${MQTT_USER:?MQTT_USER must be set}"
: "${MQTT_PASSWORD:?MQTT_PASSWORD must be set}"

umask 077
mkdir -p /mosquitto/run
rm -f /mosquitto/run/passwd
mosquitto_passwd -b -c /mosquitto/run/passwd "$MQTT_USER" "$MQTT_PASSWORD"
chown -R mosquitto:mosquitto /mosquitto/run
chmod 0700 /mosquitto/run
chmod 0600 /mosquitto/run/passwd

exec mosquitto -c /mosquitto/config/mosquitto.conf
