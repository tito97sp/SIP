# -*- coding: utf-8 -*-
"""Runs a copy of SIP and drives it over HTTP the way the mobile app does."""
import base64
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# What systemd answers for a program started from a desktop terminal.
FAKE_SYSTEMCTL = """#!/bin/sh
echo "$@" >> "%s"
case "$1" in
  status) echo "* user@1000.service - User Manager for UID 1000";;
  show) echo "MainPID=1";;
esac
"""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class RunningSipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "SIP")
        shutil.copytree(ROOT, self.root, ignore=shutil.ignore_patterns(
            ".git", ".update", "sessions", "__pycache__", "release.json", "*.json"))
        for name in ("mobile_app", "mobile_bridge", "plugin_manager"):
            os.chmod(os.path.join(self.root, "plugins", name + ".py"), 0o775)
        bin_dir = os.path.join(self.tmp, "bin")
        os.mkdir(bin_dir)
        self.calls = os.path.join(self.tmp, "systemctl.log")
        with open(os.path.join(bin_dir, "systemctl"), "w") as f:
            f.write(FAKE_SYSTEMCTL % self.calls)
        os.chmod(os.path.join(bin_dir, "systemctl"), 0o755)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.log = os.path.join(self.tmp, "sip.log")
        env = dict(os.environ, PATH=bin_dir + os.pathsep + os.environ.get("PATH", ""))
        with open(self.log, "wb") as out:
            self.sip = subprocess.Popen(
                [sys.executable, "-u", os.path.join(self.root, "sip.py"),
                 "--host", "127.0.0.1", "--port", str(self.port)],
                cwd=self.root, env=env, stdout=out, stderr=out)
        self.addCleanup(self.sip.wait)
        self.addCleanup(self.sip.kill)
        self.opener = urllib.request.build_opener(NoRedirect)
        self.wait_for(lambda: self.get("/api/v1/info"))

    def output(self):
        with open(self.log, "rb") as f:
            return f.read().decode("utf-8", "replace")

    def request(self, path, data=None, cookie=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), data=data)  # noqa: S310
        if cookie:
            req.add_header("Cookie", cookie)
        try:
            with self.opener.open(req, timeout=20) as r:
                return r.status, r.headers, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read().decode("utf-8", "replace")

    def get(self, path, data=None):
        status, _, body = self.request(path, data)
        self.assertEqual(status, 200, path + ": " + body[:300])
        return json.loads(body)

    def wait_for(self, fn, seconds=30):
        deadline = time.time() + seconds
        while True:
            try:
                return fn()
            except (OSError, AssertionError):
                if time.time() > deadline or self.sip.poll() is not None:
                    self.fail("SIP does not answer:\n" + self.output()[-3000:])
                time.sleep(0.3)

    def package(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=1) as tf:
            for d, dirs, files in os.walk(self.root):
                dirs[:] = [x for x in dirs if x not in ("data", "sessions", "__pycache__", "static", ".update")]
                for name in files:
                    p = os.path.join(d, name)
                    tf.add(p, arcname=os.path.relpath(p, self.root))
            data = json.dumps({"version": "9.9.9", "revision": 9999}).encode("utf-8")
            info = tarfile.TarInfo("release.json")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def test_update_from_the_phone(self):
        pkg = self.package()
        self.get("/api/v1/update/begin", json.dumps({
            "version": "9.9.9", "size": len(pkg),
            "sha256": hashlib.sha256(pkg).hexdigest()}).encode("ascii"))
        for i in range(0, len(pkg), 200000):
            self.get("/api/v1/update/chunk?offset=%d" % i, base64.b64encode(pkg[i:i + 200000]))
        self.assertTrue(self.get("/api/v1/update/apply", b"{}")["restarting"])
        # The files are already replaced and the old process still answers.
        self.get("/api/v1/info")
        self.assertEqual(self.request("/")[0], 200)

        def updated():
            self.assertEqual(self.get("/api/v1/info")["fwv"], "9.9.9")
        self.wait_for(updated)
        self.assertNotIn("Traceback", self.output())
        with open(self.calls) as f:
            self.assertNotIn("restart", f.read())  # not our service

        # A change from the phone reaches the web page.
        self.assertEqual(self.request("/cv?en=0")[0], 303)
        self.assertIn("let en = 0;", self.request("/")[2])

    def test_open_pages_notice_changes(self):
        page = self.request("/")[2]
        rev = self.get("/api/rev")["rev"]
        self.assertIn('let stateRev = "%s";' % rev, page)
        self.assertEqual(self.get("/api/rev")["rev"], rev)
        for change in ("/cv?en=0", "/cv?mm=1", "/cv?rd=5"):
            self.assertEqual(self.request(change)[0], 303)
            new = self.get("/api/rev")["rev"]
            self.assertNotEqual(new, rev, change)
            rev = new
        self.get("/api/v1/config", json.dumps({"options": {"name": "Finca"}}).encode("ascii"))
        self.assertNotEqual(self.get("/api/rev")["rev"], rev)
        self.request("/cv?en=1&pw=417684")
        self.assertNotIn("417684", self.output())
        with open(os.path.join(self.root, "data", "sd.json")) as f:
            self.assertNotIn("pw", json.load(f))
        self.assertNotIn("/api/rev", self.output())  # not in the access log

    def test_login(self):
        self.get("/api/v1/config", json.dumps({"options": {"upas": 1}}).encode("ascii"))
        status, headers, _ = self.request("/api/rev")
        self.assertEqual((status, headers["Location"].endswith("/login")), (303, True))
        status, headers, _ = self.request("/login", b"password=opendoor")
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"].split(";")[0]
        self.assertEqual(self.request("/", cookie=cookie)[0], 200)
        self.assertEqual(self.request("/", cookie=None)[0], 303)


if __name__ == "__main__":
    unittest.main()
