# Audit logging and retention (CJIS / FERPA)

## Design choice

We use **both** a small Panda service and the open-source **rustdesk-api**:

- **rustdesk-api** (lejianwen, MIT) provides technician logins, groups, address books and its own
  connection/file audit tables, with a web admin UI.
- **panda-audit** (`server/audit/`, Python standard library only) sits in front of rustdesk-api's audit
  endpoints. It adds what rustdesk-api lacks:
  - **mode** (attended / unattended), client/site, consent policy, device host name and session duration
    in one row per session;
  - a **tamper-evident** hash-chained log;
  - per-client notify-on-connect.
  It then forwards each event, so the admin UI shows the same history.

hbbs logs alone were rejected: they show rendezvous traffic, not who connected to whom, for how long, or with what mode.

The **customer-side** client sends the events. The client that is being controlled reports, so a technician
can't skip logging by using a modified viewer. Events are sent over HTTPS to `/api/audit/conn` and `/api/audit/file`.

## What is recorded

| Field | Source |
|---|---|
| start (TCP open), authorized time, end, **duration** | device events `new` / authorized / `close` |
| **mode** | `attended` (Support) or `unattended` (Service) |
| **technician** | rustdesk-api login name (unattended, from the server authorization) and the technician's RustDesk ID + display name |
| technician IP, device public IP | as seen by the server |
| **client ID** | device RustDesk ID (session code), host name, site/client tag |
| connection type | remote desktop, file transfer, port forward, view camera, terminal |
| consent policy | whether an Accept click was required |
| file transfers | path, direction, file/folder, technician |
| unattended decisions | enroll, authorize (allow or deny + reason), unenroll |
| admin actions | site/token/device/technician changes with the operator's login |
| logins | rustdesk-api `login_logs` (technician sign-ins, failures) |

Attempts that never got authorized (wrong password, customer clicked Dismiss) are kept too. Reports hide
them unless you pass `--all`.

**No screen recording.** Recording is disabled and locked in every build (`enable-record-session=N`,
`allow-auto-record-incoming/outgoing=N`). If a customer contract ever requires recording, it must be a
deliberate code change, reviewed, with storage and retention designed for it.

## Where it lives

```
server/data/audit/audit.db              SQLite: sessions, file_events, sites, devices, enroll_tokens, intents
server/data/audit/events-YYYY-MM.jsonl  append-only, hash-chained raw events (one line each)
server/data/api/rustdeskapi.db          rustdesk-api: audit_conns, audit_files, login_logs, users, address books
server/data/audit-archive/              CSV.gz + JSONL archives past retention
container logs                          Docker local driver, LOG_MAX_SIZE x LOG_MAX_FILES (default 50 MB x 20)
caddy access log                        server/data/caddy/logs/access.log (JSON, rolled)
```

## Reports

```bash
cd /opt/panda-remote/server
sudo ./scripts/audit-report.sh                       # last 30 days
sudo ./scripts/audit-report.sh --days 365 --csv > sessions-2026.csv
sudo ./scripts/audit-report.sh --site acme-isd --days 90
sudo ./scripts/audit-report.sh --tech zubair
sudo ./scripts/audit-report.sh --device 123456789 --all
```

## Tamper evidence

Each JSONL line stores `chain = sha256(previous chain + event)`. The current head is kept in the database.

```bash
sudo ./scripts/audit-verify.sh      # "OK: N events …" or the exact line that was edited/removed
```

For stronger guarantees, ship the JSONL files off-box daily (they are in the nightly backup), or forward them to the
customer's or your SIEM, and record the chain head somewhere outside the server (e.g. in a ticket).

## Retention

`AUDIT_RETENTION_DAYS` in `server/.env` (default **365**). The daily `panda-remote-audit-prune` timer:

1. Exports rows older than the retention to `data/audit-archive/*.csv.gz`, then deletes them. This covers panda-audit
   sessions and file_events, and rustdesk-api audit_conns, audit_files and login_logs.
2. Moves JSONL files older than the retention into the archive. Verify the chain **before** archiving if you need to prove continuity.
3. Deletes archives after one more retention period. With the default, data is online for 1 year and archived for another year.

Guidance (not legal advice; confirm with each customer's contract):

| Customer | Typical requirement | Suggested setting |
|---|---|---|
| CJIS (police, fire with CJI access, dispatch) | CJIS Security Policy 5.4.7: keep audit records **at least 1 year** | ≥ 365 (default) |
| FERPA (schools) | No fixed period. District policies often say 1–3 years for access logs | 365–1095 |
| SMB / municipal general | Contract / state records schedule | 365 |

Raising the value is safe at any time. Lowering it deletes data at the next prune run.
Minimum enforced: 30 days.

Backups (`/var/backups/panda-remote`, 30 kept) also contain the audit data. Include them in your
retention statement and copy them off-box to encrypted storage.

## Access to the logs

- Server: root/sudo only (`data/` is 700/750, `audit.db` is owned by the audit service user).
- Admin UI (`/_admin`, IP allowlisted): rustdesk-api's audit views.
- Provide customers with exports on request (`--site <client> --csv`), e.g. for a CJIS audit or a FERPA records request.
