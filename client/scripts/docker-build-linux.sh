#!/usr/bin/env bash
# Build the Panda Remote Linux client inside the builder image (no host deps).
#
#   docker build -t panda-remote-builder:1.5.5 -f client/docker/Dockerfile.linux <ctx>
#       (ctx = client/docker + vcpkg-manifest/, see client/docker/README.md)
#   PANDA_EDITION=support client/scripts/docker-build-linux.sh
#
# Build values come from the environment or client/panda.env (git-ignored).
# Output: dist/panda-remote-<edition>-<version>-linux-x86_64.tar.gz
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMAGE="${BUILDER_IMAGE:-panda-remote-builder:1.5.5}"
# Values already set in the environment win over client/panda.env.
_keep="$(for v in PANDA_EDITION PANDA_RENDEZVOUS_SERVER PANDA_RS_PUB_KEY PANDA_API_SERVER PANDA_VERSION; do
  if [[ -n "${!v:-}" ]]; then printf '%s=%q\n' "$v" "${!v}"; fi; done)"
if [[ -f "$REPO/client/panda.env" ]]; then set -a; . "$REPO/client/panda.env"; set +a; fi
eval "$_keep"
: "${PANDA_EDITION:=support}"
: "${PANDA_VERSION:=$(git -C "$REPO" describe --tags --always 2>/dev/null || echo 0.0.0-dev)}"
PANDA_VERSION="${PANDA_VERSION#v}"
[[ "$PANDA_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+ ]] || PANDA_VERSION="0.0.0-dev.$PANDA_VERSION"
: "${CARGO_FEATURES:=flutter,unix-file-copy-paste}"
export PANDA_EDITION PANDA_VERSION
"$REPO/client/scripts/check-build-env.sh"

# Runs as root (the Flutter SDK in the image writes to its own cache); outputs
# are chowned back to the calling user at the end.
docker run --rm -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
  -e CARGO_TARGET_DIR=/repo/client/work/rustdesk/target \
  -e PANDA_EDITION -e PANDA_RENDEZVOUS_SERVER -e PANDA_RS_PUB_KEY -e PANDA_API_SERVER -e PANDA_VERSION \
  -e CARGO_FEATURES="$CARGO_FEATURES" \
  -v "$REPO:/repo" -v panda-remote-cargo-registry:/opt/cargo/registry \
  "$IMAGE" bash -euo pipefail -c '
    trap "chown -R \$HOST_UID:\$HOST_GID /repo/client/work /repo/dist 2>/dev/null || true" EXIT
    git config --global --add safe.directory "*"
    python3 -c "import PIL" 2>/dev/null || pip3 install -q pillow
    /repo/client/scripts/apply.sh /repo/client/work/rustdesk
    /repo/client/scripts/build-steps.sh linux /repo/client/work/rustdesk /repo/dist
  '
