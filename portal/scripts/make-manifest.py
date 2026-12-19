#!/usr/bin/env python3
"""Write SHA256SUMS.txt and manifest.json for a downloads directory.

    python3 make-manifest.py <downloads-dir> <version>

Lists every regular file in that directory (not sub-directories) except the
manifest/sums themselves. Also importable: write_manifest(dir, version).
"""
import datetime
import hashlib
import json
import os
import sys

SKIP = {"manifest.json", "SHA256SUMS.txt", ".gitkeep"}


def os_of(name):
    n = name.lower()
    if n.endswith((".exe", ".msi")):
        return "windows"
    if n.endswith((".dmg", ".pkg")):
        return "mac"
    if "linux" in n or n.endswith((".deb", ".rpm", ".appimage", ".tar.gz")):
        return "linux"
    return "other"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_manifest(d, version, extra=None):
    files = []
    for name in sorted(os.listdir(d)):
        path = os.path.join(d, name)
        if name in SKIP or name.startswith(".") or not os.path.isfile(path):
            continue
        files.append({"name": name, "os": os_of(name), "size": os.path.getsize(path), "sha256": sha256(path)})
    with open(os.path.join(d, "SHA256SUMS.txt"), "w") as f:
        for x in files:
            f.write(f"{x['sha256']}  {x['name']}\n")
    with open(os.path.join(d, "manifest.json"), "w") as f:
        json.dump({
            "product": "Panda Remote",
            "version": version,
            "published": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "files": files,
            **(extra or {}),
        }, f, indent=2)
    return files


if __name__ == "__main__":
    n = write_manifest(sys.argv[1], sys.argv[2])
    print(f"{len(n)} files hashed in {sys.argv[1]}")
