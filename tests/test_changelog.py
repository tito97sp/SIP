# -*- coding: utf-8 -*-
"""Tests for versions and changelog from Conventional Commits (tools/changelog.py)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "plugins"))

import changelog as cl  # noqa: E402
import _phone_update as pu  # noqa: E402


class ParseTest(unittest.TestCase):
    def test_conventional(self):
        c = cl.parse_commit("feat(ble): reconnect after restart (#12)")
        self.assertEqual((c["type"], c["scope"], c["text"], c["pr"], c["breaking"]),
                         ("feat", "ble", "reconnect after restart", 12, False))

    def test_breaking(self):
        self.assertTrue(cl.parse_commit("fix!: new API")["breaking"])
        c = cl.parse_commit("feat: x", "body\n\nBREAKING CHANGE: config v2")
        self.assertTrue(c["breaking"])
        self.assertEqual(c["breaking_note"], "config v2")

    def test_other(self):
        c = cl.parse_commit("Diario de avisos para el móvil (#3)")
        self.assertEqual((c["type"], c["text"], c["pr"]), ("other", "Diario de avisos para el móvil", 3))

    def test_levels(self):
        p = cl.parse_commit
        self.assertEqual(cl.level_of([p("docs: x"), p("chore: y")]), 0)
        self.assertEqual(cl.level_of([p("fix: x"), p("chore: y")]), cl.PATCH)
        self.assertEqual(cl.level_of([p("fix: x"), p("feat: y")]), cl.MINOR)
        self.assertEqual(cl.level_of([p("feat: y"), p("perf!: z")]), cl.MAJOR)
        self.assertEqual(cl.bump((1, 2, 3), cl.MAJOR), (2, 0, 0))
        self.assertEqual(cl.bump((1, 2, 3), cl.MINOR), (1, 3, 0))
        self.assertEqual(cl.bump((1, 2, 3), cl.PATCH), (1, 2, 4))

    def test_markdown(self):
        rel = {"version": "1.3.0", "changes": [
            cl.parse_commit("feat: rain delay (#4)"),
            cl.parse_commit("fix(ui): typo"),
            cl.parse_commit("feat!: drop v1 API"),
        ]}
        md = cl.markdown(rel, "o/r")
        self.assertIn("### Cambios importantes\n\n- drop v1 API", md)
        self.assertIn("- rain delay ([#4](https://github.com/o/r/pull/4))", md)
        self.assertIn("### Correcciones\n\n- **ui:** typo", md)
        self.assertLess(md.index("Cambios importantes"), md.index("Novedades"))
        self.assertIn("sin cambios visibles", cl.markdown({"changes": []}))


@unittest.skipUnless(shutil.which("git"), "git not installed")
class GitTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def git(self, *args):
        subprocess.check_call(("git",) + args, cwd=self.dir, stdout=subprocess.DEVNULL)

    def commit(self, msg):
        self.git("commit", "-q", "--allow-empty", "-m", msg)

    def test_versions_and_history(self):
        self.commit("Initial import")
        self.assertEqual(cl.next_version(self.dir, initial="0.1.0"), "0.1.0")
        self.git("tag", "v4.1.61")
        self.commit("Diario de avisos (#3)")
        self.git("tag", "v4.1.62")
        self.assertIsNone(cl.next_version(self.dir))
        self.commit("docs: readme")
        self.commit("ci: changelog")
        self.assertIsNone(cl.next_version(self.dir))
        self.commit("fix: wrong time (#5)")
        self.assertEqual(cl.next_version(self.dir), "4.1.63")
        self.commit("feat: changelog in the app (#6)")
        self.assertEqual(cl.next_version(self.dir), "4.2.0")

        h = cl.history("4.2.0", self.dir)
        self.assertEqual([r["version"] for r in h], ["4.2.0", "4.1.62", "4.1.61"])
        self.assertEqual([c["text"] for c in h[0]["changes"]], ["changelog in the app", "wrong time"])
        # Releases before the convention list every commit.
        self.assertEqual([c["text"] for c in h[1]["changes"]], ["Diario de avisos"])
        self.assertEqual(h[2]["changes"], [])

        self.git("tag", "v4.2.0")
        self.assertIsNone(cl.next_version(self.dir))
        self.assertEqual([r["version"] for r in cl.history("4.2.0", self.dir)], ["4.2.0", "4.1.62", "4.1.61"])
        self.commit("feat!: new config format")
        self.assertEqual(cl.next_version(self.dir), "5.0.0")


class ReadChangelogTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        releases = [{"version": v, "changes": []} for v in ("4.3.0", "4.2.1", "4.2.0", "4.1.62")]
        with open(os.path.join(self.dir, "changelog.json"), "w") as f:
            json.dump({"releases": releases}, f)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def versions(self, **kw):
        return [r["version"] for r in pu.read_changelog(self.dir, **kw)]

    def test_range(self):
        self.assertEqual(self.versions(), ["4.3.0", "4.2.1", "4.2.0", "4.1.62"])
        self.assertEqual(self.versions(since="4.1.62"), ["4.3.0", "4.2.1", "4.2.0"])
        self.assertEqual(self.versions(since="v4.2.0+2", until="4.2.1"), ["4.2.1"])
        self.assertEqual(self.versions(since="garbage"), ["4.3.0", "4.2.1", "4.2.0", "4.1.62"])

    def test_missing_file(self):
        os.remove(os.path.join(self.dir, "changelog.json"))
        self.assertEqual(pu.read_changelog(self.dir), [])


if __name__ == "__main__":
    unittest.main()
