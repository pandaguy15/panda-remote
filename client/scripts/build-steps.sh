#!/usr/bin/env bash
# Shared build steps for a patched tree (used by docker-build-linux.sh and CI).
#
#   build-steps.sh bridge  <tree>          generate flutter_rust_bridge glue
#   build-steps.sh linux   <tree> <dist>   bridge + cargo + flutter + tarball
#
# Expects: rust toolchain, VCPKG_ROOT with deps installed, `flutter` on PATH,
# FLUTTER_BRIDGE (path to the Flutter SDK used for codegen, default: flutter),
# and the PANDA_* build values in the environment.
set -euo pipefail
STEP="$1"; TREE="$2"; DIST="${3:-dist}"
# Resolve paths BEFORE cd-ing into the tree: CI calls this with relative paths
# (client/scripts/build-steps.sh linux "$WORK" out) and expects out/ at the repo root.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "$DIST"; DIST="$(cd "$DIST" && pwd)"
cd "$TREE"

bridge() {
  local fl="${FLUTTER_BRIDGE:-/opt/flutter-bridge/bin/flutter}"
  [[ -x "$fl" ]] || fl="$(command -v flutter)"
  echo "==> flutter_rust_bridge codegen (flutter: $fl)"
  cp flutter/pubspec.yaml /tmp/pubspec.yaml.bak; cp flutter/pubspec.lock /tmp/pubspec.lock.bak
  # Same pinning upstream's bridge job does for its 3.22.3 codegen SDK.
  sed -i -e 's/extended_text: 14.0.0/extended_text: 13.0.0/g' flutter/pubspec.yaml
  git apply .github/patches/flutter_3.22_bridge_pubspec.lock.diff
  (cd flutter && "$SCRIPT_DIR/retry.sh" 4 30 "$fl" pub get --enforce-lockfile >/dev/null)
  PATH="$(dirname "$fl"):$PATH" flutter_rust_bridge_codegen \
    --rust-input ./src/flutter_ffi.rs \
    --dart-output ./flutter/lib/generated_bridge.dart \
    --c-output ./flutter/macos/Runner/bridge_generated.h
  cp ./flutter/macos/Runner/bridge_generated.h ./flutter/ios/Runner/bridge_generated.h
  cp /tmp/pubspec.yaml.bak flutter/pubspec.yaml; cp /tmp/pubspec.lock.bak flutter/pubspec.lock
  # ffigen workaround from upstream build.py
  sed -i "s/ffi.NativeFunction<ffi.Bool Function(DartPort/ffi.NativeFunction<ffi.Uint8 Function(DartPort/g" flutter/lib/generated_bridge.dart
}

patch_flutter_sdk() {
  local root; root="$(dirname "$(dirname "$(readlink -f "$(command -v flutter)")")")"
  local diff=.github/patches/flutter_3.24.4_dropdown_menu_enableFilter.diff
  if [[ -f "$diff" ]] && git -C "$root" apply --check "$PWD/$diff" 2>/dev/null; then
    git -C "$root" apply "$PWD/$diff" && echo "==> patched Flutter SDK (dropdown filter)"
  fi
}

linux() {
  if [[ "${SKIP_BRIDGE:-0}" == "1" && -f flutter/lib/generated_bridge.dart ]]; then
    echo "==> using pre-generated bridge"
  else
    bridge
  fi
  "$SCRIPT_DIR/stamp-version.sh" . "${PANDA_VERSION:-0.0.0}"
  echo "==> cargo build ($CARGO_FEATURES) edition=$PANDA_EDITION version=$PANDA_VERSION"
  "$SCRIPT_DIR/retry.sh" 4 30 cargo fetch --locked
  cargo build --locked --lib --release --features "${CARGO_FEATURES:-flutter}"
  patch_flutter_sdk
  echo "==> flutter build linux"
  (cd flutter && "$SCRIPT_DIR/retry.sh" 4 30 flutter pub get --enforce-lockfile >/dev/null && flutter build linux --release)
  local bundle=flutter/build/linux/x64/release/bundle
  strip "$bundle/lib/librustdesk.so" || true
  local name="panda-remote-${PANDA_EDITION}-${PANDA_VERSION}-linux-x86_64"
  mkdir -p "$DIST"
  rm -rf "/tmp/$name"; cp -a "$bundle" "/tmp/$name"
  tar -C /tmp -czf "$DIST/$name.tar.gz" "$name"
  echo "==> $DIST/$name.tar.gz"
}

case "$STEP" in
  bridge) bridge ;;
  linux) linux ;;
  *) echo "unknown step $STEP" >&2; exit 1 ;;
esac
