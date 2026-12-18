#!/usr/bin/env bash
# One-command rollback.
#
#   sudo server/scripts/rollback.sh portal [VERSION]
#        Download portal back to the previous client release (or VERSION). Seconds;
#        no restart. Releases kept: RELEASES_KEEP (default 3). See portal-release.sh.
#
#   sudo server/scripts/rollback.sh stack [--with-data IDENTITY_FILE]
#        Server stack back to the version that ran before the last update.sh: previous
#        repo commit, previous .env (pinned image versions), install.sh, healthcheck.
#        --with-data also restores the encrypted pre-update backup (databases + keys);
#        use it when the newer version migrated a database the older one cannot read.
#        Needs the backup identity file you keep offline.
set -euo pipefail
die() { echo "rollback: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "run as root"
SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="$(cd "$SERVER_DIR/.." && pwd)"
cd "$SERVER_DIR"

case "${1:-}" in
  portal)
    shift
    exec "$SERVER_DIR/scripts/portal-release.sh" rollback "${1:-}";;
  stack)
    shift
    ID=""
    if [[ "${1:-}" == "--with-data" ]]; then ID="${2:-}"; [[ -f "$ID" ]] || die "--with-data needs the backup identity file"; fi
    H=data/deploy/history
    [[ -s $H ]] || die "no update history ($H); nothing to roll back to"
    last="$(grep -P '\tupdate\t' "$H" | tail -n1)"
    [[ -n "$last" ]] || die "no update recorded"
    field() { tr '\t' '\n' <<<"$last" | sed -n "s/^$1=//p"; }
    FROM="$(field from)"; ENVSNAP="$(field env)"; BK="$(field backup)"
    CUR="$(git -C "$REPO_DIR" rev-parse HEAD)"
    [[ "$CUR" != "$FROM" ]] || die "already at the pre-update commit $(git -C "$REPO_DIR" rev-parse --short "$FROM")"
    TS="$(date +%Y%m%d-%H%M%S)"
    echo "==> rolling back the stack: $(git -C "$REPO_DIR" rev-parse --short "$CUR") -> $(git -C "$REPO_DIR" rev-parse --short "$FROM")"
    install -m 600 .env "data/deploy/env-before-rollback-$TS"
    [[ -f "$ENVSNAP" ]] && install -m 600 "$ENVSNAP" .env
    git -C "$REPO_DIR" -c advice.detachedHead=false checkout --quiet --detach "$FROM"
    printf '%s\trollback\tfrom=%s\tto=%s\tenv=data/deploy/env-before-rollback-%s\n' "$TS" "$CUR" "$FROM" "$TS" >>"$H"
    if [[ -n "$ID" ]]; then
      [[ -f "$BK" ]] || die "pre-update backup $BK not found"
      "$SERVER_DIR/scripts/restore.sh" "$BK" "$ID" --with-env --yes
    fi
    "$SERVER_DIR/install.sh"
    if ./healthcheck.sh --quiet; then echo "stack rolled back to $(git -C "$REPO_DIR" rev-parse --short HEAD)"; else die "healthcheck failed after rollback; see docs/troubleshooting.md"; fi
    ;;
  *) die "usage: rollback.sh portal [VERSION] | rollback.sh stack [--with-data IDENTITY_FILE]";;
esac
