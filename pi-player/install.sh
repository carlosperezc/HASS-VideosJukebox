#!/bin/sh
# Installs the MV Jukebox Pi player on Raspberry Pi OS Lite (Bookworm or later).
#   sudo sh install.sh            (from this folder, copied to the Pi)
# Then edit /etc/mvpi/config.yaml, put HA_TOKEN=... and MA_TOKEN=... in /etc/mvpi/mvpi.env, and
#   sudo systemctl restart mvpi mvdeck
set -e
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }
USER_NAME="${SUDO_USER:-pi}"
# BLANK_CONSOLE=1 (default): the screen stays black, without text, whenever mpv is not drawing
# (at boot, and for the second mpv takes to restart): no login prompt, no boot messages on it.
# The console moves to tty3 (Ctrl+Alt+F3 with a keyboard); SSH is not affected. BLANK_CONSOLE=0 to keep it.
BLANK_CONSOLE="${BLANK_CONSOLE:-1}"
HERE="$(cd "$(dirname "$0")" && pwd)"

apt-get update
apt-get install -y --no-install-recommends mpv python3-aiohttp python3-pil python3-yaml python3-paho-mqtt \
    fonts-dejavu-core fonts-roboto-unhinted squeezelite libhidapi-libusb0 python3-pip
# Stream Deck library: Debian's package (0.9.1) predates the Stream Deck + dials and touch strip
pip3 install --break-system-packages --no-deps 'streamdeck>=0.9.5'

mkdir -p /opt/mvpi /etc/mvpi
rm -rf /opt/mvpi/mvpi /opt/mvpi/mvdeck
cp -r "$HERE/mvpi" "$HERE/mvdeck" /opt/mvpi/
[ -f /etc/mvpi/config.yaml ] || cp "$HERE/config.example.yaml" /etc/mvpi/config.yaml
if [ ! -f /etc/mvpi/mvpi.env ]; then
    printf 'HA_TOKEN=\nMA_TOKEN=\n' > /etc/mvpi/mvpi.env
fi
grep -q '^MA_TOKEN=' /etc/mvpi/mvpi.env || printf 'MA_TOKEN=\n' >> /etc/mvpi/mvpi.env
grep -q '^MQTT_USER=' /etc/mvpi/mvpi.env || printf 'MQTT_USER=\nMQTT_PASS=\n' >> /etc/mvpi/mvpi.env
chown root:"$USER_NAME" /etc/mvpi/mvpi.env
chmod 640 /etc/mvpi/mvpi.env

sed "s/@USER@/$USER_NAME/" "$HERE/mvpi.service" > /etc/systemd/system/mvpi.service
sed "s/@USER@/$USER_NAME/" "$HERE/mvdeck.service" > /etc/systemd/system/mvdeck.service
cp "$HERE/50-streamdeck.rules" /etc/udev/rules.d/
udevadm control --reload-rules && udevadm trigger --subsystem-match=usb --subsystem-match=hidraw || true
usermod -aG video,render,audio,input,plugdev "$USER_NAME"

# squeezelite: Music Assistant player on the default sound card (HDMI here). -C 1 closes the sound device
# 1 s after the music stops, so mpv can use it for videos.
if [ -f /etc/default/squeezelite ] && ! grep -q '^SB_EXTRA_ARGS=.*-C' /etc/default/squeezelite; then
    NAME="$(sed -n 's/^name: *//p' /etc/mvpi/config.yaml | head -1)"
    {
        echo "SL_NAME=\"${NAME:-Bar screen}\""
        echo 'SL_SOUNDCARD="default"'
        echo 'SB_EXTRA_ARGS="-C 1"'
    } >> /etc/default/squeezelite
fi

cp "$HERE/squeezelite.service" /etc/systemd/system/   # replaces the init script (name with a space)
# Barlow, the LCD screens' font (SIL OFL, see fonts/OFL-Barlow.txt)
install -D -m 644 -t /usr/local/share/fonts/barlow "$HERE"/fonts/Barlow-*.ttf "$HERE/fonts/OFL-Barlow.txt"
# The bar screen's own EDID (480x1920), pinned: an HDMI audio extractor in between can otherwise
# hand the Pi its own TV modes, and the screen shows nothing or a tiled picture.
install -D -m 644 "$HERE/edid/barscreen.bin" /usr/lib/firmware/edid/barscreen.bin
install -m 755 "$HERE/edid/initramfs-hook" /etc/initramfs-tools/hooks/barscreen-edid
update-initramfs -u -k all
grep -q edid_firmware /boot/firmware/cmdline.txt || \
    sed -i '1s|$| drm.edid_firmware=HDMI-A-1:edid/barscreen.bin|' /boot/firmware/cmdline.txt
if [ "$BLANK_CONSOLE" = 1 ]; then
    systemctl mask getty@tty1.service
    sed -i '1s/\bconsole=tty1\b/console=tty3/' /boot/firmware/cmdline.txt
    grep -q 'loglevel=' /boot/firmware/cmdline.txt || sed -i '1s|$| quiet loglevel=3|' /boot/firmware/cmdline.txt
fi
mkdir -p /etc/systemd/journald.conf.d     # keep logs across reboots (Raspberry Pi OS keeps them in RAM)
printf '[Journal]\nStorage=persistent\n' > /etc/systemd/journald.conf.d/90-persistent.conf

# mpv's memory, logged every minute (tools/mpvmem.py report to read it)
install -D -m 755 "$HERE/tools/mpvmem.py" /opt/mvpi/tools/mpvmem.py
cp "$HERE/tools/mpvmem.service" "$HERE/tools/mpvmem.timer" /etc/systemd/system/

systemctl daemon-reload
systemctl enable mvpi mvdeck squeezelite mpvmem.timer
systemctl restart squeezelite mvpi mvdeck
echo "Installed. Logs: journalctl -u mvpi -u mvdeck -f"
