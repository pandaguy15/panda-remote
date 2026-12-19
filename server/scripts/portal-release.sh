#!/usr/bin/env bash
# Manage the client releases on the download portal (portal/downloads).
#
#   sudo server/scripts/portal-release.sh list
#   sudo server/scripts/portal-release.sh rollback [VERSION]   default: the release before the live one
#   sudo server/scripts/portal-release.sh promote VERSION      make any kept release live
#   sudo server/scripts/portal-release.sh prune [--keep N]      default RELEASES_KEEP or 3
#
# Layout (written by CI, .github/workflows/client-build.yml, publish job):
#   downloads/<stable names>, manifest.json, SHA256SUMS.txt       what the portal serves now
#   downloads/releases/<VERSION>/                                  every file of that release
#   downloads/releases/<VERSION>/current/                          exactly the top-level set
# Rollback/promote verify the release's checksums, then copy its current/ set to the
# top level (manifest last, so the page never lists a file that is not there yet).
# The live release is never pruned. Older releases also stay on GitHub Releases.
set -euo pipefail
SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DL="${DOWNLOADS_DIR:-$SERVER_DIR/../portal/downloads}"
REL="$DL/releases"
DEPLOY_USER="${DEPLOY_USER:-pandadeploy}"
if [[ -f "$SERVER_DIR/.env" ]]; then RELEASES_KEEP="${RELEASES_KEEP:-$(sed -n 's/^RELEASES_KEEP=//p' "$SERVER_DIR/.env" | tail -n1)}"; fi
KEEP="${RELEASES_KEEP:-3}"
die() { echo "portal-release: $*" >&2; exit 1; }

version_of() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("version",""))' "$1" 2>/dev/null || true; }
live() { [[ -f "$DL/manifest.json" ]] && version_of "$DL/manifest.json" || true; }
# releases, newest first (by publish time of their manifest)
releases() {
  [[ -d "$REL" ]] || return 0
  find "$REL" -mindepth 2 -maxdepth 2 -name manifest.json -printf '%T@ %h\n' | sort -rn | awk '{print $2}' | xargs -r -n1 basename
}

cmd_list() {
  local cur; cur="$(live)"
  echo "live: ${cur:-<none>}"
  for v in $(releases); do
    local mark=" "; [[ "$v" == "$cur" ]] && mark="*"
    printf ' %s %-28s %s  %s\n' "$mark" "$v" "$(date -r "$REL/$v/manifest.json" '+%F %R')" \
      "$([[ -d "$REL/$v/current" ]] && echo ok || echo 'INCOMPLETE (no current/)')"
  done
}

cmd_promote() {
  local v="$1" src="$REL/$1/current"
  [[ -d "$src" && -f "$src/manifest.json" && -f "$src/SHA256SUMS.txt" ]] || die "release $v is missing or incomplete ($src)"
  [[ "$(version_of "$src/manifest.json")" == "$v" ]] || die "manifest in $src is not version $v"
  ( cd "$src" && sha256sum -c --quiet SHA256SUMS.txt ) || die "checksum mismatch in $src; not switching"
  local f
  # binaries first, each via temp name + rename (atomic per file) ...
  while read -r _ f; do
    cp -f "$src/$f" "$DL/.$f.rb"; mv -f "$DL/.$f.rb" "$DL/$f"
  done <"$src/SHA256SUMS.txt"
  # ... then the checksum list and the manifest that the page reads
  for f in SHA256SUMS.txt manifest.json; do cp -f "$src/$f" "$DL/.$f.rb"; mv -f "$DL/.$f.rb" "$DL/$f"; done
  id "$DEPLOY_USER" >/dev/null 2>&1 && chown -R "$DEPLOY_USER:$DEPLOY_USER" "$DL"
  echo "live release is now $v"
  echo "check: https://${PANDA_DOMAIN:-remote.pandatechs.com}/ shows 'Version $v'"
}

cmd_rollback() {
  local cur target="${1:-}"; cur="$(live)"
  if [[ -z "$target" ]]; then
    local seen=0
    for v in $(releases); do
      if [[ $seen -eq 1 ]]; then target="$v"; break; fi
      [[ "$v" == "$cur" ]] && seen=1
    done
    [[ -n "$target" ]] || die "no release older than the live one ($cur) is kept; see: portal-release.sh list"
  fi
  [[ "$target" != "$cur" ]] || die "$target is already live"
  echo "rolling back the portal: $cur -> $target"
  cmd_promote "$target"
}

cmd_prune() {
  [[ "${1:-}" == "--keep" && -n "${2:-}" ]] && KEEP="$2"
  [[ "$KEEP" =~ ^[0-9]+$ && "$KEEP" -ge 2 ]] || die "--keep must be >= 2 (live + at least one rollback target)"
  local cur n=0; cur="$(live)"
  for v in $(releases); do
    n=$((n + 1))
    if [[ $n -gt $KEEP && "$v" != "$cur" ]]; then rm -rf "${REL:?}/$v"; echo "pruned release $v"; fi
  done
  # unfinished uploads older than a day
  find "$REL" -mindepth 1 -maxdepth 1 -type d -mtime +1 ! -exec test -f '{}/manifest.json' \; -print -exec rm -rf {} + 2>/dev/null || true
}

[[ $EUID -eq 0 ]] || die "run as root (sudo)"
case "${1:-list}" in
  list) cmd_list;;
  promote) [[ -n "${2:-}" ]] || die "usage: promote VERSION"; cmd_promote "$2";;
  rollback) cmd_rollback "${2:-}";;
  prune) shift; cmd_prune "$@";;
  *) die "usage: portal-release.sh list | rollback [VERSION] | promote VERSION | prune [--keep N]";;
esac
