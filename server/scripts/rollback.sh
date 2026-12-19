#!/usr/bin/env bash
# One-command rollback.
#
#   sudo server/scripts/rollback.sh portal [VERSION]
#        Download portal back to the previous client release (or VERSION). Seconds;
#        no restart. Releases kept: RELEASES_KEEP (default 3). See portal-release.sh.
#
#   sudo server/scripts/rollback.sh stack [--to N] [--with-data IDENTITY_FILE] [--reason TEXT]
#        Server stack back to the state before the last deploy (--to 2 / 3: further back;
#        the last 3 are kept). Restores that commit, its .env and the exact image IDs that
#        ran, restarts in stages, then runs the healthcheck and the connection smoke test.
#        --with-data also restores that deploy's encrypted pre-deploy backup (keys,
#        databases): only when a newer version changed a database the older one can't read.
#        The current state is snapshotted first, so a rollback can itself be undone.
#   sudo server/scripts/rollback.sh list     snapshots available
set -euo pipefail
die() { echo "rollback: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "run as root"
SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="$(cd "$SERVER_DIR/.." && pwd)"
cd "$SERVER_DIR"
# shellcheck source=lib-deploy.sh
. "$SERVER_DIR/scripts/lib-deploy.sh"

case "${1:-}" in
  portal)
    shift
    exec "$SERVER_DIR/scripts/portal-release.sh" rollback "${1:-}";;
  list)
    i=0
    while read -r d; do
      i=$((i + 1))
      printf '%d  %s  commit %s  %s\n' "$i" "$(basename "$d")" "$(git -C "$REPO_DIR" rev-parse --short "$(cat "$d/commit")")" "$(cat "$d/reason" 2>/dev/null)"
    done < <(snapshots_newest_first)
    [[ $i -gt 0 ]] || echo "no deploy snapshots yet"
    ;;
  stack)
    shift
    N=1; ID=""; REASON=""; BY="${SUDO_USER:-root}"
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --to) N="$2"; shift 2;;
        --with-data) ID="$2"; shift 2;;
        --reason) REASON="$2"; shift 2;;
        --by) BY="$2"; shift 2;;
        *) die "unknown option $1";;
      esac
    done
    [[ "$N" =~ ^[1-9]$ ]] || die "--to must be 1..$DEPLOY_KEEP"
    [[ -z "$ID" || -f "$ID" ]] || die "--with-data needs the backup identity file"
    LOCK=/run/lock/panda-remote-deploy.lock; [[ -d /run/lock ]] || LOCK="$DEPLOY_DIR/.lock"
    exec 9>"$LOCK"
    flock -n 9 || die "a deploy/rollback is running"
    TARGET="$(snapshots_newest_first | sed -n "${N}p")"
    [[ -n "$TARGET" ]] || die "no snapshot #$N (see: rollback.sh list)"
    FROM="$(git -C "$REPO_DIR" rev-parse HEAD)"
    TO="$(cat "$TARGET/commit")"
    echo "==> rolling back the stack: $(git -C "$REPO_DIR" rev-parse --short "$FROM") -> $(git -C "$REPO_DIR" rev-parse --short "$TO") (snapshot $(basename "$TARGET"))"
    # snapshot the current state so this rollback can be undone too
    HERE="$(snapshot_create "before rollback to $(basename "$TARGET"): $REASON" "")"
    if [[ -n "$ID" ]]; then
      BK="$(cat "$TARGET/backup")"
      [[ -f "$BK" ]] || die "pre-deploy backup $BK not found"
      bash scripts/restore.sh "$BK" "$ID" --with-env --yes
    fi
    if snapshot_restore "$TARGET" && out="$(verify_stack 2>&1)"; then
      echo "$out"
      deploy_log action=rollback result=rolled-back from="$FROM" to="$TO" by="$BY" reason="$REASON" snapshot="$TARGET" with_data="$([[ -n "$ID" ]] && echo yes || echo no)"
      snapshot_prune
      echo "stack rolled back to $(git -C "$REPO_DIR" rev-parse --short HEAD) and healthy"
    else
      deploy_log action=rollback result=rollback-failed from="$FROM" to="$TO" by="$BY" reason="$REASON" snapshot="$TARGET" detail="${out:-restore failed}"
      die "rollback FAILED (${out:-restore failed}). Previous state saved in $HERE; see docs/troubleshooting.md"
    fi
    ;;
  *) die "usage: rollback.sh portal [VERSION] | rollback.sh stack [--to N] [--with-data IDENTITY] | rollback.sh list";;
esac
