#!/usr/bin/env bash
# Shared by deploy.sh and rollback.sh (sourced, not run). Expects: cwd = server/, root,
# SERVER_DIR and REPO_DIR set.
#
# Snapshots: data/deploy/releases/<UTC time>/{commit,env,images.tsv,backup,reason}
#   one per deploy (the state BEFORE it), newest DEPLOY_KEEP (3) kept.
# Log:       data/deploy/deploy-log.jsonl, one JSON object per deploy/rollback/defer.

DEPLOY_DIR="$SERVER_DIR/data/deploy"
SNAP_DIR="$DEPLOY_DIR/releases"
DEPLOY_KEEP="${DEPLOY_KEEP:-3}"
# Preferred restart order; services the checked-out compose file defines that are not
# listed here (added by a newer release) start after these. See stage_services.
STAGE_ORDER=(audit api brand caddy hbbr hbbs)
# Test hooks (integration tests run the stack without published host ports).
PANDA_HEALTHCHECK="${PANDA_HEALTHCHECK:-./healthcheck.sh --quiet}"
PANDA_SMOKE="${PANDA_SMOKE:-python3 ops/smoke_connect.py --host 127.0.0.1 --key-file data/keys/id_ed25519.pub --state data/deploy/smoke-peer.json}"

ts_utc() { date -u +%Y%m%dT%H%M%SZ; }

# deploy_log key=value ... (values are JSON-escaped by python)
deploy_log() {
  install -d -m 700 "$DEPLOY_DIR"
  python3 - "$@" >>"$DEPLOY_DIR/deploy-log.jsonl" <<'PY'
import datetime, json, sys
rec = {"at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
for kv in sys.argv[1:]:
    k, _, v = kv.partition("=")
    rec[k] = v
print(json.dumps(rec))
PY
}

active_sessions() {
  python3 - "$SERVER_DIR/data/audit/audit.db" <<'PY'
import datetime, sqlite3, sys
try:
    con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=10)
    cut = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=12)).isoformat(timespec="seconds")
    print(con.execute("SELECT COUNT(*) FROM sessions WHERE closed_at IS NULL AND authorized_at IS NOT NULL"
                      " AND opened_at >= ?", (cut,)).fetchone()[0])
except Exception:
    print(0)
PY
}

# The services of the compose file on disk (i.e. of the checked-out version), in
# STAGE_ORDER first, then any others in compose order. Read at call time, so a deploy
# started by an older deploy.sh still starts services the new release adds.
stage_services() {
  local all s
  all="$(docker compose config --services 2>/dev/null)" || return 1
  for s in "${STAGE_ORDER[@]}"; do grep -qx "$s" <<<"$all" && echo "$s"; done
  while read -r s; do
    [[ -n "$s" ]] || continue
    printf '%s\n' "${STAGE_ORDER[@]}" | grep -qx "$s" || echo "$s"
  done <<<"$all"
}

# Remove containers of this compose project whose service the checked-out version no
# longer defines (e.g. a service added by the release being rolled back). Data dirs stay.
remove_orphans() {
  local proj cid svc
  proj="$(docker compose config --format json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])' 2>/dev/null)"
  [[ -n "$proj" ]] || return 0
  for cid in $(docker ps -aq --filter "label=com.docker.compose.project=$proj"); do
    svc="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}}' "$cid")"
    grep -qx "$svc" <<<"$1" || { echo "  removing $svc (not in this version)"; docker rm -f "$cid" >/dev/null; }
  done
}

# snapshot_create REASON BACKUP_PATH -> prints snapshot dir
snapshot_create() {
  local d; d="$SNAP_DIR/$(ts_utc)"
  install -d -m 700 "$d"
  git -C "$REPO_DIR" rev-parse HEAD >"$d/commit"
  install -m 600 .env "$d/env"
  printf '%s\n' "$1" >"$d/reason"
  printf '%s\n' "$2" >"$d/backup"
  : >"$d/images.tsv"
  local svc cid img id
  for svc in $(stage_services); do
    cid="$(docker compose ps -q "$svc" 2>/dev/null | head -n1)"
    [[ -n "$cid" ]] || continue
    img="$(docker inspect -f '{{.Config.Image}}' "$cid")"
    id="$(docker inspect -f '{{.Image}}' "$cid")"
    printf '%s\t%s\t%s\n' "$svc" "$img" "$id" >>"$d/images.tsv"
  done
  echo "$d"
}

snapshots_newest_first() { find "$SNAP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20*' 2>/dev/null | sort -r; }

snapshot_prune() {
  snapshots_newest_first | tail -n +"$((DEPLOY_KEEP + 1))" | while read -r d; do rm -rf -- "${d:?}"; done
}

# Bring the tree's host-side files in line (no packages, no prompts, no stack start).
converge() { bash "$SERVER_DIR/install.sh" --converge >/dev/null; }

# Start services one at a time; compose only recreates what changed.
staged_up() {
  local svc state svcs
  svcs="$(stage_services)" || { echo "docker compose config failed"; return 1; }
  remove_orphans "$svcs"
  for svc in $svcs; do
    docker compose up -d --no-deps "$svc" >/dev/null 2>&1 || { echo "compose up $svc failed"; return 1; }
    for _ in $(seq 1 60); do
      state="$(docker inspect -f '{{.State.Status}}{{if .State.Health}}/{{.State.Health.Status}}{{end}}' \
        "$(docker compose ps -q "$svc" | head -n1)" 2>/dev/null)"
      case "$state" in running|running/healthy) break;; esac
      sleep 1
    done
    case "$state" in running|running/healthy) echo "  $svc: $state";; *) echo "service $svc is '$state' after restart"; return 1;; esac
  done
}

# Health + real connection smoke test; retries cover TLS/ACME warm-up.
verify_stack() {
  local i
  for i in 1 2 3; do
    if bash -c "$PANDA_HEALTHCHECK" >/tmp/panda-deploy-health.$$ 2>&1; then break; fi
    [[ $i -eq 3 ]] && { echo "healthcheck failed:"; sed 's/\x1b\[[0-9;]*m//g' /tmp/panda-deploy-health.$$ | grep -i fail | head -n 10; rm -f /tmp/panda-deploy-health.$$; return 1; }
    sleep 10
  done
  rm -f /tmp/panda-deploy-health.$$
  local out
  if ! out="$(bash -c "$PANDA_SMOKE" 2>&1)"; then echo "connection smoke test failed:"; grep -v '^PASS' <<<"$out" | head -n 10; return 1; fi
  echo "  health OK; $(tail -n1 <<<"$out")"
}

# snapshot_restore DIR: code + .env + exact previous images, then start everything.
snapshot_restore() {
  local d="$1" svc img id
  git -C "$REPO_DIR" -c advice.detachedHead=false checkout --quiet --detach "$(cat "$d/commit")" || return 1
  install -m 600 "$d/env" .env
  while IFS=$'\t' read -r svc img id; do
    [[ -n "$id" ]] && docker image inspect "$id" >/dev/null 2>&1 && docker tag "$id" "$img"
  done <"$d/images.tsv"
  converge || return 1
  docker compose up -d --remove-orphans >/dev/null 2>&1 || return 1
  staged_up
}
