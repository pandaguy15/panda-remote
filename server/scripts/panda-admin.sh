#!/usr/bin/env bash
# Manage Panda Remote Service (unattended) sites, enrollment tokens, devices and technicians.
#   sudo server/scripts/panda-admin.sh --help
#   sudo server/scripts/panda-admin.sh site add acme-isd --type school --display "Acme ISD"
#   sudo server/scripts/panda-admin.sh device revoke 123456789
# Every action is written to the hash-chained audit log with the operator's login name.
set -euo pipefail
cd "$(dirname "$0")/.."
OPERATOR="${SUDO_USER:-$(id -un)}"
exec docker compose exec -T -e PANDA_OPERATOR="$OPERATOR" audit python3 /app/panda_admin.py "$@"
