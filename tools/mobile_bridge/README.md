# Mobile App Bridge (plugin `mobile_bridge`)

Lets the SIP mobile app control this controller **without internet**, over the Pi's own Wi-Fi
hotspot or over **Bluetooth Low Energy**.

What it adds:

| | |
|---|---|
| `GET /api/v1/info` | Identity and capabilities (no login) |
| `GET /api/v1/config` | Full configuration export (options, stations, programs) |
| `POST /api/v1/config` | Validated, partial or full import (`?dry_run=1` to only validate) |
| BLE GATT service | Tunnels the app's HTTP requests to SIP, protected by a 6-digit pairing PIN |
| *Plugins › Mobile App Bridge* | Printable QR label (name, Bluetooth id, PIN, hotspot credentials) |

## Install (Raspberry Pi OS Bookworm or newer, Pi 3/4/5/Zero 2 W)

```bash
sudo tools/mobile_bridge/setup.sh ble       # installs bless + segno, enables the plugin
sudo tools/mobile_bridge/setup.sh hotspot   # optional: wlan0 becomes Wi-Fi hotspot 10.42.0.1
sudo systemctl restart sip3.service          # or sip.service
```

Open *Plugins › Mobile App Bridge*, check that Bluetooth shows **advertising**, print the label and
stick it inside the controller box. *New PIN* invalidates old labels.

Notes:

* Hotspot mode turns `wlan0` into an access point; use Ethernet for maintenance with internet.
* SIP's bundled web.py needs the `cgi` module, removed in Python 3.13 (Raspberry Pi OS Trixie).
  There, install it with `sudo pip3 install --break-system-packages legacy-cgi`.
* Protocol and configuration format: see the mobile app repository, `docs/`.

## Tests

```bash
python3 -m unittest discover -s tests          # protocol + import validation
python3 tests/ble_socket_sim.py --sip-port 80  # BLE protocol over TCP, for app live tests
```
