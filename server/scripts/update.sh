#!/usr/bin/env bash
# Update the server stack to a repo version, with an automatic restore point.
#
#   sudo server/scripts/update.sh            newest v* tag from GitHub
#   sudo server/scripts/update.sh v1.0.1     a specific tag / branch / commit
#
# 1. refuses if tracked files were edited by hand on the VM (git status)
# 2. encrypted pre-update backup (scripts/backup.sh --tag pre-update)
# 3. records the running commit + a copy of .env in data/deploy/history
# 4. checks out REF and re-runs install.sh (idempotent: pulls pinned images, restarts,
#    re-validates the admin allowlist, refreshes systemd timers)
# 5. healthcheck; if it fails, prints the one-command rollback
# Undo with:  sudo server/scripts/rollback.sh stack
set -euo pipefail
die() { echo "update: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "run as root"
SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="$(cd "$SERVER_DIR/.." && pwd)"
cd "$SERVER_DIR"
git -C "$REPO_DIR" rev-parse --git-dir >/dev/null 2>&1 || die "$REPO_DIR is not a git checkout"
[[ -z "$(git -C "$REPO_DIR" status --porcelain --untracked-files=no)" ]] ||
  die "tracked files were changed on this VM (git -C $REPO_DIR status). Commit them upstream or 'git checkout -- .' first."

git -C "$REPO_DIR" fetch --tags --prune --quiet origin
REF="${1:-$(git -C "$REPO_DIR" tag -l 'v*' --sort=-v:refname | head -n1)}"
[[ -n "$REF" ]] || die "no version tag found; pass a ref"
git -C "$REPO_DIR" rev-parse --verify --quiet "$REF^{commit}" >/dev/null ||
  git -C "$REPO_DIR" rev-parse --verify --quiet "origin/$REF^{commit}" >/dev/null || die "unknown ref $REF"
git -C "$REPO_DIR" rev-parse --verify --quiet "$REF^{commit}" >/dev/null || REF="origin/$REF"

FROM="$(git -C "$REPO_DIR" rev-parse HEAD)"
TO="$(git -C "$REPO_DIR" rev-parse "$REF^{commit}")"
[[ "$FROM" != "$TO" ]] || { echo "already at $REF ($(git -C "$REPO_DIR" rev-parse --short HEAD))"; exit 0; }

TS="$(date +%Y%m%d-%H%M%S)"
install -d -m 700 data/deploy
echo "==> pre-update backup"
BK="$(scripts/backup.sh --tag pre-update | sed -n 's/^backup written: \([^ ]*\).*/\1/p')"
[[ -n "$BK" ]] || die "backup failed; not updating"
install -m 600 .env "data/deploy/env-$TS"
printf '%s\tupdate\tfrom=%s\tto=%s\tref=%s\tenv=data/deploy/env-%s\tbackup=%s\n' \
  "$TS" "$FROM" "$TO" "$REF" "$TS" "$BK" >>data/deploy/history

echo "==> $(git -C "$REPO_DIR" rev-parse --short "$FROM") -> $REF ($(git -C "$REPO_DIR" rev-parse --short "$TO"))"
git -C "$REPO_DIR" -c advice.detachedHead=false checkout --quiet --detach "$TO"
if ! "$SERVER_DIR/install.sh"; then
  echo "update: install.sh failed. Roll back with: sudo $SERVER_DIR/scripts/rollback.sh stack" >&2
  exit 1
fi
if ! ./healthcheck.sh --quiet; then
  echo "update: healthcheck FAILED after updating to $REF." >&2
  echo "        Roll back with: sudo $SERVER_DIR/scripts/rollback.sh stack" >&2
  exit 1
fi
echo "updated to $REF. Undo with: sudo $SERVER_DIR/scripts/rollback.sh stack"
