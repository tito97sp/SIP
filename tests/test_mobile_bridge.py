# -*- coding: utf-8 -*-
"""Unit tests for the mobile bridge (run: python3 -m unittest discover tests)."""
import builtins
import json
import os
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugins"))

import _ble_bridge as bb  # noqa: E402


class Link(object):
    """Collects notified packets and decodes them back into messages."""

    def __init__(self):
        self.r = bb.Reassembler()
        self.messages = []

    def __call__(self, packet):
        m = self.r.feed(packet)
        if m is not None:
            self.messages.append(m)


def make_session(forward=None, pin="123456", chunk=20, clock=None):
    link = Link()
    fwd = forward or (lambda *a: (200, "application/json", "", '{"ok":1}'))
    s = bb.BridgeSession(link, fwd, lambda: pin, lambda: {"id": "abc123", "name": "Farm"},
                         chunk_size=chunk, **({"clock": clock} if clock else {}))
    return s, link


def send(session, obj, seq=1, chunk=7):
    for p in bb.encode_message(obj, seq, chunk):
        session.on_packet(p)


def login(session, link, pin="123456"):
    send(session, {"t": "hello"})
    nonce = link.messages[-1]["nonce"]
    send(session, {"t": "auth", "mac": bb.make_mac(pin, nonce)}, seq=2)
    return link.messages[-1]


class FramingTest(unittest.TestCase):
    def test_roundtrip_large_unicode(self):
        obj = {"t": "res", "b": "riego ñandú " * 500}
        packets = bb.encode_message(obj, 5, 17)
        self.assertTrue(all(len(p) <= 18 for p in packets))
        self.assertEqual(packets[-1][0], 0x80 | 5)
        self.assertTrue(all(p[0] == 5 for p in packets[:-1]))
        r = bb.Reassembler()
        out = [r.feed(p) for p in packets]
        self.assertEqual(out[-1], obj)
        self.assertTrue(all(o is None for o in out[:-1]))

    def test_new_sequence_drops_partial(self):
        r = bb.Reassembler()
        first = bb.encode_message({"a": 1}, 1, 3)
        r.feed(first[0])
        second = bb.encode_message({"b": 2}, 2, 3)
        out = [r.feed(p) for p in second]
        self.assertEqual(out[-1], {"b": 2})

    def test_too_large(self):
        r = bb.Reassembler(max_bytes=10)
        with self.assertRaises(ValueError):
            for p in bb.encode_message({"x": "y" * 50}, 1, 4):
                r.feed(p)


class SessionTest(unittest.TestCase):
    def test_request_requires_auth(self):
        s, link = make_session()
        send(s, {"t": "req", "id": 1, "m": "GET", "p": "/jc"})
        self.assertEqual(link.messages[-1], {"t": "err", "id": 1, "e": "not_authenticated"})

    def test_auth_and_forward(self):
        calls = []

        def fwd(m, p, q, b, ct):
            calls.append((m, p, q, b, ct))
            return 303, "text/html", "/", ""
        s, link = make_session(fwd)
        ch = None
        send(s, {"t": "hello"})
        ch = link.messages[-1]
        self.assertEqual(ch["t"], "challenge")
        self.assertEqual(ch["id"], "abc123")
        send(s, {"t": "auth", "mac": bb.make_mac("123456", ch["nonce"])}, seq=2)
        self.assertEqual(link.messages[-1], {"t": "auth", "ok": True})
        send(s, {"t": "req", "id": 9, "m": "GET", "p": "/cv", "q": {"rd": "2", "pw": "x"}}, seq=3)
        self.assertEqual(calls, [("GET", "/cv", {"rd": "2", "pw": "x"}, "", "")])
        self.assertEqual(link.messages[-1]["s"], 303)
        self.assertEqual(link.messages[-1]["loc"], "/")
        self.assertEqual(link.messages[-1]["id"], 9)

    def test_bad_pin_and_lockout(self):
        now = [1000.0]
        s, link = make_session(clock=lambda: now[0])
        for _ in range(bb.MAX_FAILED_AUTH):
            self.assertFalse(login(s, link, pin="000000")["ok"])
        res = login(s, link)  # correct PIN but locked
        self.assertEqual(res["e"], "locked")
        now[0] += bb.LOCKOUT_SECONDS + 1
        self.assertTrue(login(s, link)["ok"])

    def test_nonce_single_use(self):
        s, link = make_session()
        send(s, {"t": "hello"})
        nonce = link.messages[-1]["nonce"]
        mac = bb.make_mac("123456", "00" * 16)
        send(s, {"t": "auth", "mac": mac}, seq=2)
        send(s, {"t": "auth", "mac": bb.make_mac("123456", nonce)}, seq=3)
        self.assertEqual(link.messages[-1]["e"], "no_challenge")

    def test_rejects_bad_paths(self):
        s, link = make_session()
        login(s, link)
        for p in ["http://evil/", "//evil", "jc", ""]:
            send(s, {"t": "req", "id": 3, "m": "GET", "p": p}, seq=4)
            self.assertEqual(link.messages[-1]["e"], "bad_request")
        send(s, {"t": "req", "id": 3, "m": "DELETE", "p": "/x"}, seq=5)
        self.assertEqual(link.messages[-1]["e"], "bad_request")

    def test_upstream_error(self):
        def fwd(*a):
            raise OSError("down")
        s, link = make_session(fwd)
        login(s, link)
        send(s, {"t": "req", "id": 4, "m": "GET", "p": "/jc"}, seq=6)
        self.assertEqual(link.messages[-1], {"t": "err", "id": 4, "e": "upstream"})

    def test_garbage(self):
        s, link = make_session()
        s.on_packet(b"\x81{not json")
        self.assertEqual(link.messages[-1]["e"], "bad_message")


def load_plugin(tmpdir):
    """Import plugins/mobile_bridge.py with SIP's modules stubbed."""
    builtins._ = lambda s: s
    saved = []
    gv = types.ModuleType("gv")
    gv.sd = {"name": "Farm", "loc": "", "tz": 48, "tf": 1, "nbrd": 1, "nst": 8, "seq": 1,
             "sdt": 0, "mas": 0, "mton": 0, "mtoff": 0, "wl": 100, "lr": 100, "urs": 0,
             "rst": 1, "lg": 1, "idd": 0, "upas": 0, "rs": 0, "tu": "C", "htp": 80, "snlen": 32,
             "ir": [0], "iw": [0], "mo": [0], "show": [255]}
    gv.snames = ["S%02d" % (i + 1) for i in range(8)]
    gv.pd = []
    gv.pnames = []
    gv.now = 20000 * 86400 + 3600
    gv.ver_str = "5.0.0"
    gv.plugin_menu = []
    helpers = types.ModuleType("helpers")
    helpers.jsave = lambda data, name: saved.append(name)
    helpers.write_error_text = str
    sip = types.ModuleType("sip")
    sip.template_render = None
    urls = types.ModuleType("urls")
    urls.urls = []
    web = types.ModuleType("web")

    class ChangeOptions(object):
        @staticmethod
        def update_scount(self, q):
            n = int(q["onbrd"]) + 1
            for k in ("ir", "iw", "mo"):
                gv.sd[k] = (gv.sd[k] + [0] * n)[:n]
            gv.sd["show"] = (gv.sd["show"] + [255] * n)[:n]
            gv.snames = (gv.snames + ["S%02d" % (i + 1) for i in range(len(gv.snames), n * 8)])[:n * 8]

        @staticmethod
        def update_prog_lists(self, change):
            pass
    webpages = types.ModuleType("webpages")
    webpages.ProtectedPage = webpages.WebPage = object
    webpages.change_options = ChangeOptions
    webpages.reported = []
    for name in ("report_option_change", "report_station_names", "report_program_change"):
        setattr(webpages, name, (lambda n: lambda: webpages.reported.append(n))(name))
    for m in (gv, helpers, sip, urls, web, webpages):
        sys.modules[m.__name__] = m
    sys.modules.pop("mobile_bridge", None)
    import mobile_bridge
    mobile_bridge.SETTINGS_FILE = os.path.join(tmpdir, "mb.json")
    return mobile_bridge, gv, saved


def program(**kw):
    p = {"enabled": 1, "type": "alldays", "day_mask": 0b0010101, "interval_base_day": 0,
         "start_min": 360, "stop_min": 400, "cycle_min": 0, "duration_sec": [600],
         "station_mask": [3], "name": "Morning"}
    p.update(kw)
    return p


class ConfigImportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cwd = os.getcwd()
        os.makedirs(os.path.join(cls.tmp, "data"))
        os.chdir(cls.tmp)  # plugin writes ./data/mobile_bridge.json at import
        try:
            cls.mb, cls.gv, cls.saved = load_plugin(cls.tmp)
        finally:
            os.chdir(cwd)

    def test_settings_generated(self):
        s = self.mb.bridge_settings
        self.assertEqual(len(s["pin"]), 6)
        self.assertTrue(s["pin"].isdigit())
        self.assertEqual(len(s["device_id"]), 6)

    def test_pairing_uri(self):
        self.mb.bridge_settings["hotspot_ssid"] = "SIP Finca"
        uri = self.mb.pairing_uri()
        self.assertTrue(uri.startswith("sipctl://pair?v=1&id="))
        self.assertIn("ssid=SIP%20Finca", uri)
        self.assertIn("pin=" + self.mb.bridge_settings["pin"], uri)

    def test_export_shape(self):
        cfg = self.mb.export_config()
        self.assertEqual(cfg["format"], "sip-config")
        self.assertEqual(cfg["dse"], 20000)
        self.assertEqual(len(cfg["stations"]["names"]), 8)
        self.assertNotIn("passphrase", cfg["options"])
        json.dumps(cfg)

    def test_validation_errors(self):
        errs, _ = self.mb.plan_import({"programs": [program(station_mask=[1, 2, 3])],
                                       "options": {"mton": 99, "wl": "x"}})
        self.assertTrue(any("station_mask" in e for e in errs))
        self.assertTrue(any("mton" in e for e in errs))
        self.assertTrue(any("options.wl" in e for e in errs))
        errs, _ = self.mb.plan_import({"programs": [program(type="interval", interval_base_day=3, day_mask=3, station_mask=[3] * self.gv.sd["nbrd"])]})
        self.assertTrue(any("invalid interval" in e for e in errs))

    def test_import_with_board_change(self):
        names = ["Zone %d" % i for i in range(16)]
        prog = program(station_mask=[1, 128], duration_sec=[300])
        cfg = {"format": "sip-config", "version": 1,
               "options": {"nbrd": 2, "wl": 80, "name": "Finca", "unknown": 1},
               "stations": {"names": names, "ir": [0, 1]},
               "programs": [prog]}
        errs, plan = self.mb.plan_import(cfg)
        self.assertEqual(errs, [])
        applied = self.mb.apply_import(plan)
        self.assertEqual(applied, ["options", "stations", "programs"])
        self.assertEqual(self.gv.sd["nbrd"], 2)
        self.assertEqual(self.gv.sd["nst"], 16)
        self.assertEqual(self.gv.sd["wl"], 80)
        self.assertEqual(self.gv.snames[15], "Zone 15")
        self.assertEqual(self.gv.sd["ir"], [0, 1])
        self.assertEqual(self.gv.pd, [prog])
        self.assertIn("programData", self.saved)


class BluetoothDetectionTest(unittest.TestCase):
    def test_no_adapter_is_reported(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("Linux only")
        d = tempfile.mkdtemp()
        self.assertIn("No Bluetooth adapter", bb.no_bluetooth_reason(d))
        self.assertIn("No Bluetooth adapter", bb.no_bluetooth_reason(os.path.join(d, "missing")))
        os.mkdir(os.path.join(d, "hci0"))
        self.assertIsNone(bb.no_bluetooth_reason(d))


if __name__ == "__main__":
    unittest.main()
