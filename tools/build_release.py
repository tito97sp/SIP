#!/usr/bin/env python3
"""Builds the SIP release package that the mobile app installs offline.

    python3 tools/build_release.py --out dist

    python3 tools/build_release.py --out dist --version 4.2.0

Writes dist/sip-<version>.tar.gz: the tracked files of HEAD (git archive),
without development folders (SKIP), plus release.json and changelog.json (the
whole history, which the app shows after installing). The version is the
Semantic Version CI is releasing (tools/changelog.py next); without --version
it is the next one the commits deserve, or the last tag. Needs full git
history. Prints the version on stdout.
"""
import argparse
import io
import json
import os
import subprocess
import tarfile
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Not shipped to controllers. (Not export-ignore in .gitattributes: GitHub's
# source tarballs, used by CI checkouts without git, would lose them too.)
SKIP = (".github/", "tests/")


def git(*args):
    return subprocess.check_output(("git",) + args, cwd=ROOT).decode("utf-8").strip()


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import changelog  # noqa: E402


def version(requested=""):
    if requested:
        if not changelog.parse_version(requested):
            raise SystemExit("--version must be MAJOR.MINOR.PATCH")
        return changelog.fmt(changelog.parse_version(requested))
    ts = changelog.tags(ROOT)
    return changelog.next_version(ROOT) or (changelog.fmt(ts[-1][0]) if ts else "0.1.0")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    ap.add_argument("--version", default="")
    a = ap.parse_args()
    if git("rev-parse", "--is-shallow-repository") == "true":
        raise SystemExit("shallow clone: the version needs the full history (fetch-depth: 0)")
    v = version(a.version)
    revision = int(git("rev-list", "--count", "HEAD"))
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
            if m.name in ("pax_global_header", "release.json", "changelog.json") or m.name.startswith(SKIP):
                continue
            if m.issym() or m.islnk():
                raise SystemExit("links are not supported in packages: " + m.name)
            dst.addfile(m, src.extractfile(m) if m.isfile() else None)
        history = {"releases": changelog.history(v, ROOT)}
        for name, obj in (("release.json", release), ("changelog.json", history)):
            data = (json.dumps(obj, indent=1, ensure_ascii=False) + "\n").encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
            dst.addfile(info, io.BytesIO(data))
    print(v)


if __name__ == "__main__":
    main()
