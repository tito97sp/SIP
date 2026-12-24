# -*- coding: utf-8 -*-
"""
Offline updates and clock setting driven by the mobile app.

Controllers in the field have no internet. The phone downloads a SIP release
package (sip-<version>.tar.gz, built by .github/workflows/release.yml) while it
has coverage, and uploads it in chunks when it connects to the controller over
the hotspot or Bluetooth. The package is verified (size + SHA-256), unpacked
over the installation and SIP restarts.

The package only holds tracked files, so user data (data/, sessions/, extra
plugins) is never touched. The files it replaces are saved first in
.update/backup-<old version>.tar.gz.

The phone also sets the Pi's clock (and the RTC, if there is one) when it
connects, because a Pi without internet has no NTP.
"""

from __future__ import print_function

import base64
import binascii
from calendar import timegm
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELEASE_FILE = u"release.json"
# History of releases written by the package (tools/build_release.py).
CHANGELOG_FILE = u"changelog.json"
MAX_PACKAGE_BYTES = 64 * 1024 * 1024
# Top-level names a package may never write.
PROTECTED = (u".git", u".update", u"python")
# User folders: a package may add missing default files there, never replace one.
USER_DIRS = (u"data", u"sessions")


class UpdateError(Exception):
    def __init__(self, message, status=400, **extra):
        Exception.__init__(self, message)
        self.status = status
        self.extra = extra


def read_release(root=ROOT):
    """Contents of release.json (written by a package install), or None."""
    try:
        with open(os.path.join(root, RELEASE_FILE), u"r") as f:
            j = json.load(f)
        return j if isinstance(j, dict) and j.get(u"version") else None
    except (IOError, OSError, ValueError):
        return None


def _version_key(v):
    """"v4.2.0+3" -> (4, 2, 0); None when it is not major.minor.patch."""
    m = re.match(r"^[vV]?(\d+)\.(\d+)\.(\d+)", u"{}".format(v or u"").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def read_changelog(root=ROOT, since=u"", until=u""):
    """Releases, newest first, newer than [since] and not newer than [until]
    (both optional). From the installed package's changelog.json, or from git
    on a git checkout."""
    releases = None
    try:
        with open(os.path.join(root, CHANGELOG_FILE), u"r") as f:
            releases = json.load(f).get(u"releases")
    except (IOError, OSError, ValueError, AttributeError):
        pass
    if not isinstance(releases, list):
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                u"sip_changelog", os.path.join(root, u"tools", u"changelog.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            releases = mod.history(None, root)
        except Exception:
            releases = []
    lo, hi = _version_key(since), _version_key(until)
    out = []
    for r in releases:
        k = _version_key(r.get(u"version")) if isinstance(r, dict) else None
        if k is None or (lo and k <= lo) or (hi and k > hi):
            continue
        out.append(r)
    return out


def _is_hex_sha256(s):
    if len(s) != 64:
        return False
    try:
        int(s, 16)
        return True
    except ValueError:
        return False


class Upload(object):
    """One package upload, resumable while the phone sends the same SHA-256."""

    def __init__(self, root=ROOT):
        self.root = root
        self.dir = os.path.join(root, u".update")
        self.path = os.path.join(self.dir, u"package.tar.gz")
        self.meta_path = os.path.join(self.dir, u"package.json")
        self.lock = threading.RLock()

    def _meta(self):
        try:
            with open(self.meta_path, u"r") as f:
                return json.load(f)
        except (IOError, OSError, ValueError):
            return None

    def received(self):
        try:
            return os.path.getsize(self.path)
        except OSError:
            return 0

    def begin(self, version, size, sha256):
        version = u"{}".format(version or u"").strip()
        sha256 = u"{}".format(sha256 or u"").strip().lower()
        if not version:
            raise UpdateError(u"version required")
        if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_PACKAGE_BYTES:
            raise UpdateError(u"invalid size")
        if not _is_hex_sha256(sha256):
            raise UpdateError(u"sha256 must be 64 hex digits")
        with self.lock:
            meta = self._meta()
            if (meta and meta.get(u"sha256") == sha256 and meta.get(u"size") == size
                    and self.received() <= size):
                return self.received()  # resume an interrupted upload
            if os.path.isdir(self.dir):
                for name in (self.path, self.meta_path):
                    if os.path.exists(name):
                        os.remove(name)
            else:
                os.makedirs(self.dir)
            open(self.path, u"wb").close()
            with open(self.meta_path, u"w") as f:
                json.dump({u"version": version, u"size": size, u"sha256": sha256}, f)
            return 0

    def chunk(self, offset, data_b64):
        with self.lock:
            meta = self._meta()
            if not meta:
                raise UpdateError(u"no upload in progress", 409)
            got = self.received()
            if offset != got:
                raise UpdateError(u"offset mismatch", 409, received=got)
            try:
                data = base64.b64decode(data_b64.strip().encode(u"ascii"))
            except (binascii.Error, ValueError, UnicodeError):
                raise UpdateError(u"invalid base64")
            if got + len(data) > meta[u"size"]:
                raise UpdateError(u"more data than announced")
            with open(self.path, u"ab") as f:
                f.write(data)
            return got + len(data)

    def verified_package(self):
        """Path of the complete, checksum-verified package."""
        with self.lock:
            meta = self._meta()
            if not meta:
                raise UpdateError(u"no upload in progress", 409)
            if self.received() != meta[u"size"]:
                raise UpdateError(u"upload incomplete", 409, received=self.received())
            h = hashlib.sha256()
            with open(self.path, u"rb") as f:
                for block in iter(lambda: f.read(65536), b""):
                    h.update(block)
            if h.hexdigest() != meta[u"sha256"]:
                self.discard()
                raise UpdateError(u"checksum mismatch: upload discarded")
            return self.path

    def discard(self):
        with self.lock:
            for name in (self.path, self.meta_path):
                if os.path.exists(name):
                    os.remove(name)


def _safe_members(tf):
    """Validated regular files and directories of the package."""
    files = []
    for m in tf.getmembers():
        name = m.name
        while name.startswith(u"./"):
            name = name[2:]
        if not name or name == u".":
            continue
        parts = name.split(u"/")
        if name.startswith(u"/") or u".." in parts or u"\\" in name:
            raise UpdateError(u"unsafe path in package: " + m.name)
        if parts[0] in PROTECTED:
            raise UpdateError(u"package may not write " + parts[0])
        if m.isdir():
            continue
        if not m.isfile():
            raise UpdateError(u"unsupported entry in package: " + m.name)
        files.append((name, m))
    return files


def install(package_path, root=ROOT, current_version=u""):
    """Unpacks a verified package over the installation.
    Returns the new release.json contents."""
    try:
        tf = tarfile.open(package_path, u"r:gz")
    except (tarfile.TarError, IOError, OSError) as e:
        raise UpdateError(u"not a SIP package: {}".format(e))
    with tf:
        files = [(n, m) for n, m in _safe_members(tf)
                 if n.split(u"/")[0] not in USER_DIRS
                 or not os.path.exists(os.path.join(root, *n.split(u"/")))]
        names = set(n for n, _ in files)
        if u"sip.py" not in names or RELEASE_FILE not in names:
            raise UpdateError(u"not a SIP package (sip.py or release.json missing)")
        try:
            release = json.loads(tf.extractfile(dict(files)[RELEASE_FILE]).read().decode(u"utf-8"))
        except ValueError:
            raise UpdateError(u"invalid release.json in package")
        if not isinstance(release, dict) or not release.get(u"version"):
            raise UpdateError(u"invalid release.json in package")

        # All or nothing: never leave half of the new version in place.
        for name, _ in files:
            d = os.path.dirname(os.path.join(root, *name.split(u"/")))
            while not os.path.isdir(d):
                d = os.path.dirname(d)
            if not os.access(d, os.W_OK | os.X_OK):
                raise OSError(errno.EACCES, u"Permission denied", d)

        # Back up what will be replaced, so a broken release can be undone by hand.
        upd = os.path.join(root, u".update")
        if not os.path.isdir(upd):
            os.makedirs(upd)
        backup = os.path.join(upd, u"backup-{}.tar.gz".format(
            (current_version or u"previous").replace(u"/", u"_")))
        with tarfile.open(backup, u"w:gz") as bk:
            for name, _ in files:
                p = os.path.join(root, name)
                if os.path.isfile(p):
                    bk.add(p, arcname=name)

        # Write each file next to its target, then swap it in.
        for name, m in files:
            target = os.path.join(root, *name.split(u"/"))
            d = os.path.dirname(target)
            if not os.path.isdir(d):
                os.makedirs(d)
            tmp = target + u".sipnew"
            src = tf.extractfile(m)
            with open(tmp, u"wb") as out:
                shutil.copyfileobj(src, out)
            # Keep the mode of a file that is already there: SIP enables a
            # plugin with its group execute bit (Plugin Manager).
            mode = os.stat(target).st_mode & 0o7777 if os.path.exists(target) else (m.mode & 0o777 or 0o644)
            os.chmod(tmp, mode)
            _replace(tmp, target)
    try:
        os.remove(package_path)
    except OSError:
        pass
    return release


def _replace(src, dst):
    try:
        os.replace(src, dst)  # atomic on POSIX
    except AttributeError:  # Python 2
        if os.name == u"nt" and os.path.exists(dst):
            os.remove(dst)
        os.rename(src, dst)


##################
## System clock ##


def _priv(cmd):
    """Runs as root already (SIP's service), or through passwordless sudo."""
    if hasattr(os, u"geteuid") and os.geteuid() != 0:
        return [u"sudo", u"-n"] + cmd
    return cmd


def set_clock(utc_seconds, run=subprocess.call):
    """Sets the system clock to the given UTC time and, if there is a hardware
    clock (RTC), writes it too. Returns {"ok", "rtc"}."""
    t = int(utc_seconds)
    if run(_priv([u"date", u"-u", u"-s", u"@{}".format(t)])) != 0:
        raise UpdateError(u"could not set the clock (SIP needs to run as root)", 500)
    rtc = False
    if os.path.exists(u"/dev/rtc") or os.path.exists(u"/dev/rtc0"):
        rtc = run(_priv([u"hwclock", u"-w"])) == 0
    return {u"ok": True, u"rtc": rtc}


def clock_info():
    now = time.time()
    return {
        u"utc": int(now),
        # Seconds to add to UTC to get the controller's local time.
        u"utc_offset": timegm(time.localtime(now)) - int(now),
        u"rtc": os.path.exists(u"/dev/rtc") or os.path.exists(u"/dev/rtc0"),
    }
