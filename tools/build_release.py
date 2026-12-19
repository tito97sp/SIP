#!/usr/bin/env python3
"""Builds the SIP release package that the mobile app installs offline.

    python3 tools/build_release.py --out dist

Writes dist/sip-<version>.tar.gz: the tracked files of HEAD (git archive),
without development folders (SKIP), plus release.json. The version follows
SIP's own scheme, major.minor.(commit count - old_count) from gv.py, so git
installs and package installs compare the same way. Needs full git history.
Prints the version on stdout.
"""
import argparse
import io
import json
import os
import re
import subprocess
import tarfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Not shipped to controllers. (Not export-ignore in .gitattributes: GitHub's
# source tarballs, used by CI checkouts without git, would lose them too.)
SKIP = (".github/", "tests/")


def git(*args):
    return subprocess.check_output(("git",) + args, cwd=ROOT).decode("utf-8").strip()


def version():
    src = open(os.path.join(ROOT, "gv.py"), encoding="utf-8").read()

    def num(name):
        return int(re.search(r"^%s\s*=\s*(\d+)" % name, src, re.M).group(1))
    revision = int(git("rev-list", "--count", "HEAD"))
    v = "%d.%d.%d" % (num("major_ver"), num("minor_ver"), revision - num("old_count"))
    return v, revision


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    a = ap.parse_args()
    if git("rev-parse", "--is-shallow-repository") == "true":
        raise SystemExit("shallow clone: the version needs the full history (fetch-depth: 0)")
    v, revision = version()
    release = {
        "version": v,
        "revision": revision,
        "date": git("log", "-1", "--format=%cd", "--date=short"),
        "commit": git("rev-parse", "HEAD"),
    }
    archive = subprocess.check_output(["git", "archive", "--format=tar", "HEAD"], cwd=ROOT)
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, "sip-%s.tar.gz" % v)
    with tarfile.open(fileobj=io.BytesIO(archive)) as src, tarfile.open(path, "w:gz") as dst:
        for m in src.getmembers():
            if m.name in ("pax_global_header", "release.json") or m.name.startswith(SKIP):
                continue
            if m.issym() or m.islnk():
                raise SystemExit("links are not supported in packages: " + m.name)
            dst.addfile(m, src.extractfile(m) if m.isfile() else None)
        data = (json.dumps(release, indent=2) + "\n").encode("utf-8")
        info = tarfile.TarInfo("release.json")
        info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
        dst.addfile(info, io.BytesIO(data))
    print(v)


if __name__ == "__main__":
    main()
