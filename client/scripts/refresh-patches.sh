#!/usr/bin/env bash
# Maintainer tool: export the work tree's Panda commits back into client/patches
# and copy edited overlay files back into client/overlay.
#
#   1. client/scripts/apply.sh                     # fresh patched tree
#   2. edit upstream files in client/work/rustdesk, `git commit` there
#      (one commit per logical patch; edit overlay files in place too)
#   3. client/scripts/refresh-patches.sh           # regenerate patches
set -euo pipefail
CLIENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="${1:-$CLIENT_DIR/work/rustdesk}"
. "$CLIENT_DIR/UPSTREAM"
cd "$WORK"
rm -f "$CLIENT_DIR"/patches/*.patch
git format-patch -q --no-signature --zero-commit --no-numbered --no-stat -N \
  -o "$CLIENT_DIR/patches" "$RUSTDESK_COMMIT"..HEAD
# Overlay: copy back every file the overlay owns.
( cd "$CLIENT_DIR/overlay" && find . -type f ) | while read -r f; do
  cp -a "$WORK/$f" "$CLIENT_DIR/overlay/$f"
done
ls -1 "$CLIENT_DIR/patches"
