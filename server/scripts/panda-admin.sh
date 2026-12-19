#!/usr/bin/env bash
# Manage Panda Remote Service (unattended) sites, enrollment tokens, devices and technicians,
# and the download portal's branding.
#   sudo server/scripts/panda-admin.sh --help
#   sudo server/scripts/panda-admin.sh site add acme-isd --type school --display "Acme ISD"
#   sudo server/scripts/panda-admin.sh device revoke 123456789
#   sudo server/scripts/panda-admin.sh branding set-logo ~/new-logo.png      (PNG, SVG or ICO)
#   sudo server/scripts/panda-admin.sh branding set-favicon ~/favicon.svg
#   sudo server/scripts/panda-admin.sh branding reset [--logo|--favicon]
#   sudo server/scripts/panda-admin.sh branding show | history
# Every action is written to the hash-chained audit log with the operator's login name.
set -euo pipefail
cd "$(dirname "$0")/.."
OPERATOR="${SUDO_USER:-$(id -un)}"

if [[ "${1:-}" == "branding" ]]; then
  shift
  cmd="${1:-}"
  case "$cmd" in
    set-logo|set-favicon)
      file="${2:-}"
      [[ -n "$file" && -f "$file" && -r "$file" ]] || { echo "usage: panda-admin.sh branding $cmd FILE   (PNG, SVG or ICO)" >&2; exit 2; }
      exec docker compose exec -T -e PANDA_OPERATOR="$OPERATOR" brand \
        python3 /app/brand.py "$cmd" --by "$OPERATOR" --name "$(basename -- "$file")" <"$file";;
    reset)
      shift
      exec docker compose exec -T -e PANDA_OPERATOR="$OPERATOR" brand python3 /app/brand.py reset --by "$OPERATOR" "$@";;
    show|history)
      exec docker compose exec -T brand python3 /app/brand.py "$cmd";;
    *)
      echo "usage: panda-admin.sh branding set-logo FILE | set-favicon FILE | reset [--logo|--favicon] | show | history" >&2
      exit 2;;
  esac
fi
exec docker compose exec -T -e PANDA_OPERATOR="$OPERATOR" audit python3 /app/panda_admin.py "$@"
