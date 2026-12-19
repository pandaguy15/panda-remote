#!/usr/bin/env bash
# Produce a patched Panda Remote source tree from pinned upstream RustDesk.
#
#   client/scripts/apply.sh [WORK_DIR]        (default: client/work/rustdesk)
#
# Steps: clone upstream tag (if needed) -> verify commit -> reset to it ->
# `git am` client/patches/*.patch -> copy client/overlay/ -> derive icons from
# client/branding/logo.png. Re-running is safe: the tree is reset each time
# (build outputs in target/ and flutter/build/ are kept for speed).
set -euo pipefail
CLIENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="${1:-$CLIENT_DIR/work/rustdesk}"
# shellcheck source=/dev/null
. "$CLIENT_DIR/UPSTREAM"

if [[ ! -d "$WORK/.git" ]]; then
  echo "==> cloning $RUSTDESK_REPO@$RUSTDESK_TAG"
  git clone -q --depth 1 --branch "$RUSTDESK_TAG" --recurse-submodules --shallow-submodules \
    "$RUSTDESK_REPO" "$WORK"
fi
cd "$WORK"
git config user.name  >/dev/null || git config user.name  "Panda Remote Build"
git config user.email >/dev/null || git config user.email "build@panda-remote.invalid"

base="$(git rev-parse "$RUSTDESK_COMMIT^{commit}" 2>/dev/null || true)"
[[ "$base" == "$RUSTDESK_COMMIT" ]] || { echo "upstream commit $RUSTDESK_COMMIT not found in $WORK (tag moved?)" >&2; exit 1; }

echo "==> resetting tree to $RUSTDESK_TAG ($RUSTDESK_COMMIT)"
git am --abort >/dev/null 2>&1 || true
git checkout -q -B panda "$RUSTDESK_COMMIT"
git reset -q --hard "$RUSTDESK_COMMIT"
git clean -q -fdx -e target -e flutter/build -e flutter/.dart_tool -e .cargo
git submodule update -q --init --recursive

echo "==> applying patches"
shopt -s nullglob
for p in "$CLIENT_DIR"/patches/*.patch; do
  echo "    $(basename "$p")"
  git am -q --3way "$p"
done

echo "==> copying overlay"
cp -a "$CLIENT_DIR/overlay/." "$WORK/"
# AGPL-3.0 s.5(a): the patched tree says that, how and when it was modified.
cp "$CLIENT_DIR/../NOTICE" "$WORK/PANDA-NOTICE"

echo "==> generating icons from branding/logo.png"
python3 "$CLIENT_DIR/scripts/make-icons.py" "$CLIENT_DIR/branding/logo.png" "$WORK" >/dev/null

echo "==> done: $WORK ($(git rev-list --count "$RUSTDESK_COMMIT"..HEAD) Panda patches on $RUSTDESK_TAG)"
