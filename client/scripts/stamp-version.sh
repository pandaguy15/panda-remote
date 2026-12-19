#!/usr/bin/env bash
# Stamp the Panda Remote release into a patched tree's Flutter project, which is where
# the Windows exe version resource (Runner.rc FLUTTER_VERSION_*), the Linux bundle and
# the macOS CFBundleShortVersionString/CFBundleVersion get their numbers.
#
#   client/scripts/stamp-version.sh <tree> <version> [build-number]
#
#   version       1.2.3, v1.2.3, 1.2.3-rc.1 or 0.0.0-dev.abc1234 (the -suffix is dropped:
#                 file versions must be numeric)
#   build-number  defaults to $GITHUB_RUN_NUMBER, else 1
#
# Does NOT touch Cargo.toml: crate::VERSION stays upstream's 1.5.x because peers use
# it for protocol negotiation. The UI shows PANDA_VERSION (src/panda.rs) instead.
set -euo pipefail
TREE="$1"; V="${2#v}"; BUILD="${3:-${GITHUB_RUN_NUMBER:-1}}"
NUM="${V%%-*}"
[[ "$NUM" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "stamp-version: '$2' is not X.Y.Z[-suffix]" >&2; exit 1; }
[[ "$BUILD" =~ ^[0-9]+$ ]] || { echo "stamp-version: build number '$BUILD' is not numeric" >&2; exit 1; }
f="$TREE/flutter/pubspec.yaml"
grep -q '^version: ' "$f" || { echo "stamp-version: no version line in $f" >&2; exit 1; }
sed -i -E "s/^version: .*/version: $NUM+$BUILD/" "$f"
echo "==> stamped $f: version $NUM+$BUILD (Panda Remote $V)"
