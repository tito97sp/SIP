# -*- coding: utf-8 -*-
"""Tests for packages and clock setting sent by the mobile app."""
import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugins"))

import _phone_update as pu  # noqa: E402


def make_package(files, release=None):
    files = dict(files)
    if release is not False:
        files["release.json"] = json.dumps(release or {"version": "4.1.70", "revision": 1011})
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755 if name.endswith(".sh") else 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def upload(up, pkg, chunk=7):
    sha = hashlib.sha256(pkg).hexdigest()
    got = up.begin("4.1.70", len(pkg), sha)
    while got < len(pkg):
        got = up.chunk(got, base64.b64encode(pkg[got:got + chunk]).decode("ascii"))
    return up.verified_package()


class PackageTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        os.makedirs(os.path.join(self.root, "data"))
        for name, text in (("sip.py", "old"), ("data/sd.json", "{}"), ("keep.txt", "mine")):
            with open(os.path.join(self.root, name), "w") as f:
                f.write(text)
        os.chmod(os.path.join(self.root, "sip.py"), 0o754)  # e.g. an enabled plugin
        self.up = pu.Upload(self.root)

    def read(self, name):
        with open(os.path.join(self.root, name)) as f:
            return f.read()

    def test_upload_and_install(self):
        pkg = make_package({"sip.py": "new", "static/x.css": "css", "tools/a.sh": "#!",
                            "data/sd.json": "default", "data/dir.info": "info"})
        path = upload(self.up, pkg)
        rel = pu.install(path, self.root, current_version="4.1.60")
        self.assertEqual(rel["version"], "4.1.70")
        self.assertEqual(self.read("sip.py"), "new")
        self.assertEqual(self.read("static/x.css"), "css")
        self.assertEqual(self.read("data/sd.json"), "{}")  # user data untouched
        self.assertEqual(self.read("data/dir.info"), "info")  # missing defaults added
        self.assertEqual(self.read("keep.txt"), "mine")
        self.assertEqual(pu.read_release(self.root)["version"], "4.1.70")
        self.assertTrue(os.access(os.path.join(self.root, "tools/a.sh"), os.X_OK))
        self.assertEqual(os.stat(os.path.join(self.root, "sip.py")).st_mode & 0o777, 0o754)
        with tarfile.open(os.path.join(self.root, ".update", "backup-4.1.60.tar.gz")) as bk:
            self.assertEqual(bk.extractfile("sip.py").read(), b"old")

    def test_no_permission_installs_nothing(self):
        os.mkdir(os.path.join(self.root, "templates"))
        path = upload(self.up, make_package({"sip.py": "new", "templates/a.html": "new"}))
        real = os.access
        locked = os.path.join(self.root, "templates")
        with mock.patch.object(pu.os, "access", lambda p, m: p != locked and real(p, m)):
            with self.assertRaises(OSError) as e:
                pu.install(path, self.root)
        self.assertEqual(e.exception.filename, locked)
        self.assertEqual(self.read("sip.py"), "old")

    def test_resume_after_drop(self):
        pkg = make_package({"sip.py": "new"})
        sha = hashlib.sha256(pkg).hexdigest()
        self.up.begin("4.1.70", len(pkg), sha)
        self.up.chunk(0, base64.b64encode(pkg[:10]).decode("ascii"))
        self.assertEqual(self.up.begin("4.1.70", len(pkg), sha), 10)
        with self.assertRaises(pu.UpdateError) as e:
            self.up.chunk(0, base64.b64encode(pkg[:10]).decode("ascii"))
        self.assertEqual(e.exception.extra["received"], 10)
        self.up.chunk(10, base64.b64encode(pkg[10:]).decode("ascii"))
        self.up.verified_package()
        # A different package starts over.
        self.assertEqual(self.up.begin("4.1.71", 5, "a" * 64), 0)

    def test_checksum_mismatch(self):
        pkg = make_package({"sip.py": "new"})
        self.up.begin("4.1.70", len(pkg), "0" * 64)
        self.up.chunk(0, base64.b64encode(pkg).decode("ascii"))
        with self.assertRaises(pu.UpdateError):
            self.up.verified_package()
        self.assertEqual(self.up.received(), 0)

    def test_rejects_bad_begin(self):
        for args in (("", 10, "a" * 64), ("1", 0, "a" * 64), ("1", 10, "xyz")):
            with self.assertRaises(pu.UpdateError):
                self.up.begin(*args)

    def test_rejects_unsafe_packages(self):
        for files in ({"../evil.py": "x", "sip.py": ""}, {".git/config": "x", "sip.py": ""},
                      {"/etc/passwd": "x", "sip.py": ""}, {"other.py": "x"}):
            path = upload(self.up, make_package(files))
            with self.assertRaises(pu.UpdateError):
                pu.install(path, self.root)
        self.assertEqual(self.read("sip.py"), "old")
        self.assertEqual(self.read("data/sd.json"), "{}")

    def test_needs_release_json(self):
        path = upload(self.up, make_package({"sip.py": "new"}, release=False))
        with self.assertRaises(pu.UpdateError):
            pu.install(path, self.root)


class ClockTest(unittest.TestCase):
    def test_set_clock_commands(self):
        calls = []
        out = pu.set_clock(1766140000.7, run=lambda cmd: calls.append(cmd) or 0)
        self.assertTrue(out["ok"])
        self.assertIn("@1766140000", calls[0])
        self.assertIn("date", calls[0])

    def test_set_clock_failure(self):
        with self.assertRaises(pu.UpdateError):
            pu.set_clock(1766140000, run=lambda cmd: 1)

    def test_clock_info(self):
        info = pu.clock_info()
        self.assertGreater(info["utc"], 1.6e9)
        self.assertIsInstance(info["utc_offset"], int)


if __name__ == "__main__":
    unittest.main()
