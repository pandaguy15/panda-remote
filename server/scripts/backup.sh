#!/usr/bin/env bash
# Nightly backup: server key pair, rustdesk-api DB (online .backup), .env, Caddy
# certificates. Output: /var/backups/panda-remote/panda-remote-YYYY-MM-DD.tar.gz (0600),
# keeps BACKUP_KEEP (default 30). Copy these off-box (e.g. to your NAS/B2).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
DEST="${BACKUP_DIR:-/var/backups/panda-remote}"; KEEP="${BACKUP_KEEP:-30}"
install -d -m 700 "$DEST"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
cp -a data/keys "$TMP/keys"
[[ -f data/api/rustdeskapi.db ]] && sqlite3 data/api/rustdeskapi.db ".backup '$TMP/rustdeskapi.db'"
if [[ -f data/audit/audit.db ]]; then
  mkdir -p "$TMP/audit"
  sqlite3 data/audit/audit.db ".backup '$TMP/audit/audit.db'"
  cp -a data/audit/events-*.jsonl "$TMP/audit/" 2>/dev/null || true
fi
[[ -f .env ]] && cp .env "$TMP/env"
[[ -d data/caddy ]] && tar -C data --exclude='caddy/logs' -cf "$TMP/caddy.tar" caddy
OUT="$DEST/panda-remote-$(date +%F).tar.gz"
umask 077
tar -C "$TMP" -czf "$OUT" .
echo "backup written: $OUT"
ls -1t "$DEST"/panda-remote-*.tar.gz | tail -n +"$((KEEP + 1))" | xargs -r rm -f
