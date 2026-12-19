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
- The admin UI is IP-allowlisted and **fails closed**:
  - An empty or malformed `ADMIN_ALLOW_CIDRS` (or one broader than /16, loopback, or the Docker network) means nobody reaches it from the internet.
  - Break-glass access is a loopback-only listener reached through an SSH tunnel.
  - Web client, Swagger and self-registration are disabled.
- **Sign-in lockout** (panda_guard, in front of rustdesk-api):
  - 5 failed sign-ins lock that technician or admin account for 15 minutes (CJIS 5.5.3: at most 5 attempts, then at least 10 minutes).
  - 20 failures from one address lock the address for an hour.
  - Per-address rate limits apply.
  - Every failure and lockout is in the audit chain. An admin can lift a lock (`panda-admin lock clear`).
- **Enrollment lockout:** 10 failed enrollments from one address lock it for 15 minutes, so token guessing is impractical (tokens carry 192 bits of randomness anyway). The RMM hook has the same lockout.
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
  - Uninstalling un-enrolls the device and deletes its local state (ID, device token, password, policy). Upgrades keep it.
- Enrollment tokens are site-bound, expire after 1–90 days (default 14), are limited to 1–5000 uses (default 250) and are stored only as SHA-256.
  - The use count is claimed atomically, so parallel installs can never exceed it.
  - A use is refunded if the enrollment fails.
  - The installer's copy is deleted after enrollment, and again after an upgrade that passed it on the command line.
- An enrolled device ID can't be taken over from another machine: a second machine presenting the same ID is refused (409) until an admin runs `panda-admin device forget`.
- A device revoked by an admin stays revoked: reinstalling with a valid token does not bring it back. Only `device unrevoke` does.
- Revocation is checked on the server at every connection attempt, so it takes effect on the very next attempt. This is covered by `server/tests/integration.sh`.

**Audit**: see [audit-logging.md](audit-logging.md). The record is made on the controlled machine and the server, is hash-chained, and is kept 1 year by default.

## Known limitations and recommendations

- **Attended sessions don't require a technician login.** Anyone with the Panda Technician (or any
  correctly-keyed) build, the 9-digit code, the 8-digit password *and* the customer's Accept click could connect.
  The customer's consent is the control, which is standard for attended support. If you want attended sessions tied to a
  technician account too, extend `technician_intent`/`authorize_unattended` to the Support edition (a small change in `src/panda.rs`).
- Technician accounts are protected by rustdesk-api passwords plus the lockout above.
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
| Server key pair | `server/data/keys/` (+ encrypted backups) | Only with a full client rebuild and redistribution |
| Backup identity (age private key) | **offline only** (password manager + USB); `/root/panda-remote-backup-key.txt` until you move it | New key pair: put the new public key in `BACKUP_AGE_RECIPIENTS`; keep the old private key for old backups |
| `PANDA_RS_PUB_KEY` | GitHub secret | Matches the server key |
| Admin password | `/root/panda-remote-secrets.txt` (root-only), rustdesk-api | Change in the admin UI after install, then update the file |
| Ops watcher key | Seth's PC (`~/.ssh/panda-ops`), never the repo | Forced command `panda-ops` only, `from=` office IP; revoke with `add-ops-key.sh --remove` |
| `PANDA_SVC_ADMIN_PASSWORD` | `server/.env` (600) | Delete the line, re-run install.sh |
| Deploy SSH key | GitHub secret / `pandadeploy` authorized_keys | Replace both |
| Code-signing cert | GitHub secrets / HSM | Per CA |
| Enrollment tokens | shown once, hashed in `audit.db` | Expire automatically. `token revoke` |
| Device tokens | device SYSTEM config, hashed on server | Re-enroll |

## Backups

Nightly backups (`scripts/backup.sh`) contain the server private key and the unattended device passwords, so
they are encrypted with age to a public key whose private half lives **off the server**. A copy of the VM or of
the backup directory is useless without it. See [server-deploy.md](server-deploy.md#backups).

## Public repository

The repository is public because the AGPL requires the corresponding source to be. Before v0.6.0 the full git history was scanned
with gitleaks and trufflehog, plus manual pattern searches for keys, `.env` files, passwords, tokens, certificates and private IPs.
Nothing sensitive was found.

- `.gitignore` blocks keys, `.env*`, logs, databases and backups.
- `secret-scan.yml` re-runs gitleaks over the full history on every push.
- Only the server's **public** key is ever used at build time, through the `PANDA_RS_PUB_KEY` secret.
  `check-build-env.sh` rejects anything that isn't a 44-character public key.

## Ops watcher access (pandaops)

The watcher uses a separate SSH user, `pandaops`. Its key is installed with
`restrict,from="<office>",command="/usr/local/sbin/panda-ops"`:

- No shell, forwarding or terminal.
- Sudo is allowed for that one root-owned program only.

`panda-ops` offers fixed subcommands with validated arguments. All output is sanitized:
- IP addresses and device IDs are replaced by keyed HMAC tags.
- E-mail addresses, tokens and passwords are removed.
- Audit data is returned only as counts.

It never reads `data/keys` (only the public key), `.env` secrets, databases or backups.

**Deploys:**
- They are recorded, with their commit, on the server.
- A watcher deploy may not change the files that define the watcher's own privileges or the host's
  SSH and firewall; a person deploys those.
- Docker is root-equivalent, so a deploy can still change what the containers run. Treat the key
  like an admin credential: `from=` restriction, revoke with `add-ops-key.sh --remove`.

Details: [ops-watcher.md](ops-watcher.md).
