#!/usr/bin/env bash
# Deploy a repo version to this server, with automatic rollback.
#
#   sudo server/scripts/deploy.sh REF [--reason TEXT] [--security] [--wait MIN] [--by NAME]
#
#   REF         tag, branch or commit already in the local repo (update.sh fetches from
#               GitHub; the ops watcher ships a git bundle through `panda-ops deploy`)
#   --security  deploy even while technician sessions are active
#   --wait MIN  if sessions are active, wait up to MIN minutes for them to end (else defer)
#
# Steps
#   1. REF must be a descendant of what runs now (no silent downgrades: use rollback.sh)
#   2. static checks of the NEW tree in a scratch worktree: compose config, Caddyfile,
#      python, shell syntax. Never deploys a tree that does not validate.
#   3. active sessions? defer (exit 75) unless --security / until --wait expires
#   4. encrypted pre-deploy backup + snapshot (commit, .env, exact image IDs); last 3 kept
#   5. checkout, converge host files (install.sh --converge), pull images
#   6. staged restart: audit -> api -> caddy -> hbbr -> hbbs (each must come up)
#   7. healthcheck + real connection smoke test (ops/smoke_connect.py)
#   8. any failure in 5-7: automatic rollback to the snapshot, verified the same way
# Every outcome is appended to data/deploy/deploy-log.jsonl.
# Exit: 0 deployed / already there, 1 failed + rolled back, 2 refused (nothing changed),
#       3 ROLLBACK FAILED (stack may be down: escalate), 75 deferred (sessions active).
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "deploy: run as root" >&2; exit 2; }
SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="$(cd "$SERVER_DIR/.." && pwd)"
cd "$SERVER_DIR"
# shellcheck source=lib-deploy.sh
. "$SERVER_DIR/scripts/lib-deploy.sh"

REF=""; REASON=""; SECURITY=0; WAIT=0; BY="${SUDO_USER:-root}"; ALLOW_DOWN=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --reason) REASON="$2"; shift 2;;
    --security) SECURITY=1; shift;;
    --wait) WAIT="$2"; shift 2;;
    --by) BY="$2"; shift 2;;
    --allow-downgrade) ALLOW_DOWN=1; shift;;
    -*) echo "deploy: unknown option $1" >&2; exit 2;;
    *) REF="$1"; shift;;
  esac
done
[[ -n "$REF" ]] || { echo "usage: deploy.sh REF [--reason TEXT] [--security] [--wait MIN]" >&2; exit 2; }
[[ "$WAIT" =~ ^[0-9]+$ ]] || { echo "deploy: --wait needs minutes" >&2; exit 2; }

LOCK=/run/lock/panda-remote-deploy.lock; [[ -d /run/lock ]] || LOCK="$SERVER_DIR/data/deploy/.lock"
exec 9>"$LOCK"
flock -n 9 || { echo "deploy: another deploy/rollback is running" >&2; exit 2; }

refuse() { deploy_log action=deploy result=refused ref="$REF" by="$BY" reason="$REASON" detail="$1"; echo "deploy: REFUSED: $1" >&2; exit 2; }

TO=""
# Order: a tag, a ref shipped by the ops watcher's bundle, GitHub (update.sh fetched it), local.
for cand in "refs/tags/$REF" "refs/remotes/ops/$REF" "refs/remotes/origin/$REF" "$REF"; do
  TO="$(git -C "$REPO_DIR" rev-parse --verify --quiet "$cand^{commit}" || true)"
  [[ -n "$TO" ]] && break
done
[[ -n "$TO" ]] || refuse "unknown ref $REF (fetch it or ship a bundle first)"
FROM="$(git -C "$REPO_DIR" rev-parse HEAD)"
short() { git -C "$REPO_DIR" rev-parse --short "$1"; }
if [[ "$FROM" == "$TO" ]]; then echo "deploy: already at $REF ($(short "$TO"))"; deploy_log action=deploy result=noop ref="$REF" to="$TO" by="$BY"; exit 0; fi
[[ -z "$(git -C "$REPO_DIR" status --porcelain --untracked-files=no)" ]] || refuse "tracked files were edited on the server (git status)"
if [[ $ALLOW_DOWN -eq 0 ]] && ! git -C "$REPO_DIR" merge-base --is-ancestor "$FROM" "$TO"; then
  refuse "$REF is not a descendant of the running version $(short "$FROM"); use rollback.sh to go back"
fi

# The ops watcher (--by pandaops) may not change the files that define its own privileges,
# SSH or the firewall: those deploys need a human (sudo server/scripts/deploy.sh REF).
PROTECTED_RE='^server/(install\.sh|ops/panda-ops|scripts/(add-ops-key|add-deploy-key|deploy|lib-deploy|rollback)\.sh|systemd/)'
if [[ "$BY" == pandaops ]]; then
  touched="$(git -C "$REPO_DIR" diff --name-only "$FROM" "$TO" | grep -E "$PROTECTED_RE" || true)"
  [[ -z "$touched" ]] || refuse "change touches protected files ($(tr '\n' ' ' <<<"$touched")); a human must deploy it: sudo server/scripts/deploy.sh $REF"
fi

echo "==> static checks of $REF ($(short "$TO"))"
WT="$(mktemp -d /tmp/panda-deploy-wt.XXXXXX)"
cleanup_wt() { git -C "$REPO_DIR" worktree remove --force "$WT" >/dev/null 2>&1 || rm -rf -- "$WT"; }
git -C "$REPO_DIR" worktree add --detach --quiet "$WT" "$TO"
problems=""
cp .env "$WT/server/.env"
( cd "$WT/server" && docker compose config -q ) 2>/dev/null || problems+=" compose-config"
python3 -m py_compile "$WT"/server/audit/*.py "$WT"/server/ops/*.py 2>/dev/null || problems+=" python"
for f in "$WT"/server/*.sh "$WT"/server/scripts/*.sh; do bash -n "$f" 2>/dev/null || problems+=" $(basename "$f")"; done
docker run --rm -v "$WT/server/Caddyfile:/etc/caddy/Caddyfile:ro" -e PANDA_DOMAIN=example.com -e ACME_EMAIL=a@example.com \
  -e TLS_MODE= "caddy:$(sed -n 's/^CADDY_VERSION=//p' .env | tr -d '"' | grep . || echo 2.10-alpine)" \
  caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || problems+=" caddyfile"
rm -f "$WT/server/.env"; cleanup_wt
[[ -z "$problems" ]] || refuse "new version fails static checks:$problems"

n="$(active_sessions)"
if [[ "$n" != "0" && $SECURITY -eq 0 ]]; then
  end=$(( $(date +%s) + WAIT * 60 ))
  while [[ "$n" != "0" && $(date +%s) -lt $end ]]; do echo "    $n technician session(s) active; waiting"; sleep 60; n="$(active_sessions)"; done
  if [[ "$n" != "0" ]]; then
    deploy_log action=deploy result=deferred ref="$REF" from="$FROM" to="$TO" by="$BY" reason="$REASON" detail="$n active session(s)"
    echo "deploy: DEFERRED: $n technician session(s) active (use --wait or retry later; --security for security fixes)"
    exit 75
  fi
fi
[[ "$n" != "0" ]] && echo "    $n session(s) active, deploying anyway: security fix"

echo "==> pre-deploy backup"
BK="$(bash scripts/backup.sh --tag pre-deploy | sed -n 's/^backup written: \([^ ]*\).*/\1/p')" || true
[[ -n "$BK" ]] || refuse "pre-deploy backup failed"
SNAP="$(snapshot_create "before deploy of $REF: $REASON" "$BK")"
printf '%s\tdeploy\tfrom=%s\tto=%s\tref=%s\tenv=%s\tbackup=%s\n' "$(ts_utc)" "$FROM" "$TO" "$REF" "$SNAP/env" "$BK" >>"$DEPLOY_DIR/history"
snapshot_prune

fail_and_rollback() {
  local why="$1"
  echo "deploy: FAILED ($why) -> rolling back to $(short "$FROM")" >&2
  if snapshot_restore "$SNAP" && verify_stack; then
    deploy_log action=deploy result=rolled-back ref="$REF" from="$FROM" to="$TO" by="$BY" reason="$REASON" security="$SECURITY" detail="$why" snapshot="$SNAP"
    echo "deploy: rolled back; the previous version is running and healthy" >&2
    exit 1
  fi
  deploy_log action=deploy result=rollback-failed ref="$REF" from="$FROM" to="$TO" by="$BY" reason="$REASON" detail="$why" snapshot="$SNAP"
  echo "deploy: ROLLBACK FAILED. Restore by hand: sudo server/scripts/rollback.sh stack (snapshot $SNAP, backup $BK)" >&2
  exit 3
}

echo "==> switching $(short "$FROM") -> $REF ($(short "$TO"))"
git -C "$REPO_DIR" -c advice.detachedHead=false checkout --quiet --detach "$TO" || fail_and_rollback "checkout failed"
converge || fail_and_rollback "install.sh --converge failed"
docker compose pull -q >/dev/null 2>&1 || fail_and_rollback "image pull failed"
echo "==> staged restart"
out="$(staged_up 2>&1)" || fail_and_rollback "$(tail -n1 <<<"$out")"
echo "$out"
echo "==> verify"
out="$(verify_stack 2>&1)" || fail_and_rollback "$(tr '\n' ' ' <<<"$out" | cut -c1-300)"
echo "$out"
deploy_log action=deploy result=deployed ref="$REF" from="$FROM" to="$TO" by="$BY" reason="$REASON" security="$SECURITY" snapshot="$SNAP" backup="$BK"
echo "deploy: $REF ($(short "$TO")) is live. Undo: sudo server/scripts/rollback.sh stack"
