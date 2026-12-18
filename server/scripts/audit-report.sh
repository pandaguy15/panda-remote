#!/usr/bin/env bash
# Panda Remote session audit report (panda-audit database).
#
#   ./scripts/audit-report.sh                         last 30 days, table
#   ./scripts/audit-report.sh --days 365 --csv > sessions.csv
#   ./scripts/audit-report.sh --device 123456789      one customer device
#   ./scripts/audit-report.sh --site acme-isd         one client (unattended)
#   ./scripts/audit-report.sh --tech Zubair           one technician (name or ID)
#   ./scripts/audit-report.sh --all                   include never-authorized attempts
#
# Columns: start, end, duration, mode (attended/unattended), site, device ID,
# device hostname, technician ID/name/login/IP, connection type, consent policy.
# Times shown in the server's local time zone (TZ in .env).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
DB="data/audit/audit.db"
DAYS=30; FMT=table; WHERE_X=""; ALL=0
q() { printf "'%s'" "${1//\'/\'\'}"; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --days) DAYS="$2"; shift 2;;
    --csv) FMT=csv; shift;;
    --json) FMT=json; shift;;
    --device) WHERE_X+=" AND device_id = $(q "$2")"; shift 2;;
    --site) WHERE_X+=" AND site = $(q "$2")"; shift 2;;
    --tech) WHERE_X+=" AND (technician_name = $(q "$2") OR technician_id = $(q "$2") OR technician_login = $(q "$2"))"; shift 2;;
    --all) ALL=1; shift;;
    -h|--help) sed -n '2,15p' "$0"; exit 0;;
    *) echo "unknown arg $1" >&2; exit 1;;
  esac
done
[[ "$DAYS" =~ ^[0-9]+$ ]] || { echo "--days must be a number" >&2; exit 1; }
[[ -r "$DB" ]] || { echo "no database at $DB (stack running? root?)" >&2; exit 1; }
AUTH=""; [[ $ALL -eq 1 ]] || AUTH=" AND authorized_at IS NOT NULL"

SQL="
SELECT
  datetime(COALESCE(authorized_at, opened_at), 'localtime')            AS start,
  COALESCE(datetime(closed_at, 'localtime'), '')                        AS end,
  CASE WHEN duration_s IS NULL THEN 'open/unknown'
       ELSE printf('%02d:%02d:%02d', duration_s/3600, (duration_s%3600)/60, duration_s%60) END AS duration,
  COALESCE(mode, '')            AS mode,
  COALESCE(site, '')            AS site,
  device_id                     AS device,
  COALESCE(device_hostname, '') AS hostname,
  COALESCE(technician_id, '')   AS tech_id,
  COALESCE(technician_name, '') AS technician,
  COALESCE(technician_login, '') AS tech_login,
  COALESCE(technician_ip, '')   AS tech_ip,
  COALESCE(conn_type, CASE WHEN authorized_at IS NULL THEN 'not authorized' END) AS kind,
  CASE consent_policy WHEN 1 THEN 'accept required' ELSE 'silent' END AS consent
FROM sessions
WHERE julianday(opened_at) >= julianday('now', '-$DAYS days')$AUTH$WHERE_X
ORDER BY opened_at DESC;"

case "$FMT" in
  csv)   sqlite3 -readonly -header -csv "$DB" "$SQL";;
  json)  sqlite3 -readonly -json "$DB" "$SQL";;
  table) sqlite3 -readonly -header -column "$DB" "$SQL";;
esac
