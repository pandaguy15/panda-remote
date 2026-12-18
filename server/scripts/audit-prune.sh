#!/usr/bin/env bash
# Retention: archive then delete audit records older than AUDIT_RETENTION_DAYS
# (server/.env, default 365; CJIS 5.4.7 requires >= 1 year). Run daily by
# panda-remote-audit-prune.timer.
#   - panda-audit sessions/file_events  -> data/audit-archive/*.csv.gz, then deleted
#   - panda-audit JSONL chain files older than retention -> moved to archive
#   - rustdesk-api audit_conns/audit_files/login_logs -> same treatment
# Archives are kept one more retention period, then removed.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ -f .env ]]; then set -a; . ./.env; set +a; fi
DAYS="${AUDIT_RETENTION_DAYS:-365}"
[[ "$DAYS" =~ ^[0-9]+$ && "$DAYS" -ge 30 ]] || { echo "AUDIT_RETENTION_DAYS must be a number >= 30" >&2; exit 1; }
ARCHIVE="data/audit-archive"; install -d -m 700 "$ARCHIVE"
STAMP="$(date +%F)"

prune() { # db table timecol
  local db="$1" t="$2" col="$3"
  [[ -f "$db" ]] || return 0
  [[ "$(sqlite3 "$db" "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='$t';")" == "1" ]] || return 0
  local cut="julianday('now', '-$DAYS days')"
  local n; n="$(sqlite3 "$db" "SELECT count(*) FROM $t WHERE julianday($col) < $cut;")"
  [[ "$n" -gt 0 ]] || return 0
  local out base
  base="$(basename "$db" .db)"
  out="$ARCHIVE/$base-$t-before-$STAMP.csv.gz"
  sqlite3 -header -csv "$db" "SELECT * FROM $t WHERE julianday($col) < $cut;" | gzip >"$out"
  chmod 600 "$out"
  sqlite3 "$db" "DELETE FROM $t WHERE julianday($col) < $cut;"
  echo "pruned $n rows from $db:$t (archived to $out)"
}

prune data/audit/audit.db sessions opened_at
prune data/audit/audit.db file_events at
for t in audit_conns audit_files login_logs; do prune data/api/rustdeskapi.db "$t" created_at; done

# Monthly chain files: events-YYYY-MM.jsonl older than retention -> archive (gzip)
cutoff_month="$(date -d "-$DAYS days" +%Y-%m)"
for f in data/audit/events-*.jsonl; do
  [[ -e "$f" ]] || continue
  m="$(basename "$f" .jsonl)"; m="${m#events-}"
  if [[ "$m" < "$cutoff_month" ]]; then gzip -c "$f" >"$ARCHIVE/$(basename "$f").gz" && rm -f "$f" && echo "archived $f"; fi
done

find "$ARCHIVE" -name '*.gz' -mtime +"$DAYS" -delete
for db in data/audit/audit.db data/api/rustdeskapi.db; do [[ -f "$db" ]] && sqlite3 "$db" "PRAGMA optimize;"; done
