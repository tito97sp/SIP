#!/bin/bash
# Setup helper for the SIP mobile app bridge (Raspberry Pi OS Bookworm or newer).
#
#   sudo tools/mobile_bridge/setup.sh ble        # install BLE + QR libraries, enable plugin
#   sudo tools/mobile_bridge/setup.sh hotspot [SSID] [PASSWORD]
#                                                # turn wlan0 into a Wi-Fi hotspot (10.42.0.1)
#   sudo tools/mobile_bridge/setup.sh all        # both of the above
#
# After running it, restart SIP:  sudo systemctl restart sip.service (or sip3.service)
set -euo pipefail

SIP_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
SETTINGS="$SIP_DIR/data/mobile_bridge.json"

need_root() { [ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }; }

setting() { # setting KEY -> prints value from mobile_bridge.json (or empty)
  python3 -c "import json,sys
try: print(json.load(open('$SETTINGS')).get('$1',''))
except Exception: print('')"
}

save_setting() { # save_setting KEY VALUE
  python3 - "$SETTINGS" "$1" "$2" <<'PY'
import json, sys
path, key, value = sys.argv[1:]
try:
    s = json.load(open(path))
except Exception:
    s = {}
s[key] = value
json.dump(s, open(path, "w"), indent=4, sort_keys=True)
PY
}

setup_ble() {
  echo "== Installing Bluetooth and QR libraries =="
  apt-get update
  apt-get install -y bluetooth bluez python3-pip python3-dbus
  pip3 install --break-system-packages bless segno 2>/dev/null || pip3 install bless segno
  systemctl enable --now bluetooth
  rfkill unblock bluetooth || true
  chmod g+x "$SIP_DIR/plugins/mobile_bridge.py"
  echo "Plugin enabled. Restart SIP to start Bluetooth advertising."
}

setup_hotspot() {
  command -v nmcli >/dev/null || { echo "NetworkManager (nmcli) is required." >&2; exit 1; }
  local id ssid psk
  id="$(setting device_id)"
  ssid="${1:-$(setting hotspot_ssid)}"
  [ -n "$ssid" ] || ssid="SIP-${id:-$(hostname)}"
  psk="${2:-$(setting hotspot_psk)}"
  [ -n "$psk" ] || psk="$(tr -dc 'a-km-zA-HJ-NP-Z2-9' </dev/urandom | head -c 12)"
  if [ "${#psk}" -lt 8 ]; then echo "Password must have at least 8 characters." >&2; exit 1; fi

  echo "== Creating Wi-Fi hotspot '$ssid' on wlan0 =="
  echo "WARNING: wlan0 will stop being a client of any other Wi-Fi network."
  nmcli connection delete SIP-Hotspot >/dev/null 2>&1 || true
  nmcli connection add type wifi ifname wlan0 con-name SIP-Hotspot autoconnect yes \
        ssid "$ssid" 802-11-wireless.mode ap 802-11-wireless.band bg \
        ipv4.method shared ipv4.addresses 10.42.0.1/24 \
        wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$psk"
  nmcli connection modify SIP-Hotspot connection.autoconnect-priority 100
  nmcli connection up SIP-Hotspot

  save_setting hotspot_ssid "$ssid"
  save_setting hotspot_psk "$psk"
  save_setting hotspot_ip "10.42.0.1"
  echo "Hotspot ready: SSID=$ssid  PASSWORD=$psk  IP=10.42.0.1"
  echo "Open SIP > Plugins > Mobile App Bridge to print the QR label."
}

need_root
case "${1:-}" in
  ble) setup_ble ;;
  hotspot) shift; setup_hotspot "$@" ;;
  all) setup_ble; setup_hotspot ;;
  *) sed -n '2,10p' "$0"; exit 1 ;;
esac
