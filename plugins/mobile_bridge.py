# !/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Mobile bridge plugin for the SIP mobile app.

Provides:
  * /api/v1/info          (no login)  device identity + capabilities
  * /api/v1/config  GET   full configuration export (options, stations, programs)
  * /api/v1/config  POST  batch import of a configuration (optionally dry_run)
  * A BLE GATT peripheral that tunnels the app's HTTP requests to this
    SIP instance (see plugins/_ble_bridge.py), protected by a pairing PIN.
  * /api/v1/time    POST  set the system clock and RTC from the phone
  * /api/v1/update/{begin,chunk,apply} POST  install a SIP release package
    that the phone downloaded while it had internet (see _phone_update.py)
  * /api/v1/changelog GET what changed in each SIP version (?since=&until=),
    so the app can tell what an update brought
  * /api/v1/events  GET   journal of what happened (outages, rain...), so the
    app can show what is new when it connects (see _events.py)
  * A settings page (/mobile-bridge) showing the pairing QR code to print and
    stick on the controller box.

Enable by making the file group-executable (Plugin Manager or
`chmod g+x plugins/mobile_bridge.py`) and restart SIP.
"""

from __future__ import print_function

import errno
import json
import random
import string
import time

try:
    from urllib.parse import quote
except ImportError:  # Python 2
    from urllib import quote  # type: ignore

import gv
from helpers import jsave, write_error_text
from sip import template_render
from urls import urls
import web
import webpages
from webpages import ProtectedPage, WebPage

import _ble_bridge
import _events
import _phone_update

# fmt: off
urls.extend([
    u"/api/v1/info", u"plugins.mobile_bridge.api_info",
    u"/api/v1/config", u"plugins.mobile_bridge.api_config",
    u"/api/v1/time", u"plugins.mobile_bridge.api_time",
    u"/api/v1/events", u"plugins.mobile_bridge.api_events",
    u"/api/v1/changelog", u"plugins.mobile_bridge.api_changelog",
    u"/api/v1/update/begin", u"plugins.mobile_bridge.api_update_begin",
    u"/api/v1/update/chunk", u"plugins.mobile_bridge.api_update_chunk",
    u"/api/v1/update/apply", u"plugins.mobile_bridge.api_update_apply",
    u"/mobile-bridge", u"plugins.mobile_bridge.settings_page",
    u"/mobile-bridge-save", u"plugins.mobile_bridge.save_settings",
])
# fmt: on

gv.plugin_menu.append([_(u"Mobile App Bridge"), u"/mobile-bridge"])

SETTINGS_FILE = u"./data/mobile_bridge.json"
CONFIG_FORMAT = u"sip-config"
CONFIG_VERSION = 1

# Options that can be exported / imported in batch. System-level settings that
# could lock the user out (port, IP, language, passphrase, pigpio) are excluded.
INT_OPTIONS = [
    u"tz", u"tf", u"nbrd", u"seq", u"sdt", u"mas", u"mton", u"mtoff", u"wl",
    u"lr", u"urs", u"rst", u"lg", u"idd", u"upas",
]
STR_OPTIONS = [u"name", u"loc", u"tu"]
STATION_BYTE_LISTS = [u"ir", u"iw", u"mo", u"show"]
PROGRAM_TYPES = [u"alldays", u"evendays", u"odddays", u"interval"]

_sysrand = random.SystemRandom()


def _new_pin():
    return u"".join(_sysrand.choice(string.digits) for _ in range(6))


def _new_id():
    return u"".join(_sysrand.choice(u"0123456789abcdef") for _ in range(6))


def load_settings():
    try:
        with open(SETTINGS_FILE, u"r") as f:
            s = json.load(f)
    except (IOError, ValueError):
        s = {}
    changed = False
    defaults = {
        u"device_id": _new_id,
        u"pin": _new_pin,
        u"ble_enabled": lambda: True,
        u"ble_chunk": lambda: 180,
        u"hotspot_ssid": lambda: u"",
        u"hotspot_psk": lambda: u"",
        u"hotspot_ip": lambda: u"10.42.0.1",
    }
    for k, factory in defaults.items():
        if k not in s:
            s[k] = factory()
            changed = True
    if changed:
        save_settings_file(s)
    return s


def save_settings_file(s):
    with open(SETTINGS_FILE, u"w") as f:
        json.dump(s, f, indent=4, sort_keys=True)


bridge_settings = load_settings()


def ble_name():
    return u"SIP-" + bridge_settings[u"device_id"]


def device_info():
    return {
        u"id": bridge_settings[u"device_id"],
        u"name": gv.sd[u"name"],
        u"fwv": gv.ver_str,
    }


def pairing_uri():
    s = bridge_settings
    params = [
        (u"v", u"1"),
        (u"id", s[u"device_id"]),
        (u"n", gv.sd[u"name"]),
        (u"ble", ble_name()),
        (u"pin", s[u"pin"]),
    ]
    if s.get(u"hotspot_ssid"):
        params += [
            (u"ssid", s[u"hotspot_ssid"]),
            (u"psk", s.get(u"hotspot_psk", u"")),
            (u"ip", s.get(u"hotspot_ip") or u"10.42.0.1"),
            (u"port", str(gv.sd[u"htp"])),
        ]
    q = u"&".join(
        u"{}={}".format(k, quote(v.encode(u"utf-8"), safe=u"")) for k, v in params
    )
    return u"sipctl://pair?" + q


def qr_svg(text):
    """Inline SVG of a QR code, or None when the 'segno' library is missing."""
    try:
        import segno  # type: ignore
    except ImportError:
        return None
    return segno.make(text, error=u"m").svg_inline(scale=6, border=2)


###########################
## BLE server start-up   ##

ble_server = None


def _start_ble():
    global ble_server
    if not bridge_settings.get(u"ble_enabled"):
        return
    ble_server = _ble_bridge.BleServer(
        ble_name(),
        _ble_bridge.http_forwarder(gv.sd[u"htp"]),
        lambda: bridge_settings[u"pin"],
        device_info,
        chunk_size=int(bridge_settings.get(u"ble_chunk", 180)),
    )
    ble_server.start()


def ble_status():
    if not bridge_settings.get(u"ble_enabled"):
        return {u"enabled": False, u"running": False, u"error": u""}
    if ble_server is None:
        return {u"enabled": True, u"running": False, u"error": u"not started"}
    return {
        u"enabled": True,
        u"running": ble_server.running,
        u"error": ble_server.error or u"",
    }


##########################
## Configuration export ##


def export_config():
    return {
        u"format": CONFIG_FORMAT,
        u"version": CONFIG_VERSION,
        u"exported_at": int(gv.now),
        u"dse": int(gv.now // 86400),
        u"device": device_info(),
        u"options": dict(
            [(k, gv.sd[k]) for k in INT_OPTIONS + STR_OPTIONS if k in gv.sd]
        ),
        u"stations": dict(
            [(u"names", list(gv.snames))]
            + [(k, list(gv.sd[k])) for k in STATION_BYTE_LISTS]
        ),
        u"programs": gv.pd,
    }


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_program(p, nbrd, nst, idd, idx):
    errs = []
    where = u"programs[{}]".format(idx)
    if not isinstance(p, dict):
        return [where + u": must be an object"]
    for k in [u"enabled", u"day_mask", u"interval_base_day", u"start_min",
              u"stop_min", u"cycle_min"]:
        if not _is_int(p.get(k)):
            errs.append(u"{}.{}: integer required".format(where, k))
    if p.get(u"type") not in PROGRAM_TYPES:
        errs.append(u"{}.type: one of {}".format(where, PROGRAM_TYPES))
    if not isinstance(p.get(u"name", u""), (type(u""), str)):
        errs.append(where + u".name: string required")
    sm = p.get(u"station_mask")
    if not isinstance(sm, list) or len(sm) != nbrd or not all(
            _is_int(x) and 0 <= x <= 255 for x in sm):
        errs.append(u"{}.station_mask: {} bytes required".format(where, nbrd))
    ds = p.get(u"duration_sec")
    want = nst if idd else 1
    if not isinstance(ds, list) or len(ds) != want or not all(
            _is_int(x) and x >= 0 for x in ds):
        errs.append(u"{}.duration_sec: {} non-negative integers required".format(
            where, want))
    if errs:
        return errs
    # stop_min may pass midnight for single runs (SIP's editor allows it).
    if not (0 <= p[u"start_min"] < 1440 and p[u"start_min"] < p[u"stop_min"] <= 2880):
        errs.append(where + u": start_min/stop_min out of range")
    if p[u"type"] == u"interval":
        if p[u"interval_base_day"] < 1 or not (
                0 <= p[u"day_mask"] < p[u"interval_base_day"]):
            errs.append(where + u": invalid interval")
    elif not 0 <= p[u"day_mask"] <= 255:
        errs.append(where + u": invalid day_mask")
    return errs


def plan_import(cfg):
    """Validate a configuration document. Returns (errors, plan) where plan
    contains the normalised sections to apply."""
    errors = []
    plan = {}
    if not isinstance(cfg, dict):
        return [u"document must be a JSON object"], plan
    if cfg.get(u"format", CONFIG_FORMAT) != CONFIG_FORMAT:
        errors.append(u"unknown format")
    if cfg.get(u"version", CONFIG_VERSION) > CONFIG_VERSION:
        errors.append(u"configuration version too new for this bridge")

    nbrd = gv.sd[u"nbrd"]
    idd = gv.sd[u"idd"]
    opts = cfg.get(u"options")
    if opts is not None:
        if not isinstance(opts, dict):
            errors.append(u"options must be an object")
        else:
            clean = {}
            for k, v in opts.items():
                if k in INT_OPTIONS:
                    if not _is_int(v):
                        errors.append(u"options.{}: integer required".format(k))
                    else:
                        clean[k] = v
                elif k in STR_OPTIONS:
                    if not isinstance(v, (type(u""), str)):
                        errors.append(u"options.{}: string required".format(k))
                    else:
                        clean[k] = v
                # unknown keys are ignored on purpose (forward compatibility)
            if u"nbrd" in clean and not 1 <= clean[u"nbrd"] <= 64:
                errors.append(u"options.nbrd out of range")
            for k in (u"mton", u"mtoff"):
                if k in clean and not -60 <= clean[k] <= 60:
                    errors.append(u"options.{} must be between -60 and 60".format(k))
            nbrd = clean.get(u"nbrd", nbrd)
            idd = clean.get(u"idd", idd)
            plan[u"options"] = clean
    nst = nbrd * 8
    mas = plan.get(u"options", {}).get(u"mas", gv.sd[u"mas"])
    if not 0 <= mas <= nst:
        errors.append(u"options.mas out of range")

    st = cfg.get(u"stations")
    if st is not None:
        if not isinstance(st, dict):
            errors.append(u"stations must be an object")
        else:
            clean = {}
            names = st.get(u"names")
            if names is not None:
                if not isinstance(names, list) or len(names) != nst:
                    errors.append(u"stations.names: {} names required".format(nst))
                else:
                    clean[u"names"] = [u"{}".format(n)[: gv.sd[u"snlen"]] for n in names]
            for k in STATION_BYTE_LISTS:
                if k in st:
                    v = st[k]
                    if not isinstance(v, list) or len(v) != nbrd or not all(
                            _is_int(x) and 0 <= x <= 255 for x in v):
                        errors.append(u"stations.{}: {} bytes required".format(k, nbrd))
                    else:
                        clean[k] = v
            plan[u"stations"] = clean

    progs = cfg.get(u"programs")
    if progs is not None:
        if not isinstance(progs, list):
            errors.append(u"programs must be a list")
        else:
            for i, p in enumerate(progs):
                errors.extend(validate_program(p, nbrd, nst, idd, i))
            plan[u"programs"] = progs
    return errors, plan


def apply_import(plan):
    applied = []
    opts = plan.get(u"options", {})
    if opts:
        new_nbrd = opts.get(u"nbrd", gv.sd[u"nbrd"])
        if new_nbrd != gv.sd[u"nbrd"]:
            webpages.change_options.update_scount(None, {u"onbrd": str(new_nbrd - 1)})
            gv.sd[u"nbrd"] = new_nbrd
            gv.sd[u"nst"] = new_nbrd * 8
            webpages.change_options.update_prog_lists(None, u"nbrd")
        new_idd = opts.get(u"idd", gv.sd[u"idd"])
        if new_idd != gv.sd[u"idd"]:
            gv.sd[u"idd"] = new_idd
            webpages.change_options.update_prog_lists(None, u"idd")
        for k, v in opts.items():
            if k not in (u"nbrd", u"idd"):
                gv.sd[k] = v
        applied.append(u"options")
    st = plan.get(u"stations", {})
    if st:
        if u"names" in st:
            gv.snames = st[u"names"]
            jsave(gv.snames, u"snames")
        for k in STATION_BYTE_LISTS:
            if k in st:
                gv.sd[k] = list(st[k])
        applied.append(u"stations")
    if u"programs" in plan:
        gv.pd[:] = plan[u"programs"]
        gv.pnames = [str(p.get(u"name", u"")) for p in gv.pd]
        jsave(gv.pd, u"programData")
        applied.append(u"programs")
    jsave(gv.sd, u"sd")
    if u"options" in applied:
        webpages.report_option_change()
    if u"stations" in applied:
        webpages.report_station_names()
    if u"programs" in applied:
        webpages.report_program_change()
    return applied


def _json_headers():
    web.header(u"Content-Type", u"application/json")
    web.header(u"Cache-Control", u"no-cache")


#########################
## Class definitions   ##


class api_info(WebPage):
    """Public identity / capability endpoint (no login required)."""

    def GET(self):
        _json_headers()
        info = device_info()
        info.update({
            u"api": 1,
            u"upas": gv.sd[u"upas"],
            u"nbrd": gv.sd[u"nbrd"],
            u"ble": ble_status(),
            u"features": [u"config_export", u"config_import", u"ble",
                           u"time_sync", u"package_update", u"events",
                           u"changelog"],
            u"clock": _phone_update.clock_info(),
        })
        return json.dumps(info)


class api_config(ProtectedPage):
    """GET: export the configuration. POST: import (batch) a configuration.
    POST body is the JSON document; ?dry_run=1 only validates."""

    def GET(self):
        _json_headers()
        return json.dumps(export_config())

    def POST(self):
        _json_headers()
        try:
            cfg = json.loads(web.data().decode(u"utf-8"))
        except (ValueError, UnicodeDecodeError):
            web.ctx.status = u"400 Bad Request"
            return json.dumps({u"ok": False, u"errors": [u"invalid JSON"]})
        errors, plan = plan_import(cfg)
        if errors:
            web.ctx.status = u"400 Bad Request"
            return json.dumps({u"ok": False, u"errors": errors})
        if web.input(dry_run=u"0").dry_run == u"1":
            return json.dumps({u"ok": True, u"dry_run": True,
                               u"sections": sorted(plan.keys())})
        applied = apply_import(plan)
        return json.dumps({u"ok": True, u"applied": applied,
                           u"config": export_config()})


def _body_json():
    try:
        j = json.loads(web.data().decode(u"utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise _phone_update.UpdateError(u"invalid JSON")
    if not isinstance(j, dict):
        raise _phone_update.UpdateError(u"invalid JSON")
    return j


def _guarded(fn):
    """JSON answer for an UpdateError instead of a server error page."""
    _json_headers()
    try:
        out = fn()
        out[u"ok"] = True
        return json.dumps(out)
    except _phone_update.UpdateError as e:
        web.ctx.status = {400: u"400 Bad Request", 409: u"409 Conflict"}.get(
            e.status, u"500 Internal Server Error")
        out = {u"ok": False, u"error": u"{}".format(e)}
        out.update(e.extra)
        return json.dumps(out)
    except (IOError, OSError) as e:
        web.ctx.status = u"500 Internal Server Error"
        text = write_error_text(e.filename) if e.errno in (errno.EACCES, errno.EPERM) else u"{}".format(e)
        return json.dumps({u"ok": False, u"error": text})


upload = _phone_update.Upload()
journal = _events.Journal(u"./data/events.json")


class api_events(ProtectedPage):
    """GET ?after=<id>&log=<journal id the app saw>: events after that id
    (all of them when the journal was reset)."""

    def GET(self):
        _json_headers()
        q = web.input(after=u"0", log=u"", limit=u"100")
        try:
            after, limit = int(q.after), max(1, min(300, int(q.limit)))
        except ValueError:
            after, limit = 0, 100
        if q.log and q.log != journal.data[u"log"]:
            after = 0
        out = journal.since(after, limit)
        out[u"ok"] = True
        return json.dumps(out)


class api_changelog(ProtectedPage):
    """GET ?since=<version>&until=<version>: releases newer than since (the
    version the app saw before an update), newest first."""

    def GET(self):
        _json_headers()
        q = web.input(since=u"", until=u"")
        return json.dumps({
            u"ok": True,
            u"version": gv.ver_str,
            u"releases": _phone_update.read_changelog(since=q.since, until=q.until),
        })


class api_time(ProtectedPage):
    """POST {"utc": seconds}: set the system clock (and RTC) from the phone."""

    def POST(self):
        def run():
            utc = _body_json().get(u"utc")
            if not isinstance(utc, (int, float)) or isinstance(utc, bool) or utc < 1.6e9:
                raise _phone_update.UpdateError(u"utc: seconds since 1970 required")
            before = time.time()
            out = _phone_update.set_clock(utc)
            journal.clock_changed(before, utc)
            out[u"clock"] = _phone_update.clock_info()
            return out
        return _guarded(run)


class api_update_begin(ProtectedPage):
    """POST {"version", "size", "sha256"} -> {"received": bytes already here}."""

    def POST(self):
        def run():
            j = _body_json()
            return {u"received": upload.begin(j.get(u"version"), j.get(u"size"), j.get(u"sha256"))}
        return _guarded(run)


class api_update_chunk(ProtectedPage):
    """POST ?offset=N with a base64 body -> {"received": bytes}."""

    def POST(self):
        def run():
            try:
                offset = int(web.input(offset=u"-1").offset)
            except ValueError:
                offset = -1
            return {u"received": upload.chunk(offset, web.data().decode(u"ascii", u"replace"))}
        return _guarded(run)


class api_update_apply(ProtectedPage):
    """POST: verify, install and restart SIP. Answers before restarting."""

    def POST(self):
        def run():
            release = _phone_update.install(upload.verified_package(),
                                            current_version=gv.ver_str)
            upload.discard()
            from helpers import restart
            restart(wait=2)  # in its own thread, after this answer is sent
            return {u"version": release[u"version"], u"restarting": True}
        return _guarded(run)


class settings_page(ProtectedPage):
    def GET(self):
        uri = pairing_uri()
        return template_render.mobile_bridge(
            bridge_settings, ble_name(), uri, qr_svg(uri), ble_status()
        )


class save_settings(ProtectedPage):
    def GET(self):
        q = web.input()
        if q.get(u"new_pin") == u"1":
            bridge_settings[u"pin"] = _new_pin()
        else:
            for k in (u"hotspot_ssid", u"hotspot_psk", u"hotspot_ip"):
                if k in q:
                    bridge_settings[k] = q[k].strip()
            bridge_settings[u"ble_enabled"] = q.get(u"ble_enabled") in (u"on", u"1")
            try:
                bridge_settings[u"ble_chunk"] = max(20, min(500, int(q.get(u"ble_chunk", 180))))
            except ValueError:
                pass
        save_settings_file(bridge_settings)
        raise web.seeother(u"/mobile-bridge")


_start_ble()
journal.started(gv.ver_str)
_events.run_background(journal, gv.ver_str, lambda: (gv.sd[u"urs"], gv.sd[u"rs"]))
