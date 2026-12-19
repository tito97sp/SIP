#!/usr/bin/env python3
"""Versions and changelog from Conventional Commits and SemVer tags.

Commits follow Conventional Commits (https://www.conventionalcommits.org):

    feat: add a rain delay button        -> new minor version (1.2.0 -> 1.3.0)
    fix(ble): reconnect after a restart  -> new patch version (1.2.0 -> 1.2.1)
    perf: ...                            -> patch
    feat!: ... / BREAKING CHANGE: ...    -> new major version (1.2.0 -> 2.0.0)
    docs: / chore: / ci: / test: / refactor: / style: / build:
                                         -> no new version, not in the changelog

Versions are Semantic Versioning tags, vMAJOR.MINOR.PATCH. CI calls:

    python3 tools/changelog.py next                 # next version, or nothing
    python3 tools/changelog.py notes --version X    # Markdown for the release page
    python3 tools/changelog.py json --version X     # whole history, for the app

The same file lives in the SIP and SIP mobile app repositories.
"""
import argparse
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
COMMIT_RE = re.compile(r"^(?P<type>[a-zA-Z]+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?:\s*(?P<text>\S.*)$")
PR_RE = re.compile(r"\s*\(#(\d+)\)$")
BREAKING_RE = re.compile(r"^BREAKING[ -]CHANGE:\s*(.+)", re.M)

# Types users see in the changelog, in this order. The rest are internal.
SHOWN = ("feat", "fix", "perf")
PATCH, MINOR, MAJOR = 1, 2, 3


def git(*args, root=ROOT):
    out = subprocess.check_output(("git",) + args, cwd=root, stderr=subprocess.DEVNULL)
    return out.decode("utf-8", "replace").strip()


def parse_version(v):
    m = TAG_RE.match("v" + v.lstrip("vV"))
    return tuple(int(x) for x in m.groups()) if m else None


def fmt(v):
    return "%d.%d.%d" % v


def bump(v, level):
    major, minor, patch = v
    if level == MAJOR:
        return (major + 1, 0, 0)
    if level == MINOR:
        return (major, minor + 1, 0)
    if level == PATCH:
        return (major, minor, patch + 1)
    return v


def parse_commit(subject, body=""):
    """One commit -> {"type", "scope", "text", "pr", "breaking"}.
    Commits that do not follow the convention get type "other"."""
    pr = None
    m = PR_RE.search(subject)
    if m:
        pr = int(m.group(1))
        subject = subject[: m.start()]
    m = COMMIT_RE.match(subject.strip())
    if not m:
        return {"type": "other", "scope": "", "text": subject.strip(), "pr": pr, "breaking": False, "breaking_note": ""}
    b = BREAKING_RE.search(body or "")
    return {
        "type": m.group("type").lower(),
        "scope": (m.group("scope") or "").strip(),
        "text": m.group("text").strip(),
        "pr": pr,
        "breaking": bool(m.group("bang") or b),
        "breaking_note": b.group(1).strip() if b else "",
    }


def level_of(commits):
    level = 0
    for c in commits:
        if c["breaking"]:
            return MAJOR
        if c["type"] == "feat":
            level = max(level, MINOR)
        elif c["type"] in ("fix", "perf"):
            level = max(level, PATCH)
    return level


def tags(root=ROOT):
    """SemVer tags reachable from HEAD, oldest first: [(version, tag)]."""
    out = git("tag", "--merged", "HEAD", root=root)
    found = [(parse_version(t), t) for t in out.split()]
    return sorted((v, t) for v, t in found if v)


def commits(rev_range, root=ROOT):
    out = git("log", "--no-merges", "--format=%s%x1f%b%x1e", rev_range, root=root)
    result = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        subject, _, body = rec.partition("\x1f")
        result.append(parse_commit(subject, body))
    return result


def tag_date(tag, root=ROOT):
    return git("log", "-1", "--format=%cs", tag, root=root)


def entries(cs, legacy=False):
    """Commits users should read: feat/fix/perf, breaking ones, and on releases
    made before the convention was adopted (legacy) every commit."""
    shown = []
    for c in cs:
        if c["type"] in SHOWN or c["breaking"] or (legacy and c["type"] == "other"):
            shown.append(c)
    return shown


def history(version=None, root=ROOT):
    """Releases, newest first. With [version], commits after the last tag are
    listed as that version (the one CI is about to publish)."""
    ts = tags(root)
    releases = []
    for i, (v, t) in enumerate(ts):
        if i == 0:
            # Everything before the first tag is pre-history (for SIP, years of
            # upstream commits): no list for it.
            releases.append({"version": fmt(v), "date": tag_date(t, root), "changes": []})
            continue
        cs = commits("%s..%s" % (ts[i - 1][1], t), root)
        legacy = level_of(cs) == 0
        releases.append({"version": fmt(v), "date": tag_date(t, root), "changes": entries(cs, legacy)})
    if version and (not ts or parse_version(version) != ts[-1][0]):
        cs = commits("%s..HEAD" % ts[-1][1] if ts else "HEAD", root)
        releases.append({
            "version": fmt(parse_version(version)),
            "date": git("log", "-1", "--format=%cs", "HEAD", root=root),
            "changes": entries(cs),
        })
    releases.reverse()
    return releases


def next_version(root=ROOT, initial="0.1.0"):
    """Version the commits since the last tag deserve, or None."""
    ts = tags(root)
    if not ts:
        return initial
    cs = commits("%s..HEAD" % ts[-1][1], root)
    level = level_of(cs)
    return fmt(bump(ts[-1][0], level)) if level else None


TITLES = [
    ("breaking", "Cambios importantes"),
    ("feat", "Novedades"),
    ("fix", "Correcciones"),
    ("perf", "Mejoras de rendimiento"),
    ("other", "Otros cambios"),
]


def markdown(release, repo=""):
    lines = []
    for key, title in TITLES:
        if key == "breaking":
            items = [c for c in release["changes"] if c["breaking"]]
        else:
            items = [c for c in release["changes"] if c["type"] == key and not c["breaking"]]
        if not items:
            continue
        lines += ["### " + title, ""]
        for c in items:
            text = c["text"]
            if c.get("scope"):
                text = "**%s:** %s" % (c["scope"], text)
            if c.get("breaking_note"):
                text += " (%s)" % c["breaking_note"]
            if c.get("pr"):
                pr = "#%d" % c["pr"]
                text += " ([%s](https://github.com/%s/pull/%d))" % (pr, repo, c["pr"]) if repo else " (%s)" % pr
            lines.append("- " + text)
        lines.append("")
    return "\n".join(lines).strip() + "\n" if lines else "Mantenimiento interno, sin cambios visibles.\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["next", "notes", "json"])
    ap.add_argument("--version", default="", help="version being released")
    ap.add_argument("--initial", default="0.1.0", help="first version when there are no tags")
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""), help="owner/name for PR links")
    ap.add_argument("--out", default="", help="write to this file instead of stdout")
    a = ap.parse_args(argv)
    if a.version and not parse_version(a.version):
        ap.error("--version must be MAJOR.MINOR.PATCH")
    if git("rev-parse", "--is-shallow-repository") == "true":
        raise SystemExit("shallow clone: the changelog needs the full history (fetch-depth: 0)")

    if a.command == "next":
        text = (next_version(initial=a.initial) or "") + "\n"
    else:
        releases = history(a.version or None)
        if a.command == "json":
            text = json.dumps({"releases": releases}, indent=1, ensure_ascii=False) + "\n"
        else:
            want = fmt(parse_version(a.version)) if a.version else (releases[0]["version"] if releases else "")
            release = next((r for r in releases if r["version"] == want), None)
            if release is None:
                raise SystemExit("no release %s" % want)
            text = markdown(release, a.repo)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
