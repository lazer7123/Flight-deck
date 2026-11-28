#!/bin/bash
# Show the flight deck full-screen on the 3.5" MHS-3.5 SPI screen (ILI9486 + XPT2046 touch).
# Needs these lines in /boot/firmware/config.txt (already added):
#   dtparam=spi=on
#   dtoverlay=fbtft,spi0-0,ili9486,width=320,height=480,regwidth=16,reset_pin=25,dc_pin=24,rotate=90,speed=32000000
#   dtoverlay=ads7846,cs=1,penirq=17,penirq_pull=2,speed=50000,xohms=150,pmax=255
# The Pi 5 desktop (Wayland) can't draw on an SPI framebuffer, so this runs a tiny X server on the
# screen's framebuffer with Chromium in kiosk mode, started at boot by the deck-screen service.
# Undo: sudo systemctl disable --now deck-screen && sudo systemctl set-default graphical.target && sudo reboot
set -euo pipefail

USER_NAME="${SUDO_USER:-$(id -un)}"
[ "$USER_NAME" != root ] || { echo "Run this as your normal user (not root): bash pi/setup-screen.sh"; exit 1; }
USER_HOME="$(getent passwd "$USER_NAME" | cut -d: -f6)"

FB=""
for f in /sys/class/graphics/fb*; do
  grep -qi ili9486 "$f/name" 2>/dev/null && FB="/dev/${f##*/}"
done
[ -n "$FB" ] || { echo "The 3.5in screen's framebuffer isn't there: the driver isn't loaded. Check config.txt and reboot."; exit 1; }
echo "== Screen found at $FB"

echo "== Installing X server pieces (a few minutes)"
sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  xserver-xorg-core xserver-xorg-legacy xserver-xorg-video-fbdev xserver-xorg-input-libinput \
  xinit x11-xserver-utils >/dev/null

BROWSER="$(command -v chromium || command -v chromium-browser || true)"
[ -n "$BROWSER" ] || { echo "Chromium not found. Install it with: sudo apt-get install -y chromium"; exit 1; }

echo "== Pointing X at the screen and the touch panel"
sudo mkdir -p /etc/X11/xorg.conf.d
sudo tee /etc/X11/xorg.conf.d/99-spi-lcd.conf >/dev/null <<CONF
Section "ServerFlags"
    Option "AutoAddGPU" "false"
EndSection

Section "Device"
    Identifier "SPI LCD"
    Driver "fbdev"
    Option "fbdev" "$FB"
EndSection

Section "Screen"
    Identifier "SPI Screen"
    Device "SPI LCD"
    DefaultDepth 16
EndSection
CONF

# Touch uses libinput (the default X input driver). The matrix swaps the axes for the 90-degree
# rotation. If taps land mirrored, edit it: sudo nano /etc/X11/xorg.conf.d/99-spi-touch.conf
sudo tee /etc/X11/xorg.conf.d/99-spi-touch.conf >/dev/null <<'CONF'
Section "InputClass"
    Identifier "ADS7846 touch"
    MatchProduct "ADS7846 Touchscreen"
    Driver "libinput"
    Option "CalibrationMatrix" "0 -1 1 1 0 0 0 0 1"
EndSection
CONF
printf 'allowed_users=anybody\nneeds_root_rights=yes\n' | sudo tee /etc/X11/Xwrapper.config >/dev/null

echo "== Creating the deck-screen service"
sudo tee /usr/local/bin/deck-screen >/dev/null <<WRAP
#!/bin/sh
xset s off; xset s noblank; xset -dpms
# wait (up to a minute) for the flight deck server to answer
i=0
until python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8765/', timeout=2)" 2>/dev/null || [ \$i -ge 60 ]; do
  i=\$((i+1)); sleep 1
done
exec "$BROWSER" --kiosk --ozone-platform=x11 --disable-gpu --disable-gpu-compositing \\
  --noerrdialogs --no-first-run --hide-crash-restore-bubble --password-store=basic \\
  --disable-features=Translate --check-for-update-interval=31536000 \\
  --window-size=480,320 --window-position=0,0 --user-data-dir=$USER_HOME/.config/deck-screen \\
  http://localhost:8765/
WRAP
sudo chmod 755 /usr/local/bin/deck-screen

sudo tee /etc/systemd/system/deck-screen.service >/dev/null <<UNIT
[Unit]
Description=Flight deck on the 3.5in SPI screen
After=flight-deck.service systemd-user-sessions.service
Wants=flight-deck.service

[Service]
User=$USER_NAME
Environment=HOME=$USER_HOME
ExecStart=/usr/bin/xinit /usr/local/bin/deck-screen -- :0 vt7 -nocursor -nolisten tcp
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

echo "== Booting to console (no HDMI desktop) and starting the screen"
sudo systemctl set-default multi-user.target
sudo systemctl daemon-reload
sudo systemctl enable deck-screen >/dev/null
sudo systemctl isolate multi-user.target || echo "!! Could not stop the desktop; reboot if the screen stays black."
sudo systemctl restart deck-screen
sleep 15
if pgrep -u "$USER_NAME" -f -- "--user-data-dir=$USER_HOME/.config/deck-screen" >/dev/null; then
  echo "== Done: the flight deck should be on the screen now."
else
  echo "== The screen service didn't start properly. Last log lines:"
  journalctl -u deck-screen -n 30 --no-pager
fi
