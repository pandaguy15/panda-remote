#!/usr/bin/env bash
# One command to change the Panda Remote CLIENT program's logo (all editions):
#
#   client/scripts/set-client-logo.sh ~/new-logo.png ["why, for the release notes"]
#
# PNG, SVG or ICO; square, 1024x1024 best. Writes client/branding/logo.png, regenerates
# every icon into client/branding/preview/ (contact-sheet.png to check) and records a
# pending client release in docs/PENDING-CLIENT-RELEASE.md. It does NOT build, tag or
# publish anything: the icons are compiled into the next client release, which Seth
# approves (docs/branding.md). The PORTAL logo is separate: /_admin/brand/.
#
# Needs Python 3 with Pillow (and rsvg-convert for SVG); without them it runs inside
# the panda-remote-brand Docker image (built from server/brand/Dockerfile if missing).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
SRC="${1:-}"
[[ -n "$SRC" && -f "$SRC" ]] || { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
SRC="$(cd "$(dirname "$SRC")" && pwd)/$(basename "$SRC")"
shift

if python3 -c "import PIL" 2>/dev/null && { [[ "$SRC" != *.svg ]] || command -v rsvg-convert >/dev/null; }; then
  exec python3 "$HERE/set_client_logo.py" "$SRC" "$@"
fi
command -v docker >/dev/null || { echo "set-client-logo: needs Python Pillow (pip install pillow) or Docker" >&2; exit 1; }
IMG="panda-remote-brand:${BRAND_IMAGE_TAG:-1}"
docker image inspect "$IMG" >/dev/null 2>&1 || docker build -q -t "$IMG" "$REPO/server/brand" >/dev/null
exec docker run --rm --network none -u "$(id -u):$(id -g)" -v "$REPO:/repo" -v "$SRC:/in/$(basename "$SRC"):ro" \
  -w /repo "$IMG" python3 -B /repo/client/scripts/set_client_logo.py "/in/$(basename "$SRC")" "$@"
