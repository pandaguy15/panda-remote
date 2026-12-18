#!/usr/bin/env bash
# Verify the panda-audit hash chain (tamper evidence). Exit 0 = intact.
# Each JSONL line stores prev + chain = sha256(prev + canonical(event)).
# Note: archived months must be verified in order; the first line of the oldest
# remaining file starts from whatever chain value its predecessor ended with.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
python3 - "$@" <<'PY'
import glob, hashlib, json, sys
files = sorted(glob.glob("data/audit/events-*.jsonl"))
prev = None; n = 0
for path in files:
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            rec = json.loads(line)
            if prev is not None and rec["prev"] != prev:
                sys.exit(f"BROKEN: {path}:{i} prev does not match previous chain (line removed/reordered?)")
            ev = json.dumps(rec["event"], sort_keys=True, separators=(",", ":"))
            if hashlib.sha256((rec["prev"] + ev).encode()).hexdigest() != rec["chain"]:
                sys.exit(f"BROKEN: {path}:{i} content was modified")
            prev = rec["chain"]; n += 1
print(f"OK: {n} events in {len(files)} file(s), chain head {prev}")
PY
