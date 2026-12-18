# Security model

## Trust boundaries

| Party | Trusted for | Not trusted for |
|---|---|---|
| Our server (remote.pandatechs.com) | Brokering connections, relaying **encrypted** streams, storing unattended device passwords, authorizing unattended logins, audit | Seeing session content (end-to-end encrypted between the two clients) |
| Customer (attended) | Deciding whether a technician may connect, right now | — |
| Technician | Using the access the admin granted | Bypassing consent or audit (enforced on the customer's machine and the server) |
| The internet | nothing | — |

## Controls

**Network and keys**
- hbbs **and** hbbr run with `-k _`. Only clients built with our public key can register or relay.
- The key is compiled into the clients from a GitHub secret and never committed. Upstream RustDesk clients and other servers can't use our infrastructure.
- Only the RustDesk ports plus 80/443 are exposed. rustdesk-api and panda-audit are internal.
- The admin UI is IP-allowlisted. Web client, Swagger and self-registration are disabled.
- Caddy serves TLS (Let's Encrypt) with HSTS, a strict CSP on the portal, and no third-party scripts.

**Attended (Panda Remote Support)**
- 8-digit numeric one-time password, regenerated on every launch and held in memory only.
- **Password and then Accept**:
  - Upstream offers only password *or* click.
  - Our gate checks the password first. The customer is only asked to Accept after a correct password.
  - An Accept click before that is ignored. This stops "click Accept" social engineering by strangers who know the ID.
- Visible red session bar and Disconnect button. Closing the app ends everything. Idle disconnect after 30 minutes.
- Settings, server fields, installation, address book, account, TCP tunnelling, LAN discovery, direct IP
  access, remote config changes, auto-update from RustDesk servers and screen recording are all disabled
  and locked (`OVERWRITE_SETTINGS` / `HARD_SETTINGS`). A `custom.txt` is never honoured.

**Unattended (Panda Remote Service)**
- Per-device 32-character random password, generated on the device. It is stored salted and hashed on the device, and in plaintext **only** in the client's shared address book. Only signed-in technicians granted that client can read it.
- Server authorization on **every** login:
  - Requires the device token, a single-use 120-second intent from a signed-in technician (claimed atomically; using one also voids any other pending intent for that technician and device, so a leftover can never authorize a later connection) whose rustdesk-api account is enabled and granted the site, a device that isn't revoked, and a site that isn't disabled.
  - Fails closed if the server is unreachable.
- Consent per client:
  - On by default for every client.
  - Silent connect requires a recorded authorization (who, when, how), which is written to the audit chain.
- Revocation:
  - `device revoke` and `tech revoke` take effect on the next connection.
  - `tech revoke` also deletes the technician's login tokens.
  - Uninstalling un-enrolls the device and scrambles its password.
- Enrollment tokens are site-bound, expiring and use-limited, and stored only as SHA-256. The installer's copy is deleted after enrollment.

**Audit**: see [audit-logging.md](audit-logging.md). The record is made on the controlled machine and the server, is hash-chained, and is kept 1 year by default.

## Known limitations and recommendations

- **Attended sessions don't require a technician login.** Anyone with the Panda Technician (or any
  correctly-keyed) build, the 9-digit code, the 8-digit password *and* the customer's Accept click could connect.
  The customer's consent is the control, which is standard for attended support. If you want attended sessions tied to a
  technician account too, extend `technician_intent`/`authorize_unattended` to the Support edition (a small change in `src/panda.rs`).
- Technician accounts are protected by rustdesk-api passwords (ban after `API_BAN_THRESHOLD` failures).
  **CJIS 5.6.2.2 advanced authentication**: rustdesk-api supports OIDC login. Pointing it at
  Microsoft Entra ID or Google with MFA is the recommended next step for police customers.
- Session content is end-to-end encrypted between the two clients. The relay sees only ciphertext.
  Data in transit is TLS/NaCl. At-rest encryption of the server disk depends on the VM provider: enable it.
- Already-open sessions are not killed by a revoke. Close them from the customer side or the admin UI.
- A local Windows administrator on a managed PC can always uninstall or tamper with the service. That is expected.
- The device password is readable by every technician granted that client. Rotate it by reinstalling with a
  fresh token when a technician leaves on bad terms.

## Secrets inventory

| Secret | Where | Rotation |
|---|---|---|
| Server key pair | `server/data/keys/` (+ backups) | Only with a full client rebuild and redistribution |
| `PANDA_RS_PUB_KEY` | GitHub secret | Matches the server key |
| Admin password | `/root/panda-remote-admin.txt`, rustdesk-api | Change in the admin UI after install |
| `PANDA_SVC_ADMIN_PASSWORD` | `server/.env` (600) | Delete the line, re-run install.sh |
| Deploy SSH key | GitHub secret / `pandadeploy` authorized_keys | Replace both |
| Code-signing cert | GitHub secrets / HSM | Per CA |
| Enrollment tokens | shown once, hashed in `audit.db` | Expire automatically. `token revoke` |
| Device tokens | device SYSTEM config, hashed on server | Re-enroll |
