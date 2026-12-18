#!/usr/bin/env python3
"""Write SHA256SUMS.txt and manifest.json for a downloads directory.

    python3 make-manifest.py <downloads-dir> <version>

Run by CI right before publishing (and safe to run on the server by hand).
Lists every regular file except the manifest/sums themselves.
"""
import datetime
import hashlib
import json
import os
import sys

d, version = sys.argv[1], sys.argv[2]
skip = {"manifest.json", "SHA256SUMS.txt", ".gitkeep"}


def os_of(name):
    n = name.lower()
    if n.endswith((".exe", ".msi")):
        return "windows"
    if n.endswith((".dmg", ".pkg")):
        return "mac"
    if "linux" in n or n.endswith((".deb", ".rpm", ".appimage", ".tar.gz")):
        return "linux"
    return "other"


files = []
for name in sorted(os.listdir(d)):
    path = os.path.join(d, name)
    if name in skip or name.startswith(".") or not os.path.isfile(path):
        continue
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    files.append({"name": name, "os": os_of(name), "size": os.path.getsize(path), "sha256": h.hexdigest()})

with open(os.path.join(d, "SHA256SUMS.txt"), "w") as f:
    for x in files:
        f.write(f"{x['sha256']}  {x['name']}\n")
with open(os.path.join(d, "manifest.json"), "w") as f:
    json.dump({
        "product": "Panda Remote",
        "version": version,
        "published": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "files": files,
    }, f, indent=2)
print(f"{len(files)} files hashed in {d}")
