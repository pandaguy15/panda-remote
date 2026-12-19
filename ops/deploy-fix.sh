#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Deploy a tagged server-side fix to the live server through the pandaops wrapper:
#
#   ops/deploy-fix.sh server-v0.7.1 --reason "fix X" [--security] [--wait MIN]
#
# 1. refuses client-side or mixed changes (those wait for Seth: docs/PENDING-CLIENT-RELEASE.md)
# 2. runs the full test suite for that exact commit (never deploys with failing tests)
# 3. ships the repo as a git bundle over SSH; the server runs scripts/deploy.sh:
#    static checks, session check, encrypted backup + snapshot, staged restart,
#    healthcheck + connection smoke test, automatic rollback on failure
# 4. appends the outcome to docs/ops-log.md (the server keeps data/deploy/deploy-log.jsonl)
# Exit codes are deploy.sh's: 0 live, 1 failed + rolled back, 2 refused, 3 ROLLBACK FAILED
# (escalate now), 75 deferred because a technician session is active (retry later).
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2
TAG="${1:?usage: deploy-fix.sh TAG --reason TEXT [--security] [--wait MIN]}"; shift
REASON=""; EXTRA=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --reason) REASON="$2"; shift 2;;
    --security) EXTRA+=(--security); shift;;
    --wait) EXTRA+=(--wait "$2"); shift 2;;
    *) echo "unknown option $1" >&2; exit 2;;
  esac
done
[[ -n "$REASON" ]] || { echo "--reason is required (it goes in the deploy log)" >&2; exit 2; }
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null || { echo "no tag $TAG" >&2; exit 2; }
# shellcheck disable=SC1090
[[ -f ~/.config/panda-remote/ops.env ]] && set -a && . ~/.config/panda-remote/ops.env && set +a
HOST="${PANDA_OPS_HOST:-remote.pandatechs.com}"; KEY="${PANDA_OPS_KEY:-$HOME/.ssh/panda-ops}"; KEY="${KEY/#\~/$HOME}"
SSH=(ssh -i "$KEY" -p "${PANDA_OPS_PORT:-22}" -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -T
     -o ControlMaster=auto -o "ControlPath=$HOME/.ssh/cm-panda-ops-%C" -o ControlPersist=60)
[[ -n "${PANDA_OPS_KNOWN_HOSTS:-}" ]] && SSH+=(-o "UserKnownHostsFile=${PANDA_OPS_KNOWN_HOSTS/#\~/$HOME}")
[[ -n "${PANDA_OPS_RESOLVE:-}" ]] && SSH+=(-o "HostName=$PANDA_OPS_RESOLVE" -o "HostKeyAlias=$HOST")   # lab only
SSH+=("${PANDA_OPS_USER:-pandaops}@$HOST")

running="$("${SSH[@]}" version | python3 -c 'import json,sys; print(json.load(sys.stdin)["commit"])')" || { echo "cannot reach panda-ops on $HOST" >&2; exit 2; }
class="$(ops/classify-change.sh "$running..$TAG" | sed -n 1p)"
[[ "$class" == server ]] || { echo "REFUSED: $running..$TAG is '$class'; only server-side changes are auto-deployed" >&2; ops/classify-change.sh "$running..$TAG" >&2; exit 2; }

WT="$(mktemp -d "${TMPDIR:-/tmp}/panda-deployfix.XXXXXX")"
git worktree add -q --detach "$WT" "$TAG" || exit 2
( cd "$WT" && server/tests/run-all.sh ); trc=$?
git worktree remove --force "$WT"
[[ $trc -eq 0 ]] || { echo "REFUSED: tests fail for $TAG" >&2; exit 2; }

echo "==> deploying $TAG to $HOST"
git bundle create - "refs/tags/$TAG" 2>/dev/null | "${SSH[@]}" "$(printf '%q ' deploy "$TAG" --bundle --reason "$REASON" "${EXTRA[@]}")"
rc=$?
case $rc in 0) res=deployed;; 1) res="FAILED, rolled back";; 2) res=refused;; 3) res="ROLLBACK FAILED";; 75) res="deferred (session active)";; *) res="error $rc";; esac
log=docs/ops-log.md
[[ -f $log ]] || printf '# Ops log\n\nEvery deploy the watcher (or a person using ops/deploy-fix.sh) attempted. The server keeps the authoritative record in `server/data/deploy/deploy-log.jsonl` (`panda-ops deploy-log`).\n\n| When (UTC) | Version | Commit | Result | Why |\n|---|---|---|---|---|\n' >"$log"
printf '| %s | %s | %s | %s | %s |\n' "$(date -u '+%Y-%m-%d %H:%M')" "$TAG" "$(git rev-parse --short "$TAG^{commit}")" "$res" "${REASON//|//}" >>"$log"
echo "deploy-fix: $res"
exit $rc
