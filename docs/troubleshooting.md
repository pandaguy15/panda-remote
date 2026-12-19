# Troubleshooting

Start with `sudo /opt/panda-remote/server/healthcheck.sh`. It checks most server-side failure points.

## Customer side

| Symptom | Cause / fix |
|---|---|
| "Windows protected your PC" (SmartScreen) | Unsigned or new build. *More info → Run anyway*. Long-term: sign the builds ([build-and-release.md](build-and-release.md)) |
| Download deleted / quarantined by AV | False positive: [av-false-positives.md](av-false-positives.md). Give the customer the SHA-256 from the portal |
| Status stays **"Connecting…"** / **"Not connected"** | The PC can't reach `remote.pandatechs.com` on TCP 21115-21117 / UDP 21116. Common at schools and police departments with strict egress. Ask IT to allow those ports, or set `ALWAYS_USE_RELAY=Y` (relay needs TCP 21116 + 21117 only) |
| Session code shows but technician gets "ID does not exist" | Customer is offline or blocked as above. Or the technician's app is not a Panda build (wrong key/server) |
| Technician gets "Key mismatch" / connection refused immediately | Client built with a different public key than the server has. Rebuild with the current `PANDA_RS_PUB_KEY`. Never regenerate the server key without rebuilding all clients |
| Accept prompt never appears | It only appears after the **correct** password. Check the customer read all 8 digits. Close and reopen for a new one if unsure |
| Black screen at UAC prompts / login screen | Expected for the portable **Support** app (not installed; Windows isolates the secure desktop). Use **Service** for that |
| Mac: "cannot be opened because the developer cannot be verified" | Unsigned macOS build. Right-click → Open, or grant Screen Recording / Accessibility in System Settings → Privacy & Security |

## Technician side

| Symptom | Fix |
|---|---|
| Can't sign in: "account locked" / "too many failed sign-ins" | Lockout after 5 failures (15 min) or 20 from one network (1 h). `sudo server/scripts/panda-admin.sh lock list`, then `lock clear --user NAME` or `--ip ADDR` |
| Can't sign in (other) | Account disabled (`panda-admin tech enable`), token expired, rustdesk-api's own ban (`API_BAN_THRESHOLD`; wait or restart `api`) |
| Unattended "Access denied: …" | See the table in [technician-guide.md](technician-guide.md) |
| Shared client address book missing | `panda-admin site grant <client> --group technicians`, then sign out and back in |
| "Failed to secure tcp: deadline has elapsed" on every connection once signed in | An upstream client build without our patch 0004 hook: it hands the sign-in token to hbbs and then waits for a key exchange the open-source hbbs never starts. Panda builds send no token to hbbs (`panda::rendezvous_token`); after an upstream merge, check that hook is still in `src/ui_session_interface.rs` |
| Device enroll refused "already enrolled from another machine" (409) | The ID is enrolled from a different PC (cloned image?). If it's legitimate: `panda-admin device forget ID`, then reinstall |
| Enrollment "too many failed enrollments from this address" (429) | Several bad/expired tokens from one site network. Wait 15 minutes or `panda-admin lock clear --ip ADDR`, and issue a fresh token |
| Unattended device stays "enrollment pending: server unreachable" | Caddy must route `/api/panda/*` to `audit` (our Caddyfile does). Check `curl https://remote.pandatechs.com/api/panda/rmm/devices` answers JSON, not a 404 page |
| Slow / laggy session | Probably relayed. Check UDP 21116 is open on both sides so peer-to-peer can work, and check the VM's bandwidth |

## Server

| Symptom | Fix |
|---|---|
| Caddy has no certificate | DNS must point at the VM, and port 80 must be open from the internet. `docker compose logs caddy` |
| `/_admin` returns 403 | Fail-closed allowlist. `sudo scripts/admin-allow.sh --check` shows what is configured. Add your public IP to `ADMIN_ALLOW_CIDRS` in `.env` and run `sudo scripts/admin-allow.sh`, or use the SSH tunnel (`ssh -L 8081:127.0.0.1:8081 …`, then `http://localhost:8081/_admin/`) |
| Admin sign-in says "too many failed sign-ins" | `panda-admin lock clear --admin-user admin` |
| Healthcheck: "BACKUP_AGE_RECIPIENTS empty" / backup failed | Re-run `install.sh` (creates the key pair), or put your own age public key in `.env`. `journalctl -u panda-remote-backup` |
| Healthcheck: "OFF-BOX COPY FAILED" | `BACKUP_RSYNC_TARGET` unreachable or its ssh key/host key changed. The local encrypted backup was still written |
| Lost the backup identity file | Existing backups can't be decrypted. Create a new key pair (`age-keygen`), set `BACKUP_AGE_RECIPIENTS`, run `backup.sh` now and store the new key offline |
| Portal shows the wrong version after a release | `sudo scripts/portal-release.sh list`; `sudo scripts/rollback.sh portal [VERSION]` |
| Bad server update | `sudo scripts/rollback.sh stack` (add `--with-data IDENTITY` if the database changed) |
| hbbr allows foreign clients | Must run with `-k _` (it does in our compose). hbbs enforces the key by default, hbbr does **not** without `-k _` |
| `panda-admin` "PANDA_SVC_ADMIN_PASSWORD not set" or "login failed" | Re-run `server/install.sh` (it recreates or resets the `panda-svc` account) |
| Audit report empty | Clients post to `PANDA_API_SERVER/api/audit/conn`: check `docker compose logs audit` and Caddy access log for `/api/audit` |
| `audit-verify.sh` reports BROKEN | Someone edited or removed log lines, or the disk failed. Restore `data/audit` from backup to compare. Treat it as a security incident for CJIS customers |
| Disk filling | `LOG_MAX_*` for container logs; lower `AUDIT_RETENTION_DAYS` only with care; old `/var/backups/panda-remote` copies |

## Build

| Symptom | Fix |
|---|---|
| `check-build-env.sh: PANDA_RS_PUB_KEY malformed` | Secret must be exactly the one-line content of `id_ed25519.pub` (44 chars, ends with `=`) |
| `git am` fails in apply.sh | Upstream changed: see [upstream-updates.md](upstream-updates.md) |
| vcpkg / aom build errors on Linux | Don't force system CMake (`VCPKG_FORCE_SYSTEM_BINARIES`). The builder image lets vcpkg fetch its own |
| pub get / git clone timeouts | Transient network. Re-run |
| `windows-smoke` fails | Download the `msi-smoke-logs` artifact. `1-install.log` / `2-upgrade.log` / `3-uninstall.log` are msiexec verbose logs (search for `Return value 3`); `calls.jsonl` shows what the service sent to the stand-in API; the snapshot folders hold the (redacted) service config after each step |
| `portal-bundle` fails | `check-release.py` names the missing or mismatching file: usually an artifact name changed in a build job |
| macOS job fails in a dry run | Expected while macOS is experimental; it doesn't block anything |

## Install, deploy and the ops watcher

| Symptom | Cause / fix |
|---|---|
| `install.sh` stops at preflight "DNS: … but this VM's public IP is …" | The A record points elsewhere (or still propagating). Fix DNS, wait for the TTL, re-run. Lab: `TLS_MODE="tls internal"` |
| "ADMIN_ALLOW_CIDRS is empty" | Required. Your office IP (`curl -4 ifconfig.me` from the office), or `none` for SSH-tunnel only |
| "SSH hardening skipped" | Run the installer as your own sudo user who logged in with an SSH key (not root, not a password). Add a key, log in with it, re-run |
| Locked out of SSH after install | Wait 10 minutes: an unconfirmed SSH change reverts itself. Then fix your key and re-run. Console access (provider web console) always works |
| `--confirm-ssh` says "same session" | Open a NEW ssh connection for it; that is the proof the key works |
| Watcher: `Cannot run panda-ops over SSH` | Key not authorized (`add-ops-key.sh --list`), `from=` doesn't match your current IP, or host key not in `known_hosts` |
| Deploy exit 75 "DEFERRED" | A technician session is active. Retry later, `--wait 30`, or `--security` for a security fix |
| Deploy exit 2 "protected files" | The change touches the installer/ops/deploy scripts: a person must deploy it (`sudo server/scripts/deploy.sh <tag>`) |
| Deploy exit 2 "not a descendant" | The server runs something newer. Use `rollback.sh stack` to go back instead |
| Deploy exit 1 "rolled back" | The new version failed health/connection checks and the old one is running again. `panda-ops deploy-log 3` shows why |
| Deploy exit 3 "ROLLBACK FAILED" | `sudo server/scripts/rollback.sh list` then `rollback.sh stack`; if that fails too, `restore.sh` the pre-deploy backup named in the log |
| install.sh: "panda-svc bootstrap failed: …" | On a fresh install it retries by itself; the text after the colon is rustdesk-api's answer. On a re-run: the admin password was changed in the UI. Put the new one in `ADMIN_PASSWORD` in `/root/panda-remote-secrets.txt` and re-run |

## Branding

| Problem | Fix |
|---|---|
| `/_admin/brand/` gives 403 | You are not on an `ADMIN_ALLOW_CIDRS` address (office IP changed?). Use the 8081 SSH tunnel (docs/branding.md) |
| Sign-in shows a picture with characters | rustdesk-api wants a captcha after repeated failed admin sign-ins from your address. Type the characters. A wrong guess shows a new picture |
| "This account may not change branding" | Only admins and the `technicians` group (`BRAND_GROUPS` in `.env`) may |
| "This account is temporarily locked…" | Too many failed sign-ins. Wait, or `panda-admin.sh lock clear --admin-user NAME` |
| Upload refused | The message says why: wrong type (only PNG/SVG/ICO), over 2 MB, too small, wrong shape (favicon must be square), or an SVG with a DOCTYPE. Re-export from your design tool |
| "the audit log is unavailable, nothing was changed" | panda-audit is down: `docker compose ps audit`, `healthcheck.sh`. Changes are refused until the audit log can record them |
| Old logo still showing | Reload once (pages are never cached, assets carry `?v=`). Check `panda-admin.sh branding show`. A shared link preview (Teams, Slack) may keep the old picture for days: that is their cache |
| Portal shows `{{` or no logo | `healthcheck.sh` flags it. Usually `data/branding` lost its owner: `sudo chown -R 65534:65534 /opt/panda-remote/server/data/branding && docker compose restart brand caddy` |
