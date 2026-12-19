# -*- coding: utf-8 -*-
"""Tests for the controller event journal shown by the mobile app."""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugins"))

import _events as ev  # noqa: E402


class Clock(object):
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = os.path.join(self.dir, "events.json")
        self.clock = Clock(1800000000)

    def journal(self):
        return ev.Journal(self.path, clock=self.clock)

    def types(self, j, after=0):
        return [e["type"] for e in j.since(after)["events"]]

    def test_first_start_is_quiet(self):
        j = self.journal()
        j.started("4.1.61")
        self.assertEqual(self.types(j), [])

    def test_restart_is_not_an_outage(self):
        self.journal().started("4.1.61")
        self.clock.t += 90
        j = self.journal()
        j.started("4.1.61")
        self.assertEqual(self.types(j), [])

    def test_outage_and_update(self):
        self.journal().started("4.1.61")
        self.clock.t += 3 * 3600
        j = self.journal()
        j.started("4.1.62")
        evs = j.since()["events"]
        self.assertEqual([e["type"] for e in evs], ["power_outage", "updated"])
        self.assertEqual(evs[0]["data"], {"from": 1800000000, "to": 1800000000 + 3 * 3600})
        self.assertEqual(evs[0]["level"], "alert")
        self.assertEqual(evs[1]["data"], {"from": "4.1.61", "to": "4.1.62"})

    def test_clock_lost(self):
        self.journal().started("4.1.61")
        self.clock.t = 86400  # RTC battery dead: back in 1970
        j = self.journal()
        j.started("4.1.61")
        self.assertEqual(self.types(j), ["clock_lost"])
        # Once the phone sets the clock, the next heartbeat is normal again.
        self.clock.t = 1800000500
        j.clock_changed(86400, 1800000500)
        self.assertEqual(self.types(j), ["clock_lost", "clock_set"])
        self.clock.t += 120
        self.journal().started("4.1.61")
        self.assertEqual(self.types(self.journal()), ["clock_lost", "clock_set"])

    def test_small_clock_fix_is_not_reported(self):
        j = self.journal()
        j.clock_changed(1000, 1030)
        self.assertEqual(self.types(j), [])

    def test_since_and_log(self):
        j = self.journal()
        for _ in range(5):
            j.add("rain_started")
        out = j.since(3)
        self.assertEqual([e["id"] for e in out["events"]], [4, 5])
        self.assertEqual(out["last_id"], 5)
        self.assertEqual(self.journal().since()["log"], out["log"])  # persisted
        self.assertEqual(len(j.since(0, limit=2)["events"]), 2)

    def test_journal_is_bounded(self):
        j = self.journal()
        for _ in range(ev.MAX_EVENTS + 20):
            j.add("rain_started")
        evs = j.since(0, limit=1000)["events"]
        self.assertEqual(len(evs), ev.MAX_EVENTS)
        self.assertEqual(evs[-1]["id"], ev.MAX_EVENTS + 20)

    def test_corrupt_file_starts_over(self):
        with open(self.path, "w") as f:
            f.write("{")
        j = self.journal()
        j.add("rain_started")
        self.assertEqual(self.types(j), ["rain_started"])


class RainTest(unittest.TestCase):
    def test_changes_only(self):
        added = []

        class J(object):
            def add(self, kind):
                added.append(kind)

        w = ev.RainWatcher(J())
        for enabled, raining in [(1, 0), (1, 0), (1, 1), (1, 1), (1, 0), (0, 1), (1, 1)]:
            w.update(enabled, raining)
        # Turning the sensor off and on again is not rain.
        self.assertEqual(added, ["rain_started", "rain_stopped"])


if __name__ == "__main__":
    unittest.main()
