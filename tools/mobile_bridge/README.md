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
* Python: SIP runs on Python 3.11 to 3.14 (Raspberry Pi OS Bookworm and Trixie) with no extra
  packages; the bundled web.py carries its own copy of the `cgi` module removed in Python 3.13.
* Protocol and configuration format: see the mobile app repository, `docs/`.

## Supported boards

| Board | SIP + app bridge | Notes |
|-------|------------------|-------|
| Pi 3 / 4 / 5 | Yes | Reference hardware. |
| Pi Zero 2 W | Yes | Recommended low-cost option: 4 cores, 512 MB, Wi-Fi + Bluetooth on board. |
| Pi Zero W / WH | Yes, slower | Single ARMv6 core: SIP takes ~30 s to start and pages load in 1-2 s. Use Raspberry Pi OS Lite (32-bit). |
| Pi Zero (no W) | Not useful | No Wi-Fi or Bluetooth: the app cannot reach it without a USB dongle. |
| Pico / Pico W / Pico 2 W | No | Microcontroller without Linux (264-520 KB RAM): cannot run SIP or CPython. It would need a separate firmware. |

SIP uses about 45 MB of RAM and almost no CPU when idle; the Bluetooth bridge adds about 20 MB.
On Zero boards the hotspot and Bluetooth share one radio: both work at the same time, with lower
Wi-Fi throughput, which the app does not need. Use a good power supply (5 V / 2.5 A): the relay
board and the radio draw current at the same time.

## Tests

```bash
python3 -m unittest discover -s tests          # protocol + import validation
python3 tests/ble_socket_sim.py --sip-port 80  # BLE protocol over TCP, for app live tests
```
