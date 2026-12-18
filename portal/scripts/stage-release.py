#!/usr/bin/env python3
"""Lay out one client release the way the portal server keeps it.

    python3 stage-release.py ARTIFACTS_DIR VERSION OUT_DIR

ARTIFACTS_DIR  every file CI produced (searched recursively), e.g. PandaRemoteSupport.exe
               and PandaRemoteSupport-1.2.3-windows-x64.exe
OUT_DIR        gets:
  releases/VERSION/              all files + manifest.json + SHA256SUMS.txt
  releases/VERSION/current/      the stable-name files (no version in the name), hard-linked,
                                 with their own manifest.json + SHA256SUMS.txt: exactly what
                                 the portal serves at /downloads/ while VERSION is live.
CI uploads releases/VERSION/ to downloads/releases/, then current/ to downloads/
(manifest last). server/scripts/portal-release.sh promotes/rolls back from the same tree.
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from importlib import import_module  # noqa: E402

mm = import_module("make-manifest")


def main(src, version, out):
    rel = os.path.join(out, "releases", version)
    cur = os.path.join(rel, "current")
    if os.path.exists(rel):
        sys.exit(f"stage-release: {rel} already exists")
    os.makedirs(cur)
    seen = set()
    for root, _dirs, names in os.walk(src):
        for n in sorted(names):
            if n in mm.SKIP or n.startswith("."):
                continue
            if n in seen:
                sys.exit(f"stage-release: duplicate artifact name {n}")
            seen.add(n)
            shutil.copy2(os.path.join(root, n), os.path.join(rel, n))
    stable = sorted(n for n in seen if version not in n)
    if not stable:
        sys.exit("stage-release: no stable-name files (e.g. PandaRemoteSupport.exe) among the artifacts")
    for n in stable:
        os.link(os.path.join(rel, n), os.path.join(cur, n))
    mm.write_manifest(rel, version)
    mm.write_manifest(cur, version)
    print(f"staged {version}: {len(seen)} files, {len(stable)} served at /downloads/: {', '.join(stable)}")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
