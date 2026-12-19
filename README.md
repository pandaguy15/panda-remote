# Panda Remote

Panda Technologies' self-hosted remote support system, built on
[RustDesk](https://github.com/rustdesk/rustdesk) (AGPL-3.0) and the open-source
[rustdesk-server](https://github.com/rustdesk/rustdesk-server). One client codebase, three builds:

| Build | Who runs it | What it does |
|---|---|---|
| **Panda Remote Support** (`PandaRemoteSupport.exe`) | Customer, from https://remote.pandatechs.com | **Attended**, the default. Portable, no install, no admin. Shows a 9-digit session code and an 8-digit one-time password. Every connection needs the password **and** an Accept click. Closing the window ends everything. |
| **Panda Remote Service** (`PandaRemoteService.msi`) | Managed clients, deployed by RMM/GPO | **Unattended** (Phase 7). Windows service: starts at boot and works at the login screen and UAC prompts. Long random per-device password kept only in our address book. Each connection needs a signed-in, authorized technician, checked by the server. Consent prompt per client policy. |
| **Panda Remote Technician** (`PandaRemoteTechnician.exe`) | Panda technicians (Seth, Zubair) | Outgoing only. Address book, recent sessions, sign-in. |

Customers are schools (FERPA), police/fire/municipalities (CJIS) and SMBs. Consent, least
privilege and a tamper-evident session log are defaults, not options.

## Architecture

```
  Customer PC                                remote.pandatechs.com  (Ubuntu 24.04, Docker)
 ┌──────────────────────────┐              ┌──────────────────────────────────────────────────┐
 │ Panda Remote Support     │  21116 tcp/udp│  hbbs  (rendezvous/ID, -k _ : our key only)      │
 │  code 123 456 789        │──────────────▶│  hbbr  (relay, -k _)              21117 / 21119  │
 │  OTP  8 digits + Accept  │◀─ ─ relay ─ ─▶│                                                   │
 │                          │               │  Caddy :443 (auto TLS)                            │
 │ or Panda Remote Service  │  https 443    │   /                -> portal (static, no tracking)│
 │  (installed, unattended) │──────────────▶│   /downloads/*     -> binaries + SHA256SUMS       │
 │   enroll / authorize     │               │   /api/audit/*     -> panda-audit ─┐              │
 └──────────────────────────┘               │   /api/panda/*     -> panda-audit  │ forwards     │
            ▲                               │   /api/*           -> rustdesk-api ◀┘             │
            │ remote session                │   /_admin          -> rustdesk-api (IP allowlist) │
            │ (end-to-end encrypted)        │   /brand/*         -> live logo/favicons (?v=)    │
            │                               │   /_admin/brand    -> panda-brand (IP allowlist)  │
 ┌──────────┴───────────────┐  https 443    │  panda-audit: session log (SQLite + hash-chained  │
 │ Panda Remote Technician  │──────────────▶│   JSONL), unattended enrollment/authorization,    │
 │  sign-in, address book   │  21116/21117  │   notify-on-connect webhooks, RMM hook            │
 └──────────────────────────┘               │  rustdesk-api: technician logins, groups, per-    │
                                            │   client address books (device passwords)         │
                                            │  panda-brand: portal logo/favicon, changeable at  │
                                            │   runtime (upload, validate, generate, audit)     │
   GitHub Actions ─ build/sign ─ rsync ────▶│  /downloads (restricted 'pandadeploy' SSH key)    │
                                            │                                                   │
   Ops watcher (Claude Code on Seth's PC)   │  'pandaops' SSH key: forced command panda-ops     │
    ops/watch.py ─ checks ─ ssh ───────────▶│   (sanitized status/logs/security counts,         │
    fix loop ─ tests ─ git bundle ─ deploy ▶│    deploy.sh: backup, snapshot, staged restart,   │
    reports: docs/ops-reports/              │    health + connection test, auto-rollback)       │
                                            └──────────────────────────────────────────────────┘
```

**Attended flow.**
1. The customer downloads and runs Support and reads the code and password to the technician.
2. The technician enters them in the Technician app.
3. The client checks the password **first**. Only then does the customer see the Panda Accept prompt.
4. While connected, a red "Panda Technologies remote session" bar and a Disconnect button stay visible.
5. Closing the app ends the session and discards the password.

**Unattended flow (Phase 7).**
1. The MSI runs with `SITE=` and `ENROLL_TOKEN=`.
2. On first start the service generates a 32-character random password and enrolls with the server.
3. The password goes into that client's shared address book and nowhere else. The device keeps only a device token.
4. A technician signs in to the Technician app, which posts a single-use connect intent, then connects.
5. The device verifies the password, then asks the server to authorize the login. The server checks the technician login, site access, revocation and client policy.
6. The customer is asked to Accept when the client's policy requires it. This is the default, and is always on for schools, police and municipalities unless their written authorization is recorded.
7. If the server can't be reached, the device refuses the connection (fail closed).

## Repository

```
server/            Docker Compose stack, Caddyfile, install.sh, healthcheck, panda-audit service
                   (+ sign-in/enrollment lockout), panda-admin CLI, systemd timers
  scripts/           admin-allow (fail-closed admin allowlist), backup/restore (age-encrypted),
                     deploy (snapshot, staged restart, auto-rollback), update/rollback,
                     portal-release (keep + roll back client releases), add-ops-key, audit tools
  ops/               panda-ops (the pandaops user's only command), smoke_connect.py (real connection test)
  tests/             run-all.sh (the full suite), integration.sh (real stack + attack probes),
                     vm-install-test.sh (install.sh + ops on a throwaway Ubuntu 24.04 VM), unit tests
client/            RustDesk fork as a patch set (rebase-friendly)
  UPSTREAM           pinned RustDesk tag + commit
  patches/           0001 core hooks, 0002 Flutter UI hooks, 0003 product metadata, 0004 unattended, 0005 macOS bundle path
  overlay/           Panda-only files copied into the tree (src/panda.rs, flutter/lib/panda/*)
  branding/logo.png  THE client logo (every icon comes from it): scripts/set-client-logo.sh
  installer/         MSI customisation (Panda Remote Service) + smoke/ (install/upgrade/uninstall test)
  scripts/           apply.sh, build-steps.sh, docker-build-linux.sh, sign-windows.ps1, …
  docker/            Linux builder image
portal/            remote.pandatechs.com static site (index, source/AGPL page) + scripts/ to stage
                   and verify releases (SHA256SUMS, manifest, links)
ops/               ops watcher (runs on Seth's PC): watch.py, WATCHER-PROMPT.md (fix-loop rules for
                   Claude Code), classify-change / release-server-fix / deploy-fix
docs/              guides (below); ops-reports/ (watcher reports); PENDING-CLIENT-RELEASE.md
.github/workflows/ client-build.yml (build, dry run, MSI smoke test, sign, publish),
                   server-ci.yml (lint, validate, integration tests), secret-scan.yml (gitleaks)
NOTICE             upstream attribution + every file Panda changed (AGPL §5)
```

## Quick start

**Server**: a fresh Ubuntu 24.04 VM with the DNS A record already pointing at it. Log in as your own sudo user
with an SSH key, then run one command:

```bash
git clone <this repo> /opt/panda-remote && cd /opt/panda-remote
sudo PANDA_DOMAIN=remote.pandatechs.com ACME_EMAIL=it@pandatechs.com \
     ADMIN_ALLOW_CIDRS="203.0.113.10/32" server/install.sh
```

What it does:
- Preflight: OS, RAM, disk, ports, and that DNS points here.
- Installs Docker, ufw, fail2ban, automatic security updates and chrony.
- Hardens SSH: confirm from a second session, or it reverts after 10 minutes.
- Generates every secret into a root-only file.
- Starts the stack and installs the backup timer and the ops user.
- Runs a health and connection test, then prints a **PASS/FAIL** summary. It also prints the server public key, for
  the GitHub secret `PANDA_RS_PUB_KEY`.

Re-running it is safe. `--uninstall` and `--reset` take a backup first.
Details: [docs/server-deploy.md](docs/server-deploy.md).

**Ops watcher** (optional, recommended):
1. Authorize a key with `server/scripts/add-ops-key.sh`.
2. Run `python3 ops/watch.py`, or ask Claude Code to "run the ops watcher per ops/WATCHER-PROMPT.md".
3. It checks the server, fixes server-side bugs and deploys them with auto-rollback. Client fixes wait in
   `docs/PENDING-CLIENT-RELEASE.md`.

See [docs/ops-watcher.md](docs/ops-watcher.md).

**Clients.** First run the workflow by hand with **dry_run** on (the default): it builds everything and smoke-tests
the MSI (install → upgrade → uninstall) and the portal bundle, with no secrets and no publishing. Then push a tag
(`git tag v1.0.0 && git push --tags`). CI builds Support, Technician and Service, signs them if a certificate is
configured, publishes them to `/downloads` (keeping the previous releases for one-command rollback) and creates a
GitHub Release.
Details: [docs/build-and-release.md](docs/build-and-release.md).

**Local Linux build** (Docker, about 10 GB builder image):

```bash
cp client/panda.env.example client/panda.env   # fill in server + key
client/scripts/docker-build-linux.sh           # -> dist/panda-remote-support-<ver>-linux-x86_64.tar.gz
```

## Branding

Two logos, changed two ways (details: [docs/branding.md](docs/branding.md)):

- **Portal logo and favicon**: any time, no code change, no deploy. Admin page
  `https://remote.pandatechs.com/_admin/brand/` (office IP + admin/technician sign-in), or
  `sudo server/scripts/panda-admin.sh branding set-logo FILE | set-favicon FILE | reset`. PNG, SVG
  (sanitized) or ICO. Every favicon size, the web manifest and the social-preview image are
  generated from one upload and live at once. Every change is in the audit log.
- **Client program logo**: compiled into the programs. `client/scripts/set-client-logo.sh FILE`
  regenerates every icon (exe, tray, MSI, macOS, Linux, in-app) for review and queues a
  **client release** in `docs/PENDING-CLIENT-RELEASE.md`. It goes out only when Seth tags it.
  The admin page shows which logo the published client has, so you can see when the two differ.

## Documentation

| Guide | |
|---|---|
| [docs/server-deploy.md](docs/server-deploy.md) | One-command install (preflight, hardening, SSH confirm, uninstall/reset), firewall, TLS, admin allowlist, encrypted backup/restore, deploy/update/rollback, healthcheck |
| [docs/ops-watcher.md](docs/ops-watcher.md) | The pandaops key, the watcher, reports, the fix loop, auto-deploy with rollback, scheduling |
| [docs/PENDING-CLIENT-RELEASE.md](docs/PENDING-CLIENT-RELEASE.md) | Client fixes waiting for Seth's approval, and how to approve one |
| [docs/technician-guide.md](docs/technician-guide.md) | Connecting with code + password, sign-in, address book, unattended devices |
| [docs/unattended.md](docs/unattended.md) | Phase 7: clients/sites, enrollment tokens, silent MSI install and updates (RMM/GPO), policies, revoke, uninstall, RMM API hook |
| [docs/build-and-release.md](docs/build-and-release.md) | CI, dry run, MSI smoke test, what CI can't prove, versions, release rollback, code signing |
| [docs/av-false-positives.md](docs/av-false-positives.md) | Antivirus false-positive checklist |
| [docs/audit-logging.md](docs/audit-logging.md) | What is logged, reports, retention, tamper evidence, CJIS/FERPA notes |
| [docs/upstream-updates.md](docs/upstream-updates.md) | Moving to a new RustDesk release |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Common problems |
| [docs/security.md](docs/security.md) | Security model and hardening decisions |
| [docs/SETH-CHECKLIST.md](docs/SETH-CHECKLIST.md) | **What Seth must do** before go-live |
| [docs/production.md](docs/production.md) | What is deployed: server, versions, where credentials, keys and backups live (no secret values) |
| [docs/branding.md](docs/branding.md) | Portal logo/favicon (runtime, admin page) vs client logo (build time) |

## License

AGPL-3.0, the same as RustDesk. See [LICENSE](LICENSE). [NOTICE](NOTICE) credits the upstream
projects (RustDesk, rustdesk-server, rustdesk-api, Caddy) and lists every upstream file Panda Technologies changed
and why. `apply.sh` copies it into the patched source tree as `PANDA-NOTICE`. The client shows an "Open-source licenses"
notice, and the portal links to the corresponding source ([portal/source.html](portal/source.html)).
Anyone who receives a binary must be able to get the source of that exact version. Keep this repository public, or
otherwise provide it.
