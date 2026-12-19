#!/usr/bin/env bash
# panda-brand unit tests, inside the panda-brand image (Pillow, defusedxml, rsvg-convert).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
IMG="panda-remote-brand:${BRAND_IMAGE_TAG:-1}"
docker image inspect "$IMG" >/dev/null 2>&1 || docker build -q -t "$IMG" "$REPO/server/brand" >/dev/null
exec docker run --rm --network none -v "$REPO:/repo:ro" -w /repo/server "$IMG" \
  python3 -B -W ignore::ResourceWarning tests/brand_image_test.py "$@"
