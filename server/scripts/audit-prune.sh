#!/usr/bin/env bash
# Delete audit rows older than AUDIT_RETENTION_DAYS (server/.env, default 365).
# Run daily by panda-remote-audit-prune.timer. Records are exported to a dated CSV
# under data/audit-archive/ before deletion so nothing disappears silently.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ -f .env ]]; then set -a; . ./.env; set +a; fi
DAYS="${AUDIT_RETENTION_DAYS:-365}"
[[ "$DAYS" =~ ^[0-9]+$ && "$DAYS" -ge 30 ]] || { echo "AUDIT_RETENTION_DAYS must be a number >= 30" >&2; exit 1; }
DB="data/api/rustdeskapi.db"
[[ -f "$DB" ]] || { echo "no database yet"; exit 0; }

CUTOFF="julianday('now', '-$DAYS days')"
ARCHIVE="data/audit-archive"; install -d -m 700 "$ARCHIVE"
STAMP="$(date +%F)"

for t in audit_conns audit_files login_logs; do
  exists="$(sqlite3 "$DB" "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='$t';")"
  [[ "$exists" == "1" ]] || continue
  n="$(sqlite3 "$DB" "SELECT count(*) FROM $t WHERE julianday(created_at) < $CUTOFF;")"
  if [[ "$n" -gt 0 ]]; then
    sqlite3 -header -csv "$DB" "SELECT * FROM $t WHERE julianday(created_at) < $CUTOFF;" | gzip >"$ARCHIVE/$t-before-$STAMP.csv.gz"
    chmod 600 "$ARCHIVE/$t-before-$STAMP.csv.gz"
    sqlite3 "$DB" "DELETE FROM $t WHERE julianday(created_at) < $CUTOFF;"
    echo "pruned $n rows from $t (archived to $ARCHIVE/$t-before-$STAMP.csv.gz)"
  fi
done
# Archives themselves are kept for one more retention period, then removed.
find "$ARCHIVE" -name '*.csv.gz' -mtime +"$DAYS" -delete
sqlite3 "$DB" "PRAGMA optimize;"
