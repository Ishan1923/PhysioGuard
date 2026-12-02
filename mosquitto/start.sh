#!/bin/sh
set -eu
mosquitto_passwd -b -c /tmp/physio-passwd admin "$ADMIN_PASSWORD"
mosquitto_passwd -b /tmp/physio-passwd worker-01 "$WORKER1_PASSWORD"
mosquitto_passwd -b /tmp/physio-passwd worker-02 "$WORKER2_PASSWORD"
mosquitto_passwd -b /tmp/physio-passwd watch-01 "$WATCH_PASSWORD"
mosquitto_passwd -b /tmp/physio-passwd servo-01 "$SERVO_PASSWORD"
if [ "${ENABLE_SYNTHETIC_REPLAY:-0}" = 1 ]; then
    mosquitto_passwd -b /tmp/physio-passwd replay "$REPLAY_PASSWORD"
fi
chown mosquitto:mosquitto /tmp/physio-passwd
chmod 600 /tmp/physio-passwd
exec mosquitto -c /etc/physio/mosquitto.conf
