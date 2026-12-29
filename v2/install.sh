#!/usr/bin/env bash
# Install/update the Pi 3/4 development build. No curl-to-shell required.
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo 'Run sudo bash install.sh from the METARMap/v2 directory.' >&2; exit 1
fi
if [[ $# -ne 0 ]]; then
  echo 'Usage: sudo bash install.sh' >&2; exit 1
fi
model=$(tr -d '\000' </proc/device-tree/model 2>/dev/null || true)
case "$model" in
  *"Raspberry Pi 3"*|*"Raspberry Pi 4"*) ;;
  *) echo "This installer targets Raspberry Pi 3/4 with Raspberry Pi OS; detected: ${model:-unknown}." >&2; exit 1;;
esac
command -v raspi-config >/dev/null || { echo 'Raspberry Pi OS with raspi-config is required.' >&2; exit 1; }
command -v systemctl >/dev/null || { echo 'systemd is required.' >&2; exit 1; }
source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
root=/opt/metarmap
state=/var/lib/metarmap
echo "Installing METARMap on $model"
echo 'Stop any independently running LED/TFT scripts and disable legacy map cron jobs before applying hardware settings.'
echo 'The installer enables SPI/I2C and disables onboard PWM audio (needed for the LED driver).'
echo 'Existing installed settings are kept; an old checkout config is only a setup prefill.'
if [[ -t 0 ]]; then
  read -r -p 'Continue? [y/N] ' answer
  [[ "$answer" =~ ^[Yy]$ ]] || { echo 'Installation cancelled.'; exit 0; }
else
  echo 'Run this installer interactively to confirm hardware interface changes.' >&2; exit 1
fi

apt-get update
apt-get install -y python3-venv python3-dev build-essential fonts-dejavu-core libjpeg-dev zlib1g-dev libfreetype6-dev
python3 -I -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11 or newer required"'

# The web service cannot change root-owned application files or installed units.
if ! getent group metarmap >/dev/null; then groupadd --system metarmap; fi
if ! id metarmap >/dev/null 2>&1; then
  useradd --system --gid metarmap --home-dir "$state" --shell /usr/sbin/nologin metarmap
fi
# Do not silently reuse an existing human account.
[[ $(id -gn metarmap) == metarmap && $(getent passwd metarmap | cut -d: -f7) == /usr/sbin/nologin ]] ||
  { echo 'Existing metarmap user is not the expected restricted service account.' >&2; exit 1; }
install -d -m 0755 -o root -g root "$root" "$root/releases"
install -d -m 0750 -o metarmap -g metarmap "$state"
release=$(mktemp -d "$root/releases/release-XXXXXXXX")
chmod 0755 "$release"
activated=0
trap 'if [[ $activated == 0 ]]; then rm -rf -- "$release"; fi' EXIT
install -d -m 0755 "$release/v2" "$release/v2/examples"
# Copy only application assets, never a checkout venv, configuration or tests.
for name in aircraft.py aircraft_overlay.js config.py display.py display_power.py display_preview.py guest.py led.py managed.py metarmap.py portal.py preflight.py radar.py radar_service.py runtime_control.py tft.py tft_pages.py virtual_board.py weather.py setup.html board.html guest.html guest.css guest.js portal_session.js radar_overlay.js map_layers.js basemap.json requirements-pi.txt requirements-display.txt requirements-desktop.txt; do
  install -m 0644 "$source_dir/$name" "$release/v2/"
done
install -m 0644 "$source_dir/examples/great-lakes-airports.txt" "$release/v2/examples/"
python3 -m venv "$release/.venv"
"$release/.venv/bin/python" -m pip install -r "$release/v2/requirements-pi.txt" -r "$release/v2/requirements-display.txt" -r "$release/v2/requirements-desktop.txt"
"$release/.venv/bin/python" -c 'import rpi_ws281x, RPi.GPIO, spidev, PIL'
"$release/.venv/bin/python" -m compileall -q "$release/v2"
# Validate the old configuration as a prefill only; never start LEDs with it.
if [[ ! -e "$state/config.json" && ! -e "$state/seed.json" && -f "$source_dir/config.json" ]]; then
  if (cd "$release/v2" && "$release/.venv/bin/python" -c 'import sys; from config import load; load(sys.argv[1])' "$source_dir/config.json"); then
    install -m 0640 -o metarmap -g metarmap "$source_dir/config.json" "$state/seed.json"
    echo 'Old configuration copied as a setup prefill; it will not activate hardware.'
  else
    echo 'Old checkout config is not valid for this version; left untouched.'
  fi
fi

boot=/boot/firmware/config.txt
[[ -f "$boot" ]] || boot=/boot/config.txt
[[ -f "$boot" ]] || { echo 'Cannot find Raspberry Pi boot config.' >&2; exit 1; }
backup="$boot.metarmap-backup"
if [[ ! -e "$backup" ]]; then cp -p -- "$boot" "$backup"; fi
before=$(sha256sum "$boot" | cut -d' ' -f1)
raspi-config nonint do_spi 0
raspi-config nonint do_i2c 0
if ! grep -qx '# METARMap PWM audio setting' "$boot"; then
  printf '\n[all]\n# METARMap PWM audio setting\ndtparam=audio=off\n' >>"$boot"
fi
after=$(sha256sum "$boot" | cut -d' ' -f1)
# Remember a required-but-deferred reboot across repeated installer runs.
boot_id=$(cat /proc/sys/kernel/random/boot_id)
reboot_marker="$root/reboot-required"
if [[ "$before" != "$after" ]]; then
  printf '%s\n' "$boot_id" >"$reboot_marker"
fi

# Activate a fully installed new release. Previous releases remain available.
# Stop only our own units; do not kill arbitrary processes.
for unit in metarmap-portal.service metarmap.service; do
  if systemctl cat "$unit" >/dev/null 2>&1; then systemctl stop "$unit"; fi
done
ln -s "$release" "$root/current.$(basename "$release")"
mv -Tf "$root/current.$(basename "$release")" "$root/current"
activated=1
install -m 0644 "$source_dir/systemd/metarmap.service" /etc/systemd/system/metarmap.service
install -m 0644 "$source_dir/systemd/metarmap-portal.service" /etc/systemd/system/metarmap-portal.service
systemctl daemon-reload
systemctl enable metarmap.service metarmap-portal.service
# Finish startup or explicitly offer the required reboot.
reboot_required=0
if [[ "$before" != "$after" ]]; then
  echo 'Boot configuration changed; a reboot is required before starting the map.'
  reboot_required=1
fi
if [[ ! -e /dev/spidev0.0 || ! -e /dev/i2c-1 ]]; then
  echo 'The SPI/I2C device nodes are not both present; a reboot is required.'
  printf '%s\n' "$boot_id" >"$reboot_marker"
  reboot_required=1
fi
if [[ -f "$reboot_marker" ]]; then
  if [[ "$(cat "$reboot_marker")" == "$boot_id" ]]; then
    if [[ "$reboot_required" == 0 ]]; then
      echo 'A previous installation still requires a reboot.'
      reboot_required=1
    fi
  else
    rm -f -- "$reboot_marker"
  fi
fi
if [[ "$reboot_required" == 0 ]]; then
  if ! systemctl start metarmap.service metarmap-portal.service; then
    echo 'Installation finished, but service startup failed. See the logs below.' >&2
    echo 'sudo journalctl -u metarmap -u metarmap-portal -n 80 --no-pager' >&2
    exit 1
  fi
  for unit in metarmap.service metarmap-portal.service; do
    if ! systemctl is-active --quiet "$unit"; then
      echo "$unit did not remain active. Check: sudo journalctl -u $unit -n 80 --no-pager" >&2
      exit 1
    fi
  done
  echo 'Both METARMap services are active and enabled for automatic startup.'
else
  echo 'Both services are enabled but intentionally not started until after reboot.'
fi

host=$(hostname)
login=${SUDO_USER:-pi}
echo
echo 'Installation complete. Map and administration will start automatically at boot.'
echo 'For first-run or remote administration, use an SSH tunnel from your computer:'
echo "  ssh -L 8080:127.0.0.1:8080 -L 8081:127.0.0.1:8081 $login@$host.local"
echo '  Setup: http://127.0.0.1:8080/'
echo '  Live dashboard: http://127.0.0.1:8080/board'
echo '  Guest map (if enabled): http://127.0.0.1:8081/'
echo 'Never expose setup port 8080 to the Internet.'
echo 'System logs: sudo journalctl -u metarmap -u metarmap-portal -n 80 --no-pager'
echo 'Verify startup: sudo systemctl status metarmap metarmap-portal --no-pager'

if [[ "$reboot_required" == 1 ]]; then
  echo
  echo 'REBOOT REQUIRED: The web setup portal will not be available until you reboot.'
  if read -r -p 'Reboot the Raspberry Pi now? [y/N] ' reboot_answer && [[ "$reboot_answer" =~ ^[Yy]$ ]]; then
    echo 'Rebooting now. Reconnect SSH after the Pi comes back online.'
    systemctl reboot
  else
    echo 'Reboot deferred. Run sudo reboot when ready; both services will start at boot.'
  fi
fi
