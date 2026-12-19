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
sudo git clone https://github.com/pandaguy15/panda-remote.git /opt/panda-remote
cd /opt/panda-remote
sudo PANDA_DOMAIN=remote.pandatechs.com \
     ACME_EMAIL=it@pandatechs.com \
     ADMIN_ALLOW_CIDRS="203.0.113.10/32 198.51.100.0/24" \
     server/install.sh
```

Run it without the variables and it asks for them. **Log in as your own sudo user with an SSH key**
(not root), so the SSH hardening can be applied safely. `install.sh --help` lists every option.

What it does:

1. **Preflight**: root, Ubuntu 24.04, RAM (minimum 1.5 GB), free disk (minimum 10 GB), ports 80/443/21115–21119
   free, and **the DNS A record resolves to this VM's public IP** before Let's Encrypt is asked.
   Nothing is installed if a check fails.
   - `--preflight` runs only these checks.
   - Overrides: `SKIP_DNS_CHECK=1` and `FORCE=1`.
2. **Packages**: Docker + Compose, ufw, fail2ban, unattended-upgrades (security updates only, no automatic
   reboot), chrony, age, sqlite3, rsync, git and python3.
3. **Host**:
   - ufw allows only 22 (rate-limited), 80, 443, 443/udp, 21115–21119/tcp and 21116/udp. Extra rules someone added
     are reported, not deleted.
   - fail2ban jail for sshd (office networks never banned).
   - Time sync and UDP buffer sysctls.
4. **SSH hardening, without lockouts**: key-only, no root login, no passwords (`/etc/ssh/sshd_config.d/01-panda-remote.conf`).
   - It is applied only if the sudo user running the installer has a key in `authorized_keys` and has logged in
     with it.
   - It is applied with a **10-minute automatic revert**. Cancel the revert by running
     `install.sh --confirm-ssh` from a **new** SSH session; that proves the key works.
   - `HARDEN_SSH=no` skips this step.
5. **Configuration**:
   - `server/.env`; `ADMIN_ALLOW_CIDRS` is required and fail-closed (`none` = SSH tunnel only).
   - Random secrets: the admin password, the panda-svc service account and the backup key pair. They are
     generated once and written to **`/root/panda-remote-secrets.txt`** (root-only, 600). The credentials are
     printed **once**, on the run that created them.
   - rustdesk-api and panda-audit use SQLite files under `server/data/`, so there are no database passwords.
6. **Stack**: `hbbs` + `hbbr` (both `-k _`), `rustdesk-api`, `panda-audit` and Caddy (Let's Encrypt on first request).
7. **Users**:
   - `pandadeploy`: CI uploads, write-only rsync to `portal/downloads/`.
   - `pandaops`: the ops watcher; it can run `/usr/local/sbin/panda-ops` and nothing else. See
     [ops-watcher.md](ops-watcher.md).
8. **Timers**: healthcheck every 5 min, backup at 02:45, audit prune at 03:30, release prune.
9. **Verify**: the healthcheck plus a real rendezvous/relay connection test. Then a **PASS/FAIL summary** with next steps.

**Re-running is always safe** (repair/upgrade). Keys (`server/data/keys`) are never created over or
touched, and existing secrets are kept.

| Option | What it does |
|---|---|
| `--preflight` | Checks only |
| `--confirm-ssh` | Keep the SSH hardening (run from a second session) |
| `--converge` | Host files only. `deploy.sh` uses it; no packages, prompts or stack start |
| `--uninstall` | You type `UNINSTALL <domain>`. It takes an encrypted backup, then removes the stack, timers, `pandaops`/`pandadeploy`, panda-ops and the Panda ufw rules. **Keeps** `data/` (keys), `.env`, the secrets file and backups. SSH hardening and fail2ban stay |
| `--reset` | Like `--uninstall`, then **moves** `data/` and `.env` to `*.reset-<time>` (nothing is deleted). The next install creates a NEW server key, so every client must be rebuilt and every unattended PC reinstalled |

Tested on a throwaway Ubuntu 24.04 "VM" (systemd + sshd + Docker in a privileged container) by
`server/tests/vm-install-test.sh`, which CI also runs.

**Not covered by that test:**
- the real Let's Encrypt issuance and the DNS-match PASS (the lab has no public DNS);
- ufw on a real public NIC and cloud firewalls;
- persistence across a reboot.

Check those on the real VM: the summary must say PASS, then reboot it once and run `sudo server/healthcheck.sh`.

> **Docker and ufw:** ports published by Docker bypass ufw's INPUT rules. The stack publishes only
> the ports listed above, so this is the intended exposure. Keep any provider firewall consistent with it.

## 3. After install

```bash
cat /opt/panda-remote/server/data/keys/id_ed25519.pub   # -> GitHub secret PANDA_RS_PUB_KEY
sudo cat /root/panda-remote-secrets.txt                  # admin UI login, keys overview (root only)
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
| Deploy a local tag/commit | `sudo ./scripts/deploy.sh <ref>` (`--wait 30`, `--security`) |
| Roll the server back | `sudo ./scripts/rollback.sh stack` (`list`, `--to N`) |
| Repair the install | `sudo ./install.sh` (idempotent) |
| Ops watcher key | `sudo ./scripts/add-ops-key.sh "<pubkey>" --from <office IP>` · `--list` · `--remove` |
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
| `branding.tar` | portal logo/favicon (live set, last 5 sets, change history), see docs/branding.md |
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
sudo ./scripts/update.sh v1.0.1        # fetch from GitHub, then deploy.sh
sudo ./scripts/deploy.sh <tag|commit>  # deploy something already in the local repo (or shipped by the watcher)
sudo ./scripts/rollback.sh list        # the last 3 deploy snapshots
sudo ./scripts/rollback.sh stack       # back to the state before the last deploy (--to 2|3 for older)
sudo ./scripts/rollback.sh stack --with-data ~/panda-remote-backup-key.txt   # also restore that deploy's backup
```

`deploy.sh` (used by `update.sh` and the ops watcher):
1. Refuses if tracked files were edited on the VM, if the target is older than what runs (use `rollback.sh` for
   that), or, for the watcher, if the change touches the installer, ops or deploy scripts or systemd units.
2. Validates the new tree in a scratch worktree: compose config, Caddyfile, Python and shell syntax.
3. **Active technician sessions**: it defers (exit 75) unless `--wait MIN` sees them end, or `--security` is given.
4. Takes an encrypted `pre-deploy` backup (kept 90 days) and a snapshot of the commit, `.env` and exact image IDs
   in `data/deploy/releases/` (the last 3 are kept).
5. Checks out the target, runs `install.sh --converge`, pulls images, and restarts in stages: audit, api, caddy,
   hbbr, hbbs. Each one must come up.
6. Runs the healthcheck and a **real connection smoke test** (`ops/smoke_connect.py`: register, key check,
   punch-hole forwarding, relay pairing).
7. If step 5 or 6 fails, it **rolls back automatically** to the snapshot (code, `.env`, the same image IDs) and
   verifies it the same way.

Every outcome goes to `data/deploy/deploy-log.jsonl`:
- `deployed`, `noop`, `refused` and `deferred`;
- `rolled-back`;
- `rollback-failed` (exit 3: restore by hand with `rollback.sh stack`, or `restore.sh` and the backup).

Use `--with-data` only if the newer version changed a database format the older one can't read. It needs the
backup identity file.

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
