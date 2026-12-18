#!/bin/sh
# Asks for the bar screen's MQTT login (lcd_notifier alerts, mvpi/lcdbus.py) and stores it in
# /etc/mvpi/mvpi.env as MQTT_USER / MQTT_PASS. The password is typed hidden and never shown.
#   sudo mvpi-mqtt-login        (installed as /usr/local/sbin/mvpi-mqtt-login)
set -e
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }
f=/etc/mvpi/mvpi.env
printf 'MQTT user [bar]: '
read -r u
u=${u:-bar}
stty -echo
printf 'MQTT password: '
read -r p
stty echo
echo
[ -n "$p" ] || { echo "No password typed: nothing changed"; exit 1; }
# systemd EnvironmentFile: a double-quoted value, with \ and " escaped
U="$u" P="$p" python3 - "$f" <<'EOF'
import os, sys
path = sys.argv[1]
q = lambda v: '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
lines = [l for l in open(path).read().splitlines() if not l.startswith(("MQTT_USER=", "MQTT_PASS="))]
lines += ["MQTT_USER=" + q(os.environ["U"]), "MQTT_PASS=" + q(os.environ["P"])]
open(path, "w").write("\n".join(lines) + "\n")
EOF
echo "Saved in $f. Restart the agent to use it: sudo systemctl restart mvpi"
