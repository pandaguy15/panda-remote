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

- **Back up `server/data/keys/` now**, off the server. If the key pair is lost, every client
  build must be rebuilt and redistributed.
- Admin UI: `https://remote.pandatechs.com/_admin/` (from an allowlisted IP).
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
| `ADMIN_ALLOW_CIDRS` | 127.0.0.1/32 | Space-separated CIDRs allowed to reach `/_admin` and `/api/admin` |
| `TLS_MODE` | (empty) | Empty = Let's Encrypt. `tls internal` for lab tests |
| `TZ` | America/Chicago | Log/report time zone |
| `ALWAYS_USE_RELAY` | N | `Y` forces all sessions through hbbr (predictable firewall path, more server bandwidth) |
| `AUDIT_RETENTION_DAYS` | 365 | Days of session/audit history kept online, then archived (see [audit-logging.md](audit-logging.md)) |
| `NOTIFY_WEBHOOK_URL` | (empty) | Default notify-on-connect webhook (Teams/Slack/n8n). Per-client override in panda-admin |
| `API_BAN_THRESHOLD` / `API_TOKEN_EXPIRE` | 10 / 72h | Login brute-force ban threshold, technician token lifetime |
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
| Backup now | `sudo ./scripts/backup.sh` → `/var/backups/panda-remote/` (copy off-box!) |
| Update images | edit versions in `.env`, then `sudo docker compose pull && sudo docker compose up -d` |
| Update this repo | `sudo git pull && sudo server/install.sh` |

### Restore from backup

```bash
sudo mkdir -p /tmp/restore && sudo tar -xzf panda-remote-YYYY-MM-DD.tar.gz -C /tmp/restore
cd /opt/panda-remote/server && sudo mkdir -p data/keys data/api data/audit
sudo cp -a /tmp/restore/keys/* data/keys/                 # same key = existing clients keep working
sudo cp /tmp/restore/rustdeskapi.db data/api/
sudo cp -a /tmp/restore/audit/* data/audit/ && sudo chown -R 65534:65534 data/audit
sudo cp /tmp/restore/env .env
sudo tar -C data -xf /tmp/restore/caddy.tar               # certificates (optional)
sudo ./install.sh
```

## 6. Healthcheck

`server/healthcheck.sh` checks:

- All containers are running and every port is listening.
- hbbs/hbbr are reachable and the key pair exists with the private key at mode 600.
- The portal and API answer, and `/webclient` is blocked.
- The TLS certificate has more than 14 days left and the disk is under 85% full.

The systemd timer runs it every 5 minutes and logs failures to the journal
(`journalctl -u panda-remote-healthcheck`). Hook that into your monitoring/RMM.
