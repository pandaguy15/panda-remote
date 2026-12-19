# Production: what is deployed where

The state of the live server. It holds **no secret values**: credentials live only in the
root-only files named below. Update this file whenever the server is rebuilt or moved.

## Server

| | |
|---|---|
| Hostname | `remote.pandatechs.com` (Cloudflare DNS, A record, **DNS-only / grey cloud**: the RustDesk ports must not be proxied) |
| Machine | Ubuntu 24.04.5 LTS VM, 2 vCPU, ~4 GB RAM, 28 GB disk. 40 GB recommended as audit logs and releases grow |
| Repo checkout | `/opt/panda-remote`, owned by root; deploy with `update.sh` (below), not `git pull` |
| Installed | 2026-12-18 with `server/install.sh` (one-command install), result PASS. Re-checked after a reboot: `healthcheck.sh` HEALTHY |
| TLS | Let's Encrypt via Caddy, renewed automatically. The ACME contact is the NOC role address |
| Admin UI allowlist | `ADMIN_ALLOW_CIDRS` = the office's public address only (one /32), set in `/opt/panda-remote/server/.env`, not in git. Change: edit `.env`, then `sudo server/scripts/admin-allow.sh` |
| Break-glass admin | `ssh -L 8081:127.0.0.1:8081 panda@remote.pandatechs.com`, then http://localhost:8081/_admin/ |
| SSH | Key-only, no root login, no passwords (install.sh hardening, confirmed from a second session). ufw opens only 22 (rate-limited), 80, 443 tcp/udp, 21115–21119 tcp, 21116 udp. fail2ban sshd jail on |
| Timers | `panda-remote-healthcheck`, `-backup` (daily), `-audit-prune`, `-release-prune` |

## Versions

The deploy history is on the server: `sudo /opt/panda-remote/server/scripts/rollback.sh list`.

| Date | Server version | How |
|---|---|---|
| 2026-12-18 | v0.7.0 | `install.sh` (first install) |
| 2026-12-18 | server-v0.7.1 (commit 90d0c4e) | `update.sh`: `panda-admin group add / tech add / tech list` |
| 2026-12-19 | server-v0.8.0 | `update.sh`: **failed and rolled itself back** (the running deployer could not start the new `brand` service). Production stayed healthy |
| 2026-12-19 | **server-v0.8.1** (live) | Deployer fixed to start services a release adds. Deployed once by a supervised script with the same steps as `deploy.sh` (session check, encrypted backup, snapshot, staged restart, health + connection test 7/7, auto-rollback), because the running deployer still had the bug. Use `update.sh` from now on |

Client release on the portal: **none yet**. The first one is `v1.0.0`, which Seth tags after
the CI dry run and the spare-PC test.

## Accounts

| Who | What | Where the password is |
|---|---|---|
| `admin` | rustdesk-api administrator (admin UI, branding page) | VM: `/root/panda-remote-secrets.txt` (root, 600). Seth's PC: `~/panda-remote-secrets/server-secrets.txt` (600) |
| `panda-svc` | Service account panda-audit uses (enrollment, address book). Do not delete or change it in the UI | `PANDA_SVC_ADMIN_PASSWORD` in `/opt/panda-remote/server/.env` (root, 600) |
| `seth`, `zubair` | Technicians, group `technicians` | **Temporary** passwords: VM `/root/panda-remote-technicians.txt`, Seth's PC `~/panda-remote-secrets/technicians-temp-passwords.txt` (both 600). rustdesk-api cannot force a change at first sign-in, so each person changes theirs in the admin UI (top-right menu → change password), then delete both files |

## Keys

| Key | Purpose | Where |
|---|---|---|
| Server key pair (`id_ed25519`) | Identifies the server. Clients built with the public half connect only here (`-k _`) | VM `server/data/keys/` (never in git). Public half: GitHub secret `PANDA_RS_PUB_KEY`. Encrypted copy: `~/panda-remote-secrets/panda-remote-keys-20261218.tar.age` on Seth's PC (**move it off that PC**) |
| Backup key (age) | Decrypts the daily backups | Private half: VM `/root/panda-remote-backup-key.txt` (**move off the server, then delete it there**) and `~/panda-remote-secrets/backup-identity-age.txt`. Public half: `BACKUP_AGE_RECIPIENTS` in `.env` |
| CI deploy key (`pandadeploy`) | GitHub Actions uploads releases (rsync into `portal/downloads` only) | GitHub secret `DEPLOY_SSH_KEY`; local copy `~/panda-remote-secrets/panda-ci-deploy` |
| Ops watcher key (`pandaops`) | `ops/watch.py` / Claude Code: status, sanitized logs, deploy, rollback (forced command) | Seth's PC `~/.ssh/panda-ops`; authorized from the office address only |

## Backups

- **Daily**, encrypted with age, at `/var/backups/panda-remote/`. Contents: keys, rustdesk-api
  DB, audit DB and log, Caddy certs, portal branding, `.env`. There is also a backup before
  every deploy.
- **Off-site copy**: not configured yet. Set `BACKUP_RSYNC_TARGET` in `.env` (see
  docs/server-deploy.md). Until then, a lost VM means losing everything since the last copy you
  pulled by hand.
- **Restore test**: `sudo server/scripts/restore.sh --verify BACKUP.tar.age IDENTITY_FILE`, monthly.

## GitHub

- Public repository `github.com/pandaguy15/panda-remote` (AGPL-3.0 source offer, linked from the portal).
- Secrets: `PANDA_RS_PUB_KEY`, `DEPLOY_SSH_KEY`, `DEPLOY_KNOWN_HOSTS`. Not set yet (no
  certificate): `WINDOWS_CERT_PFX_BASE64` and `WINDOWS_CERT_PASSWORD`.

## Routine commands (on the VM)

```bash
sudo /opt/panda-remote/server/scripts/update.sh server-vX.Y.Z   # deploy a tag (backup, staged restart, health + connection test, auto-rollback)
sudo /opt/panda-remote/server/scripts/rollback.sh list | stack   # previous deploys / undo the last one
sudo /opt/panda-remote/server/healthcheck.sh                     # health
sudo /opt/panda-remote/server/scripts/audit-report.sh --days 7   # who connected where
```
