# !/usr/bin/env python
# -*- coding: utf-8 -*-
"""
BLE <-> HTTP bridge for the SIP mobile app.

This module is NOT a plugin by itself (its name starts with "_" so the plugin
loader skips it). It is used by plugins/mobile_bridge.py.

Protocol (version 1) - see docs in the mobile app repository (docs/ble-protocol.md):

GATT service  : SERVICE_UUID
  RX char     : phone -> Pi   (write / write without response)
  TX char     : Pi -> phone   (notify)
  INFO char   : read, small JSON {"api":1,"id":..,"name":..}

Every GATT packet = 1 header byte + payload bytes.
  header bit 7 (0x80) = FINAL packet of the message
  header bits 0-6     = message sequence number (mod 128)
A message is the UTF-8 JSON obtained by concatenating the payloads of all
packets with the same sequence number up to (and including) the FINAL one.

Messages phone -> Pi:
  {"t":"hello"}
  {"t":"auth","mac":"<hex HMAC-SHA256(key=PIN, msg=nonce bytes)>"}
  {"t":"req","id":1,"m":"GET","p":"/jc","q":{"pw":"..."},"b":"","ct":""}
Messages Pi -> phone:
  {"t":"challenge","nonce":"<hex>","api":1,"id":"<device id>","name":"<name>"}
  {"t":"auth","ok":true}
  {"t":"res","id":1,"s":200,"ct":"application/json","loc":"","b":"..."}
  {"t":"err","id":1,"e":"<code>"}
"""

from __future__ import print_function

import hashlib
import hmac
import json
import os
import sys
import threading
import time

try:  # Python 3
    from urllib.parse import urlencode
    import urllib.request as urlrequest
    from urllib.error import HTTPError, URLError
except ImportError:  # Python 2 (not supported for BLE, kept importable)
    from urllib import urlencode  # type: ignore
    import urllib2 as urlrequest  # type: ignore
    from urllib2 import HTTPError, URLError  # type: ignore

API_VERSION = 1

SERVICE_UUID = u"5f1e0001-8c2b-4e6a-9d2e-51b0e1a7c0de"
RX_UUID = u"5f1e0002-8c2b-4e6a-9d2e-51b0e1a7c0de"
TX_UUID = u"5f1e0003-8c2b-4e6a-9d2e-51b0e1a7c0de"
INFO_UUID = u"5f1e0004-8c2b-4e6a-9d2e-51b0e1a7c0de"

FINAL = 0x80
SEQ_MASK = 0x7F
MAX_MESSAGE_BYTES = 256 * 1024
MAX_FAILED_AUTH = 5
LOCKOUT_SECONDS = 60
UPSTREAM_TIMEOUT = 20


def make_mac(pin, nonce_hex):
    """HMAC-SHA256 of the nonce bytes keyed with the PIN, as lower-case hex."""
    return hmac.new(
        pin.encode(u"utf-8"), bytes(bytearray.fromhex(nonce_hex)), hashlib.sha256
    ).hexdigest()


def encode_message(obj, seq, chunk_size):
    """Split a JSON-serialisable object into GATT packets (list of bytes)."""
    data = json.dumps(obj, separators=(u",", u":")).encode(u"utf-8")
    if chunk_size < 1:
        raise ValueError(u"chunk_size must be >= 1")
    seq &= SEQ_MASK
    packets = []
    for start in range(0, max(len(data), 1), chunk_size):
        part = data[start:start + chunk_size]
        last = start + chunk_size >= len(data)
        header = seq | (FINAL if last else 0)
        packets.append(bytes(bytearray([header])) + part)
    return packets


class Reassembler(object):
    """Collects packets into complete messages."""

    def __init__(self, max_bytes=MAX_MESSAGE_BYTES):
        self.max_bytes = max_bytes
        self._seq = None
        self._buf = bytearray()

    def feed(self, packet):
        """Returns the decoded message (dict) when complete, else None.
        Raises ValueError on malformed input."""
        packet = bytearray(packet)
        if not packet:
            return None
        header = packet[0]
        seq = header & SEQ_MASK
        if self._seq is not None and seq != self._seq:
            # A new message started before the previous one finished: drop old.
            self._buf = bytearray()
        self._seq = seq
        self._buf.extend(packet[1:])
        if len(self._buf) > self.max_bytes:
            self._buf = bytearray()
            self._seq = None
            raise ValueError(u"message too large")
        if header & FINAL:
            raw = bytes(self._buf)
            self._buf = bytearray()
            self._seq = None
            msg = json.loads(raw.decode(u"utf-8"))
            if not isinstance(msg, dict):
                raise ValueError(u"message must be a JSON object")
            return msg
        return None


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401
        return None


def http_forwarder(port):
    """Returns a function(method, path, query, body, content_type) that calls the
    local SIP web server and returns (status, content_type, location, body_text)."""
    opener = urlrequest.build_opener(_NoRedirect)

    def forward(method, path, query, body, content_type):
        url = u"http://127.0.0.1:{}{}".format(port, path)
        if query:
            url += (u"&" if u"?" in url else u"?") + urlencode(query)
        data = None
        if method == u"POST":
            data = (body or u"").encode(u"utf-8")
        req = urlrequest.Request(url, data=data)
        if method == u"POST":
            req.add_header(
                u"Content-Type", content_type or u"application/x-www-form-urlencoded"
            )
        try:
            resp = opener.open(req, timeout=UPSTREAM_TIMEOUT)
            status = resp.getcode()
            headers = resp.info()
            payload = resp.read()
        except HTTPError as e:  # includes 3xx because redirects are not followed
            status = e.code
            headers = e.headers
            payload = e.read() if hasattr(e, u"read") else b""
        ct = headers.get(u"Content-Type", u"") if headers else u""
        loc = headers.get(u"Location", u"") if headers else u""
        return status, ct, loc, payload.decode(u"utf-8", u"replace")

    return forward


class BridgeSession(object):
    """Protocol state machine for one BLE link.

    send_packet: callable(bytes) that notifies one packet to the phone.
    forward: callable(method, path, query, body, content_type) -> (status, ct, loc, body)
    get_pin / get_info: callables returning the current PIN and info dict.
    """

    def __init__(self, send_packet, forward, get_pin, get_info,
                 chunk_size=180, clock=time.time):
        self.send_packet = send_packet
        self.forward = forward
        self.get_pin = get_pin
        self.get_info = get_info
        self.chunk_size = chunk_size
        self.clock = clock
        self.reassembler = Reassembler()
        self.nonce = None
        self.authenticated = False
        self.failed = 0
        self.locked_until = 0
        self._tx_seq = 0
        self._lock = threading.Lock()

    # ---- outgoing -------------------------------------------------------
    def send(self, obj):
        with self._lock:
            seq = self._tx_seq
            self._tx_seq = (self._tx_seq + 1) & SEQ_MASK
            for p in encode_message(obj, seq, self.chunk_size):
                self.send_packet(p)

    # ---- incoming -------------------------------------------------------
    def on_packet(self, packet):
        try:
            msg = self.reassembler.feed(packet)
        except (ValueError, UnicodeDecodeError):
            self.send({u"t": u"err", u"id": None, u"e": u"bad_message"})
            return
        if msg is not None:
            self.handle(msg)

    def reset(self):
        """Called when the phone disconnects."""
        self.nonce = None
        self.authenticated = False
        self.reassembler = Reassembler()

    def handle(self, msg):
        t = msg.get(u"t")
        if t == u"hello":
            self.authenticated = False
            self.nonce = os.urandom(16).hex() if hasattr(bytes, u"hex") else \
                os.urandom(16).encode(u"hex")
            info = self.get_info()
            self.send({
                u"t": u"challenge",
                u"nonce": self.nonce,
                u"api": API_VERSION,
                u"id": info.get(u"id", u""),
                u"name": info.get(u"name", u""),
            })
        elif t == u"auth":
            self._handle_auth(msg)
        elif t == u"req":
            self._handle_req(msg)
        else:
            self.send({u"t": u"err", u"id": msg.get(u"id"), u"e": u"unknown_type"})

    def _handle_auth(self, msg):
        now = self.clock()
        if now < self.locked_until:
            self.send({u"t": u"auth", u"ok": False, u"e": u"locked",
                       u"retry": int(self.locked_until - now) + 1})
            return
        if not self.nonce:
            self.send({u"t": u"auth", u"ok": False, u"e": u"no_challenge"})
            return
        expected = make_mac(self.get_pin(), self.nonce)
        given = msg.get(u"mac", u"")
        self.nonce = None  # one attempt per challenge
        if isinstance(given, str) and hmac.compare_digest(expected, given.lower()):
            self.authenticated = True
            self.failed = 0
            self.send({u"t": u"auth", u"ok": True})
        else:
            self.failed += 1
            if self.failed >= MAX_FAILED_AUTH:
                self.locked_until = now + LOCKOUT_SECONDS
                self.failed = 0
            self.send({u"t": u"auth", u"ok": False, u"e": u"bad_pin"})

    def _handle_req(self, msg):
        rid = msg.get(u"id")
        if not self.authenticated:
            self.send({u"t": u"err", u"id": rid, u"e": u"not_authenticated"})
            return
        method = (msg.get(u"m") or u"GET").upper()
        path = msg.get(u"p") or u""
        query = msg.get(u"q") or {}
        if (method not in (u"GET", u"POST")
                or not path.startswith(u"/") or path.startswith(u"//")
                or not isinstance(query, dict)):
            self.send({u"t": u"err", u"id": rid, u"e": u"bad_request"})
            return
        try:
            status, ct, loc, body = self.forward(
                method, path, query, msg.get(u"b") or u"", msg.get(u"ct") or u""
            )
        except (URLError, IOError, OSError) as e:
            print(u"mobile_bridge: upstream error", e)
            self.send({u"t": u"err", u"id": rid, u"e": u"upstream"})
            return
        self.send({u"t": u"res", u"id": rid, u"s": status, u"ct": ct,
                   u"loc": loc, u"b": body})


def no_bluetooth_reason(sys_class=u"/sys/class/bluetooth"):
    """Why BLE cannot work on this machine, or None if it may.

    On Linux every Bluetooth adapter appears as /sys/class/bluetooth/hciN. Without
    one (a PC, WSL, a Pi Zero without W) bless would wait ~25 s for BlueZ and fail.
    """
    if not sys.platform.startswith(u"linux"):
        return None
    try:
        adapters = [n for n in os.listdir(sys_class) if n.startswith(u"hci")]
    except OSError:
        adapters = []
    if adapters:
        return None
    return (u"No Bluetooth adapter found (PC, WSL or board without Bluetooth): "
            u"Bluetooth disabled, Wi-Fi/HTTP access still works")


class BleServer(object):
    """Runs a BLE GATT peripheral with `bless` in a background thread."""

    def __init__(self, device_name, forward, get_pin, get_info, chunk_size=180):
        self.device_name = device_name
        self.forward = forward
        self.get_pin = get_pin
        self.get_info = get_info
        self.chunk_size = chunk_size
        self.error = None
        self.running = False
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name=u"mobile_bridge_ble")
        self._thread.daemon = True
        self._thread.start()

    def _run(self):
        missing = no_bluetooth_reason()
        if missing:
            self.error = missing
            print(u"mobile_bridge:", self.error)
            return
        try:
            import asyncio
            from bless import (  # type: ignore
                BlessServer,
                GATTCharacteristicProperties as Props,
                GATTAttributePermissions as Perms,
            )
        except Exception as e:  # bless not installed / python 2
            self.error = u"BLE library 'bless' not available: {}".format(e)
            print(u"mobile_bridge:", self.error)
            return

        from concurrent.futures import ThreadPoolExecutor

        # One worker keeps packets in arrival order (reassembly depends on it).
        worker = ThreadPoolExecutor(max_workers=1)
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        server = BlessServer(name=self.device_name, loop=loop)

        def send_packet(packet):
            def _notify():
                ch = server.get_characteristic(TX_UUID)
                ch.value = bytearray(packet)
                server.update_value(SERVICE_UUID, TX_UUID)
            loop.call_soon_threadsafe(_notify)

        session = BridgeSession(send_packet, self.forward, self.get_pin,
                                self.get_info, chunk_size=self.chunk_size)
        self.session = session

        def read_request(characteristic, **kwargs):
            if str(characteristic.uuid).lower() == INFO_UUID:
                info = dict(self.get_info())
                info[u"api"] = API_VERSION
                return bytearray(json.dumps(info).encode(u"utf-8"))
            return characteristic.value

        def write_request(characteristic, value, **kwargs):
            if str(characteristic.uuid).lower() != RX_UUID:
                return
            data = bytes(value)
            # Handle requests off the event loop: forwarding to HTTP blocks.
            worker.submit(session.on_packet, data)

        server.read_request_func = read_request
        server.write_request_func = write_request

        async def setup():
            await server.add_new_service(SERVICE_UUID)
            await server.add_new_characteristic(
                SERVICE_UUID, RX_UUID,
                Props.write | Props.write_without_response, None,
                Perms.writeable)
            await server.add_new_characteristic(
                SERVICE_UUID, TX_UUID, Props.notify | Props.read, None,
                Perms.readable)
            await server.add_new_characteristic(
                SERVICE_UUID, INFO_UUID, Props.read, None, Perms.readable)
            await server.start()

        try:
            loop.run_until_complete(setup())
            self.running = True
            print(u"mobile_bridge: BLE advertising as", self.device_name)
            loop.run_forever()
        except Exception as e:
            if u"org.bluez" in str(e):
                self.error = (u"Bluetooth service (BlueZ) is not running: "
                              u"sudo systemctl enable --now bluetooth ({})".format(e))
            else:
                self.error = u"BLE server error: {}".format(e)
            self.running = False
            print(u"mobile_bridge:", self.error)
