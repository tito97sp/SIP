# -*- coding: utf-8 -*-
"""
Controller events for the mobile app ("what happened while nobody looked").

The farm has no internet, so nothing can be pushed to the phone. Instead SIP
keeps a short journal and the app shows what is new when it connects:

  * power_outage   SIP was off for a while (from/to), so scheduled watering
                   in that window did not happen
  * clock_lost     at start the clock was behind the last time SIP saw (dead
                   RTC battery or no RTC), so times are wrong until the phone
                   sets them
  * updated        SIP now runs another version (from/to)
  * rain_started / rain_stopped   the rain sensor changed
  * clock_set      the phone corrected the clock by more than a minute

Each event: {"id", "utc", "type", "level": info|warning|alert, "data": {}}.
The journal has a random "log" id so the app notices when it was reset.
"""

from __future__ import print_function

import json
import os
import random
import threading
import time

MAX_EVENTS = 300
HEARTBEAT_SECONDS = 60
# Off for longer than this counts as an outage (a restart takes seconds).
OUTAGE_SECONDS = 5 * 60

LEVELS = {
    u"power_outage": u"alert",
    u"clock_lost": u"alert",
    u"updated": u"info",
    u"rain_started": u"info",
    u"rain_stopped": u"info",
    u"clock_set": u"warning",
}


class Journal(object):
    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        self.lock = threading.RLock()
        self.data = self._load()

    def _load(self):
        try:
            with open(self.path, u"r") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get(u"events"), list) and d.get(u"log"):
                return d
        except (IOError, OSError, ValueError):
            pass
        rnd = random.SystemRandom()
        return {u"log": u"".join(rnd.choice(u"0123456789abcdef") for _ in range(8)),
                u"next": 1, u"events": [], u"heartbeat": None}

    def _save(self):
        tmp = self.path + u".tmp"
        try:
            with open(tmp, u"w") as f:
                json.dump(self.data, f)
            if os.name == u"nt" and os.path.exists(self.path):
                os.remove(self.path)
            os.rename(tmp, self.path)
        except (IOError, OSError) as e:  # the bridge works without the journal
            print(u"mobile_bridge: cannot save the event journal:", e)

    def add(self, kind, **data):
        with self.lock:
            ev = {u"id": self.data[u"next"], u"utc": int(self.clock()), u"type": kind,
                  u"level": LEVELS.get(kind, u"info"), u"data": data}
            self.data[u"next"] += 1
            self.data[u"events"] = (self.data[u"events"] + [ev])[-MAX_EVENTS:]
            self._save()
            return ev

    def since(self, after_id=0, limit=100):
        with self.lock:
            evs = [e for e in self.data[u"events"] if e[u"id"] > after_id]
            return {u"log": self.data[u"log"], u"last_id": self.data[u"next"] - 1,
                    u"events": evs[-limit:]}

    # -------------------------------------------------------- start / heartbeat

    def started(self, version):
        """Call once at start: compares with the last heartbeat."""
        with self.lock:
            now = int(self.clock())
            hb = self.data.get(u"heartbeat") or {}
            last = hb.get(u"utc")
            if isinstance(last, int):
                if now < last - 60:
                    self.add(u"clock_lost", last_seen=last, clock_at_start=now)
                elif now - last > OUTAGE_SECONDS:
                    self.add(u"power_outage", **{u"from": last, u"to": now})
            old = hb.get(u"version")
            if old and version and old != version:
                self.add(u"updated", **{u"from": old, u"to": version})
            self.beat(version)

    def beat(self, version=None):
        with self.lock:
            hb = self.data.get(u"heartbeat") or {}
            self.data[u"heartbeat"] = {u"utc": int(self.clock()),
                                       u"version": version or hb.get(u"version")}
            self._save()

    def clock_changed(self, old_utc, new_utc):
        if abs(new_utc - old_utc) >= 60:
            self.add(u"clock_set", before=int(old_utc), after=int(new_utc))
        self.beat()  # a heartbeat in the old clock would look like an outage


class RainWatcher(object):
    """Turns rain sensor readings into rain_started / rain_stopped events."""

    def __init__(self, journal):
        self.journal = journal
        self.last = None

    def update(self, enabled, raining):
        state = bool(raining) if enabled else None
        if self.last is not None and state is not None and state != self.last:
            self.journal.add(u"rain_started" if state else u"rain_stopped")
        self.last = state


def run_background(journal, version, read_rain, sleep=time.sleep):
    """Heartbeat every minute and rain sensor every 5 s (daemon thread)."""
    rain = RainWatcher(journal)

    def loop():
        n = 0
        while True:
            try:
                enabled, raining = read_rain()
                rain.update(enabled, raining)
                n += 1
                if n % (HEARTBEAT_SECONDS // 5) == 0:
                    journal.beat(version)
            except Exception as e:  # never let the journal stop SIP
                print(u"events:", e)
            sleep(5)

    t = threading.Thread(target=loop)
    t.daemon = True
    t.start()
    return t
