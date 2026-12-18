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
| Can't sign in | Account disabled (`panda-admin tech enable`), token expired, IP banned after too many failures (`API_BAN_THRESHOLD`; wait or restart `api`) |
| Unattended "Access denied: …" | See the table in [technician-guide.md](technician-guide.md) |
| Shared client address book missing | `panda-admin site grant <client> --group technicians`, then sign out and back in |
| "Failed to secure tcp: deadline has elapsed" on every connection once signed in | An upstream client build without our patch 0004 hook: it hands the sign-in token to hbbs and then waits for a key exchange the open-source hbbs never starts. Panda builds send no token to hbbs (`panda::rendezvous_token`); after an upstream merge, check that hook is still in `src/ui_session_interface.rs` |
| Unattended device stays "enrollment pending: server unreachable" | Caddy must route `/api/panda/*` to `audit` (our Caddyfile does). Check `curl https://remote.pandatechs.com/api/panda/rmm/devices` answers JSON, not a 404 page |
| Slow / laggy session | Probably relayed. Check UDP 21116 is open on both sides so peer-to-peer can work, and check the VM's bandwidth |

## Server

| Symptom | Fix |
|---|---|
| Caddy has no certificate | DNS must point at the VM, and port 80 must be open from the internet. `docker compose logs caddy` |
| `/_admin` returns 403 | Your IP isn't in `ADMIN_ALLOW_CIDRS`. Edit `.env`, then `docker compose up -d caddy` |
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
