#!/bin/sh
# Installs the MV Jukebox Pi player on Raspberry Pi OS Lite (Bookworm or later).
#   sudo sh install.sh            (from this folder, copied to the Pi)
# Then edit /etc/mvpi/config.yaml, put HA_TOKEN=... in /etc/mvpi/mvpi.env, and
#   sudo systemctl restart mvpi
set -e
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }
USER_NAME="${SUDO_USER:-pi}"
HERE="$(cd "$(dirname "$0")" && pwd)"

apt-get update
apt-get install -y --no-install-recommends mpv python3-aiohttp python3-pil python3-yaml \
    fonts-dejavu-core squeezelite

mkdir -p /opt/mvpi /etc/mvpi
rm -rf /opt/mvpi/mvpi
cp -r "$HERE/mvpi" /opt/mvpi/
[ -f /etc/mvpi/config.yaml ] || cp "$HERE/config.example.yaml" /etc/mvpi/config.yaml
if [ ! -f /etc/mvpi/mvpi.env ]; then
    printf 'HA_TOKEN=\n' > /etc/mvpi/mvpi.env
fi
chown root:"$USER_NAME" /etc/mvpi/mvpi.env
chmod 640 /etc/mvpi/mvpi.env

sed "s/@USER@/$USER_NAME/" "$HERE/mvpi.service" > /etc/systemd/system/mvpi.service
usermod -aG video,render,audio,input "$USER_NAME"

# squeezelite: Music Assistant player on the USB audio adapter. -C 1 closes the sound device
# 1 s after the music stops, so mpv can use it for videos.
if [ -f /etc/default/squeezelite ] && ! grep -q '^SB_EXTRA_ARGS=.*-C' /etc/default/squeezelite; then
    NAME="$(sed -n 's/^name: *//p' /etc/mvpi/config.yaml | head -1)"
    {
        echo "SL_NAME=\"${NAME:-Bar screen}\""
        echo 'SL_SOUNDCARD="default"'
        echo 'SB_EXTRA_ARGS="-C 1"'
    } >> /etc/default/squeezelite
fi

systemctl daemon-reload
systemctl enable mvpi squeezelite
systemctl restart squeezelite mvpi
echo "Installed. Logs: journalctl -u mvpi -f"
