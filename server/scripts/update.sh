#!/usr/bin/env bash
# Update the server stack from GitHub to a released version (fetch + deploy.sh).
#
#   sudo server/scripts/update.sh            newest v* tag on GitHub
#   sudo server/scripts/update.sh v1.0.1     a specific tag / branch / commit
#
# deploy.sh does the rest: static checks, active-session check, encrypted pre-deploy
# backup + snapshot, staged restart, healthcheck + connection smoke test, automatic
# rollback on failure. Pass deploy options after the ref (e.g. --wait 30, --security).
# Undo a good-but-unwanted update with: sudo server/scripts/rollback.sh stack
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "update: run as root" >&2; exit 1; }
SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="$(cd "$SERVER_DIR/.." && pwd)"
git -C "$REPO_DIR" fetch --tags --prune --quiet origin
REF="${1:-$(git -C "$REPO_DIR" tag -l 'v*' --sort=-v:refname | head -n1)}"
[[ -n "$REF" ]] || { echo "update: no version tag found; pass a ref" >&2; exit 1; }
shift || true
exec "$SERVER_DIR/scripts/deploy.sh" "$REF" --reason "update.sh $REF" "$@"
