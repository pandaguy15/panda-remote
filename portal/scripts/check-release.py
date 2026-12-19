#!/usr/bin/env python3
"""Verify a downloads tree before (or after) it goes live.

    python3 check-release.py DIR [--portal portal/index.html] [--require NAME ...]

DIR is either a portal downloads/ directory or a staged releases/VERSION/current/.
Checks:
  * manifest.json and SHA256SUMS.txt agree, and every listed file exists with that
    size and SHA-256 (and no unlisted binary sits next to them);
  * every /downloads/... link in the portal page points at a listed file
    (missing ones are reported; required names, --require, make it an error);
  * if DIR has releases/*/ sub-directories, each one is verified the same way.
Exit 0 = OK, 1 = problems (printed).
"""
import argparse
import hashlib
import json
import os
import re
import sys

BIN = (".exe", ".msi", ".dmg", ".pkg", ".tar.gz", ".deb", ".rpm", ".AppImage")


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def verify_dir(d, errors, label):
    try:
        m = json.load(open(os.path.join(d, "manifest.json")))
    except (OSError, ValueError) as e:
        errors.append(f"{label}: manifest.json unreadable ({e})")
        return None
    sums = {}
    try:
        for line in open(os.path.join(d, "SHA256SUMS.txt")):
            h, n = line.rstrip("\n").split("  ", 1)
            sums[n] = h
    except (OSError, ValueError) as e:
        errors.append(f"{label}: SHA256SUMS.txt unreadable ({e})")
    listed = {f["name"]: f for f in m.get("files", [])}
    if set(listed) != set(sums):
        errors.append(f"{label}: manifest and SHA256SUMS list different files: "
                      f"{sorted(set(listed) ^ set(sums))}")
    for n, f in listed.items():
        p = os.path.join(d, n)
        if not os.path.isfile(p):
            errors.append(f"{label}: {n} listed but missing")
            continue
        if os.path.getsize(p) != f["size"]:
            errors.append(f"{label}: {n} size {os.path.getsize(p)} != manifest {f['size']}")
        h = sha256(p)
        if h != f["sha256"] or sums.get(n, h) != h:
            errors.append(f"{label}: {n} SHA-256 mismatch")
    for n in os.listdir(d):
        if n.endswith(BIN) and n not in listed and os.path.isfile(os.path.join(d, n)):
            errors.append(f"{label}: {n} is not listed in the manifest")
    print(f"{label}: version {m.get('version')} — {len(listed)} files verified")
    return listed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--portal", default=os.path.join(os.path.dirname(__file__), "..", "index.html"))
    ap.add_argument("--require", nargs="*", default=[])
    a = ap.parse_args()
    errors, warnings = [], []
    listed = verify_dir(a.dir, errors, a.dir) or {}
    links = sorted(set(re.findall(r'href="/downloads/([^"#?]+)"', open(a.portal).read())))
    for n in links:
        if n in ("SHA256SUMS.txt", "manifest.json"):
            continue
        if n not in listed:
            (errors if n in a.require else warnings).append(f"portal links /downloads/{n} but the release does not contain it")
        else:
            print(f"  link ok: /downloads/{n}")
    for n in a.require:
        if n not in listed:
            errors.append(f"required file {n} missing")
    rel = os.path.join(a.dir, "releases")
    if os.path.isdir(rel):
        for v in sorted(os.listdir(rel)):
            vd = os.path.join(rel, v)
            if os.path.isdir(vd):
                verify_dir(vd, errors, f"releases/{v}")
                if os.path.isdir(os.path.join(vd, "current")):
                    verify_dir(os.path.join(vd, "current"), errors, f"releases/{v}/current")
    for w in warnings:
        print("WARN  " + w)
    for e in errors:
        print("ERROR " + e)
    print("check-release: " + ("OK" if not errors else f"{len(errors)} problem(s)"))
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
