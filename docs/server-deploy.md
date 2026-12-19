# Server deployment (remote.pandatechs.com)

Target: a fresh **Ubuntu 24.04** VM with a public IPv4 address. A small instance is enough (2 vCPU, 2–4 GB RAM, 40 GB disk). The relay (hbbr) carries session traffic only when a direct peer-to-peer
connection can't be made, so give it a link with good upload bandwidth.

## 1. Before you start

1. **DNS**: create an `A` record `remote.pandatechs.com → <VM public IPv4>`. Add an `AAAA` record only if
   the VM has working IPv6.
2. **Cloud/edge firewall** (if your provider has one in front of the VM), allow inbound:

   | Port | Proto | Service |
   |---|---|---|
   | 22 | tcp | SSH (restrict to your office IP if you can) |
   | 80 | tcp | HTTP → HTTPS redirect + Let's Encrypt HTTP-01 |
   | 443 | tcp + udp | Portal, API (HTTPS / HTTP/3) |
   | 21115 | tcp | hbbs NAT type test |
   | 21116 | tcp + **udp** | hbbs ID / rendezvous / hole punching |
   | 21117 | tcp | hbbr relay |
   | 21118, 21119 | tcp | hbbs/hbbr websocket (web clients; harmless if unused) |

   Nothing else. rustdesk-api (21114) and panda-audit (8080) stay on the internal Docker network.
3. Decide the **admin allowlist**: the public IP(s) of the Panda office or VPN (`ADMIN_ALLOW_CIDRS`).
   The rustdesk-api admin UI (`/_admin`) answers 403 to everyone else.

## 2. Install (one command)

```bash
sudo apt-get update && sudo apt-get install -y git
sudo git clone https://github.com/<org>/panda-remote.git /opt/panda-remote
cd /opt/panda-remote
sudo PANDA_DOMAIN=remote.pandatechs.com \
     ACME_EMAIL=it@pandatechs.com \
     ADMIN_ALLOW_CIDRS="203.0.113.10/32 198.51.100.0/24" \
     server/install.sh
```

`install.sh` is idempotent: re-run it after `git pull` or after editing `server/.env`. It:

1. Installs Docker (Ubuntu packages), ufw, sqlite3, rsync and jq.
2. Creates `server/.env` from `.env.example`.
3. Opens ufw for the ports above. SSH is rate-limited.
4. Starts `hbbs` + `hbbr` (both with `-k _`), `rustdesk-api`, `panda-audit` and Caddy. Caddy gets a Let's Encrypt certificate on first request.
5. Prints the **server public key**.
6. Sets a random rustdesk-api admin password in `/root/panda-remote-admin.txt`, and creates the
   `panda-svc` service account used for unattended enrollment.
7. Creates the restricted `pandadeploy` user that CI uses to upload binaries.
8. Enables systemd timers: healthcheck every 5 min, audit prune at 03:30, backup at 02:45.

> **Docker and ufw:** ports published by Docker bypass ufw's INPUT rules. The stack publishes only
> the ports listed above, so this is the intended exposure. Keep any provider firewall consistent with it.

## 3. After install

```bash
cat /opt/panda-remote/server/data/keys/id_ed25519.pub   # -> GitHub secret PANDA_RS_PUB_KEY
sudo cat /root/panda-remote-admin.txt                    # admin UI login
sudo /opt/panda-remote/server/healthcheck.sh             # all green?
```

- **Backup key: do this before anything else.** install.sh created an age key pair for the encrypted
  backups. The private half, `/root/panda-remote-backup-key.txt`, is the only thing that can decrypt
  them. Move it off the server (details in §6):
  ```bash
  sudo cat /root/panda-remote-backup-key.txt        # -> password manager + offline USB stick
  sudo /opt/panda-remote/server/scripts/backup.sh   # first backup now
  sudo /opt/panda-remote/server/scripts/restore.sh --verify \
       "$(ls -1t /var/backups/panda-remote/*.tar.age | head -n1)" /root/panda-remote-backup-key.txt
  sudo shred -u /root/panda-remote-backup-key.txt   # only after the verify passed and the key is stored
  ```
  If both the server key pair and every backup are lost, every client build must be rebuilt and redistributed,
  and every unattended PC reinstalled.
- Admin UI (allowlisted public IP, see §4, or the SSH tunnel below): `https://remote.pandatechs.com/_admin/`.
  1. Change the admin password.
  2. Create a group `technicians`.
  3. Create a user per technician (e.g. `seth`, `zubair`) in that group. Use strong passwords and enable 2FA where offered.
  4. Leave the `panda-svc` account alone.
- CI publishing key (see [build-and-release.md](build-and-release.md)):
  ```bash
  ssh-keygen -t ed25519 -N '' -C panda-remote-ci -f ./panda-ci     # on your workstation
  sudo /opt/panda-remote/server/scripts/add-deploy-key.sh "$(cat panda-ci.pub)"
  ssh-keyscan remote.pandatechs.com                                # -> secret DEPLOY_KNOWN_HOSTS
  ```
  The key can only write into `portal/downloads/` (rrsync, write-only, no shell).

## 4. Configuration (`server/.env`)

| Variable | Default | Meaning |
|---|---|---|
| `PANDA_DOMAIN` | remote.pandatechs.com | Public name: Caddy site, hbbs `-r` relay address |
| `ACME_EMAIL` | it@pandatechs.com | Let's Encrypt account email |
| `ADMIN_ALLOW_CIDRS` | (empty) | Public IPs/CIDRs allowed to reach `/_admin` and `/api/admin`. **Fail-closed**: empty or invalid = nobody (403). After a change run `sudo scripts/admin-allow.sh` |
| `TLS_MODE` | (empty) | Empty = Let's Encrypt. `tls internal` for lab tests |
| `TZ` | America/Chicago | Log/report time zone |
| `ALWAYS_USE_RELAY` | N | `Y` forces all sessions through hbbr (predictable firewall path, more server bandwidth) |
| `AUDIT_RETENTION_DAYS` | 365 | Days of session/audit history kept online, then archived (see [audit-logging.md](audit-logging.md)) |
| `NOTIFY_WEBHOOK_URL` | (empty) | Default notify-on-connect webhook (Teams/Slack/n8n). Per-client override in panda-admin |
| `API_BAN_THRESHOLD` / `API_TOKEN_EXPIRE` | 10 / 72h | rustdesk-api's own ban threshold, technician token lifetime |
| `GUARD_LOGIN_USER_FAILS` / `_WINDOW` / `_LOCK` | 5 / 900 / 900 | Account lockout: N failed sign-ins within WINDOW s lock the account for LOCK s (technicians and admin UI) |
| `GUARD_LOGIN_IP_FAILS` / `_WINDOW` / `_LOCK` | 20 / 3600 / 3600 | Address lockout across accounts (password spraying) |
| `GUARD_ENROLL_IP_FAILS` / `_WINDOW` / `_LOCK` | 10 / 900 / 900 | Address lockout for failed enrollments (token guessing) |
| `GUARD_LOGIN_RATE`, `GUARD_ENROLL_RATE`, `GUARD_PANDA_RATE` | 20 / 120 / 600 | Requests per minute per address (sign-in / enrollment / other device calls) |
| `BACKUP_AGE_RECIPIENTS` | generated | age public key(s) the nightly backup is encrypted to |
| `BACKUP_DIR` / `BACKUP_KEEP` | /var/backups/panda-remote / 30 | Where backups go, how many daily ones to keep |
| `BACKUP_RSYNC_TARGET` / `BACKUP_SSH_KEY` | (empty) / /root/.ssh/panda-backup | Optional off-box copy after every backup (`user@nas:/path/`) |
| `RELEASES_KEEP` | 3 | Client releases kept on the portal for rollback (min 2) |
| `PANDA_SVC_ADMIN_PASSWORD` | generated | Service account for unattended enrollment (do not change by hand) |
| `PANDA_INTENT_TTL` | 120 | Seconds a technician's connect intent is valid |
| `PANDA_RMM_TOKEN` | (empty) | Enables the read-only RMM inventory API (see [unattended.md](unattended.md)) |
| `RUSTDESK_SERVER_VERSION`, `RUSTDESK_API_VERSION`, `CADDY_VERSION`, `PYTHON_IMAGE_VERSION` | pinned | Image versions. Bump deliberately |

Apply changes with `cd /opt/panda-remote/server && sudo docker compose up -d`, or re-run `install.sh`.

## 5. Operations

| Task | Command (in `/opt/panda-remote/server`) |
|---|---|
| Status | `sudo ./healthcheck.sh` · `sudo docker compose ps` |
| Logs | `sudo docker compose logs -f hbbs hbbr api audit caddy` |
| Session report | `sudo ./scripts/audit-report.sh --days 30` (`--csv`, `--site`, `--tech`, `--device`) |
| Verify audit log integrity | `sudo ./scripts/audit-verify.sh` |
| Unattended clients/devices/technicians | `sudo ./scripts/panda-admin.sh --help` |
| Locked-out technician | `sudo ./scripts/panda-admin.sh lock list` · `lock clear --user zubair` (`--admin-user`, `--ip`) |
| Change who reaches the admin UI | edit `ADMIN_ALLOW_CIDRS` in `.env`, then `sudo ./scripts/admin-allow.sh` |
| Backup now | `sudo ./scripts/backup.sh` (encrypted, `/var/backups/panda-remote/`) |
| Update the server | `sudo ./scripts/update.sh` (newest tag) or `sudo ./scripts/update.sh v1.0.1` |
| Roll the server back | `sudo ./scripts/rollback.sh stack` |
| Roll the download portal back | `sudo ./scripts/rollback.sh portal` (see [build-and-release.md](build-and-release.md)) |

### Admin UI access

The admin UI (`/_admin`, `/api/admin/*`) is **closed unless you open it**:

- `ADMIN_ALLOW_CIDRS` holds your office/VPN public IPs, e.g. `"203.0.113.10/32"`.
- `scripts/admin-allow.sh` validates the value and writes the Caddy allowlist.
  - An empty value closes the admin UI to the internet.
  - An invalid value (typo, `0.0.0.0/0`, anything broader than /16, private Docker or loopback ranges) also closes it; the script exits 1 and the healthcheck reports it.
  - It never fails open.
- **Break-glass, no static IP needed:** an SSH tunnel to the admin listener that only exists on the VM's loopback:
  ```bash
  ssh -L 8081:127.0.0.1:8081 you@remote.pandatechs.com     # then open http://localhost:8081/_admin/
  ```
- Don't publish an AAAA (IPv6) record for the domain. Docker forwards IPv6 connections with the gateway address, which the allowlist rejects by design, so IPv6 users would be locked out.

### Backups

`scripts/backup.sh` runs nightly at 02:45 (systemd timer). It writes
`/var/backups/panda-remote/panda-remote-YYYY-MM-DD.tar.age`, keeps 30, and contains:

| Item | Why |
|---|---|
| `data/keys/` | server key pair: **losing it orphans every deployed client** |
| `rustdeskapi.db` (consistent SQLite copy) | technicians, groups, address books including the unattended device passwords |
| `audit.db` + `events-*.jsonl` | session log, enrollment state, tamper-evident hash chain |
| `.env` | configuration, service-account password |
| `caddy.tar` | TLS certificates and ACME account |
| `MANIFEST`, `SHA256SUMS` | when/where/which commit/which public key; per-file checksums |

- Encrypted with [age](https://age-encryption.org) to `BACKUP_AGE_RECIPIENTS`. The script refuses to write an unencrypted backup.
- Plaintext only ever exists in a private tmpfs directory while the archive is built.
- Once the identity file is off the server, a stolen VM or a stolen backup does not expose the keys or the device passwords.
- **Off-box copy (strongly recommended):** set `BACKUP_RSYNC_TARGET=backup@nas.example:/srv/panda-remote/` (and an
  ssh key in `/root/.ssh/panda-backup`). The copy runs after every backup, and a failed copy fails the timer.
  Alternatively, pull `/var/backups/panda-remote/` from your backup system.
- Add a second recipient (e.g. a YubiKey or a colleague's age key) to `BACKUP_AGE_RECIPIENTS`, space separated,
  so either key can restore.
- The healthcheck warns when the newest backup is older than 30 hours, or when the identity file is still on the server.

### Restore from backup

```bash
# check a backup without changing anything (do this monthly)
sudo ./scripts/restore.sh --verify /var/backups/panda-remote/panda-remote-2027-01-31.tar.age ~/panda-remote-backup-key.txt

# full restore onto this server (keys, address book, audit, certificates)
sudo ./scripts/restore.sh BACKUP.tar.age IDENTITY_FILE            # asks before stopping the stack
sudo ./scripts/restore.sh BACKUP.tar.age IDENTITY_FILE --with-env # also replace .env

# rebuilt VM: run install.sh first (same PANDA_DOMAIN), then
sudo ./scripts/restore.sh BACKUP.tar.age IDENTITY_FILE --with-env
```

- restore.sh decrypts into tmpfs, verifies every checksum, stops the stack, and moves the current data to `data.pre-restore-<time>/`; nothing is deleted.
- It then puts the backup in place with the right owners, starts the stack and runs the healthcheck.
- Restoring the **same key pair** is what lets every deployed client and unattended PC reconnect without changes.

### Updating and rolling back the server

```bash
sudo ./scripts/update.sh v1.0.1      # backup -> record -> checkout -> install.sh -> healthcheck
sudo ./scripts/rollback.sh stack     # back to the commit + .env that ran before the last update
sudo ./scripts/rollback.sh stack --with-data ~/panda-remote-backup-key.txt   # also restore the pre-update backup
```

- update.sh refuses to run if tracked files were edited on the VM.
- It takes an encrypted `pre-update` backup (kept 90 days) and logs every step to `data/deploy/history`.
- Use `--with-data` only if the newer version changed a database format the older one can't read. It needs the backup identity file.

## 6. Healthcheck

`server/healthcheck.sh` checks:

- All containers are running and every port is listening.
- hbbs/hbbr are reachable and the key pair exists with the private key at mode 600.
- The portal and API answer, and `/webclient` is blocked.
- The TLS certificate has more than 14 days left and the disk is under 85% full.
- The admin allowlist is valid and matches `.env`.
- The newest encrypted backup is less than 30 hours old, and the backup identity file is no longer on the server.
- At least two client releases are kept for rollback.

The systemd timer runs it every 5 minutes and logs failures to the journal
(`journalctl -u panda-remote-healthcheck`). Hook that into your monitoring/RMM.
