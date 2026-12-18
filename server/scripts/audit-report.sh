#!/usr/bin/env bash
# Session audit report from the rustdesk-api database.
#
#   ./scripts/audit-report.sh                 last 30 days, table
#   ./scripts/audit-report.sh --days 365 --csv > sessions.csv
#   ./scripts/audit-report.sh --peer 123456789   one customer device
#
# Columns: start, end, duration, customer device ID, technician ID, technician
# name, technician IP, connection type. Times are server local time (TZ in .env).
# Rows are written by the *customer's* Panda Remote client when a session opens and
# closes (RustDesk "conn audit"), so a session that is killed abruptly may show
# no end time.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
DB="data/api/rustdeskapi.db"
DAYS=30; FMT=table; PEER=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --days) DAYS="$2"; shift 2;;
    --csv) FMT=csv; shift;;
    --json) FMT=json; shift;;
    --peer) PEER="$2"; shift 2;;
    -h|--help) sed -n '2,13p' "$0"; exit 0;;
    *) echo "unknown arg $1" >&2; exit 1;;
  esac
done
[[ "$DAYS" =~ ^[0-9]+$ ]] || { echo "--days must be a number" >&2; exit 1; }
[[ -z "$PEER" || "$PEER" =~ ^[0-9A-Za-z_-]+$ ]] || { echo "bad --peer" >&2; exit 1; }
[[ -r "$DB" ]] || { echo "no database at $DB (is the stack running? are you root?)" >&2; exit 1; }

WHERE="julianday(created_at) >= julianday('now', '-$DAYS days')"
[[ -n "$PEER" ]] && WHERE="$WHERE AND peer_id = '$PEER'"

SQL="
SELECT
  datetime(created_at, 'localtime')                                            AS start,
  CASE WHEN close_time > 0 THEN datetime(close_time, 'unixepoch', 'localtime') ELSE '' END AS end,
  CASE WHEN close_time > 0
       THEN printf('%02d:%02d:%02d',
              (close_time - CAST(strftime('%s', created_at) AS INTEGER)) / 3600,
              ((close_time - CAST(strftime('%s', created_at) AS INTEGER)) % 3600) / 60,
              (close_time - CAST(strftime('%s', created_at) AS INTEGER)) % 60)
       ELSE 'open/unknown' END                                                  AS duration,
  peer_id   AS customer_device,
  from_peer AS technician_id,
  from_name AS technician_name,
  ip        AS technician_ip,
  CASE type WHEN 0 THEN 'remote desktop' WHEN 1 THEN 'file transfer' WHEN 2 THEN 'port forward'
            WHEN 3 THEN 'camera' WHEN 4 THEN 'terminal' ELSE type END           AS kind
FROM audit_conns
WHERE $WHERE AND action = 'new'
ORDER BY created_at DESC;"

case "$FMT" in
  csv)   sqlite3 -readonly -header -csv "$DB" "$SQL";;
  json)  sqlite3 -readonly -json "$DB" "$SQL";;
  table) sqlite3 -readonly -header -column "$DB" "$SQL";;
esac
