# Panda Remote Service: unattended access (Phase 7)

The **Service** edition is the same client as Panda Remote Support, built with `PANDA_EDITION=service` and
installed by `PandaRemoteService.msi` as a Windows service (`PandaRemote`, LocalSystem, automatic start).
The service runs from boot, so it works at the **login screen**, on **locked** sessions and across
**UAC / secure desktop** prompts (upstream RustDesk's service model, including the SAS
"Ctrl+Alt+Del" policy the MSI enables).

## Security model in one paragraph

Each enrolled device has a **32-character random password** that it generates itself.
- **Where the password lives.** The device stores it only as a salted hash. The plaintext goes only into that client's **shared address book** on our server, which only signed-in technicians with access to that client can read. It is never shared, guessable, typed or emailed.
- **What a connection needs.**
  1. Our server key, which is baked into the build.
  2. The device password.
  3. A **server-side authorization**: the device asks the server on every login, and the server requires a fresh, single-use intent registered by a signed-in technician who is enabled and granted that client.
- **Revocation.** Revoking a device or a technician takes effect on the **next** connection attempt.
- **Server outage.** If our server is unreachable, unattended access is **refused** (fail closed).

## 1. Create the client (site)

On the server, from an admin shell:

```bash
cd /opt/panda-remote/server
sudo ./scripts/panda-admin.sh site add acme-isd --type school --display "Acme ISD"
sudo ./scripts/panda-admin.sh site grant acme-isd --group technicians
```

- `NAME` is the client/site tag: lowercase letters, digits and dashes. It becomes the shared address book
  **"Site: acme-isd"** that technicians see.
- `--type` is one of `school | police | fire | municipal | smb | other`.

### Per-client policy flags

| Flag | Default | Effect |
|---|---|---|
| consent | **ON** for every type | The person at the machine must click **Accept** for each connection |
| `--allow-silent --authorized-by "…"` | off | Connect without a prompt. **Requires** recording who at the client authorized it, when and how (e.g. *"J. Doe, IT Director, signed form 2026-12-18"*). Stored, and logged in the audit chain. For schools, police, fire and municipalities the CLI prints a CJIS/FERPA warning. Keep the signed authorization on file |
| banner | ON | Session-active window stays visible during the session. `--no-banner` hides it, but only when consent is also off (otherwise the prompt *is* the banner). Takes effect after the device's next service restart |
| notify | ON | Webhook on every authorized session start. `--notify-url https://…` per client (Teams/Slack/n8n), otherwise `NOTIFY_WEBHOOK_URL` from `.env` |

Change later with `site set`, for example:

```bash
sudo ./scripts/panda-admin.sh site set smallbiz-llc --allow-silent --authorized-by "Owner by email 2026-12-18" --no-banner
sudo ./scripts/panda-admin.sh site set smallbiz-llc --consent      # back to prompting
sudo ./scripts/panda-admin.sh site set acme-isd --disable          # freeze all access to a client
sudo ./scripts/panda-admin.sh site list
```

Consent changes apply to the **very next** connection, because the device asks the server each time.

## 2. Create an enrollment token

```bash
sudo ./scripts/panda-admin.sh token create acme-isd --days 14 --uses 250 --note "Fall imaging"
```

The command prints the token **once** (`pe_…`) together with the ready-to-paste silent install line.
- Tokens are site-bound, expire, and have a use count. Only their SHA-256 is stored.
- A leaked token can only enroll more devices into *that* client before it expires, and it does **not** grant
  access to anything. Revoke it with `token revoke <prefix>`.

## 3. Deploy the MSI

Download `https://remote.pandatechs.com/downloads/PandaRemoteService.msi`. The portal doesn't link it publicly; hand the URL to RMM/IT.

**One-line silent install** (elevated: RMM script, GPO startup script, Intune Win32 app, PDQ, …):

```bat
msiexec /i PandaRemoteService.msi /qn SITE=acme-isd ENROLL_TOKEN=pe_XXXXXXXXXXXXXXXX /l*v "%TEMP%\panda-remote-install.log"
```

| Property | Required | Meaning |
|---|---|---|
| `SITE` | first install | Client/site tag created in step 1 |
| `ENROLL_TOKEN` | first install | Token from step 2. Hidden in MSI logs |
| `DESKTOPSHORTCUTS=0` `STARTMENUSHORTCUTS=0` | no | Upstream switches: no shortcuts (recommended for managed fleets) |
| `INSTALLFOLDER=…` | no | Install location (default `C:\Program Files\PandaRemote`) |

The install aborts with an explanation if `SITE`/`ENROLL_TOKEN` are missing on a first install.
Upgrades (a newer MSI over an older one) don't need them again.

Other deployment methods:
- **PowerShell / RMM**:
  ```powershell
  $msi = "$env:TEMP\PandaRemoteService.msi"
  Invoke-WebRequest https://remote.pandatechs.com/downloads/PandaRemoteService.msi -OutFile $msi
  # optional: compare (Get-FileHash $msi).Hash with SHA256SUMS.txt on the portal
  Start-Process msiexec.exe -Wait -ArgumentList "/i `"$msi`" /qn SITE=acme-isd ENROLL_TOKEN=pe_XXXX"
  ```
- **GPO**: Computer Configuration → Policies → Windows Settings → Scripts → Startup, running the
  `msiexec` line from a share that `Domain Computers` can read. GPO *Software Installation* can't pass
  properties without a transform, so use the startup script.

### What happens on first start

1. The MSI writes `SITE` / token to `HKLM\SOFTWARE\PandaRemote\Enroll` and starts the service.
2. The service gets its ID from hbbs. It then generates the 32-character password, sets it locally and calls
   `POST /api/panda/enroll`.
3. The server checks the token, creates or updates the device in the **Site: acme-isd** address book (with
   the password) and returns a device token.
4. The device stores the device token in the SYSTEM-only config, **deletes the enrollment token** from
   the registry, and caches the client policy in `C:\ProgramData\PandaRemote\policy.json`.
5. Retries back off from 15 s to 15 min while the server is unreachable.

Check a device with: `"C:\Program Files\PandaRemote\PandaRemote.exe" --panda-status` (elevated).
It prints `edition=service version=1.2.3 mode=unattended id=… enrolled=true site=acme-isd password_fp=…`.
`password_fp` is a short fingerprint of the stored password. It changes only when the password changes, and it can't be
turned back into the password.
On the server: `sudo ./scripts/panda-admin.sh device list --site acme-isd`. The *version* column shows what each
PC last reported.

### Pushing an updated build to enrolled devices

Use **the same silent command line** you deployed with, pointed at the newer MSI:

```bat
msiexec /i PandaRemoteService.msi /qn SITE=acme-isd ENROLL_TOKEN=pe_XXXXXXXXXXXXXXXX /l*v "%TEMP%\panda-remote-update.log"
```

- `SITE` and `ENROLL_TOKEN` are **optional for upgrades** (`msiexec /i PandaRemoteService.msi /qn` is enough). Passing
  them again is harmless, even if the token has since expired or been used up:
  - an already-enrolled device doesn't enroll again;
  - it wipes the token from the registry at its next start.
  So the RMM/GPO script you already have works unchanged.
- The upgrade replaces the program and restarts the service. It **keeps**:
  - the device ID;
  - the enrollment (device token);
  - the 32-character password (and so the address book entry);
  - the site tag and the cached policy.
  These live outside the install folder (`C:\Windows\ServiceProfiles\LocalService\AppData\Roaming\PandaRemote`,
  `C:\ProgramData\PandaRemote`).
- Expect a short disconnect for that PC while the service restarts. Open sessions end.
- Downgrades are blocked by the MSI. To go back, uninstall and reinstall the older MSI with a fresh token (the device
  re-enrolls with a new password).
- **Rollout tips**:
  - Push to one or two PCs first.
  - Check `panda-admin device list --site …` shows the new version and that you can connect.
  - Then push to the rest.
  - In GPO, swap the MSI on the share. The startup script runs `msiexec /i` on the next boot, which upgrades in place.
- Every published build stays downloadable as `PandaRemoteService-<version>-windows-x64.msi` (portal
  `releases/<version>/` and GitHub Releases), so an RMM can pin an exact version.

The CI smoke test runs install → upgrade with the same command line → uninstall on every build, and checks all of
the above (see [build-and-release.md](build-and-release.md)).

## 4. Revoke and uninstall

| Action | Command | Effect |
|---|---|---|
| Revoke a device | `panda-admin device revoke <ID> --by seth` | Every new connection is refused at once, and the address book entry with the password is removed. Already-open sessions continue until closed; disconnect them in the admin UI if needed |
| Un-revoke | `panda-admin device unrevoke <ID>` then reinstall with a new token | A device revoked by an admin stays revoked even if someone reinstalls it with a valid token |
| Forget a device | `panda-admin device forget <ID>` | Deletes the device record so its ID can enroll again from a *different* machine (replaced PC, re-imaged disk). Without it, a second machine claiming an enrolled ID is refused (409) |
| Revoke a technician | `panda-admin tech revoke zubair` | Disables the rustdesk-api user and deletes all of their login tokens; unattended connects fail immediately. Then rotate passwords of devices they could see (re-enroll) if the departure was not amicable |
| Re-enable | `panda-admin tech enable zubair` | |
| Remove a grant | `panda-admin site revoke-grant acme-isd --user zubair` | |
| Uninstall (on the PC) | `msiexec /x PandaRemoteService.msi /qn`, or Apps & features | Runs `PandaRemote.exe --panda-unenroll --purge` first: the server marks the device unenrolled and its address book entry is removed. Then the service is stopped, and its config (ID, device token, password), `ProgramData\PandaRemote` and `HKLM\SOFTWARE\PandaRemote` are deleted. The MSI removes the program, the service, shortcuts and firewall rules. Nothing is left behind, and a reinstall with a token enrolls as new |

All admin actions are written to the hash-chained audit log with the operator's login name.

## 5. Audit

Every unattended session is recorded with **mode = unattended**, site, technician (login name and RustDesk ID),
device ID and host name, start, end and duration. See [audit-logging.md](audit-logging.md).
Enrollment, authorization decisions (allow and deny, with reason) and admin actions are recorded in the
same tamper-evident chain.

## 6. Future Panda RMM integration (hook only)

A read-only inventory endpoint exists for a future Panda RMM. It is **disabled** until `PANDA_RMM_TOKEN` is set in `.env`:

```
GET https://remote.pandatechs.com/api/panda/rmm/devices
Authorization: Bearer <PANDA_RMM_TOKEN>

200 {"devices":[{"device_id":"123456789","site":"acme-isd","hostname":"LIB-PC-04","platform":"windows",
                 "version":"1.5.5","uuid":"…","enrolled_at":"…","last_seen_at":"…","revoked_at":null}]}
```

It never returns passwords or tokens. The RMM can map its agent IDs to Panda Remote IDs (`device_id`) and
start a session by opening the Technician app with the ID. Planned (not built) extensions, all in
`server/audit/panda_unattended.py`:
- `POST /api/panda/rmm/enroll-token` to mint tokens per site.
- `POST /api/panda/rmm/revoke`.
- Webhooks on enroll and revoke.

## 7. Troubleshooting

| Symptom | Check |
|---|---|
| `device list` doesn't show the PC | `--panda-status` says `enrolled=false`. Check the service log in `C:\Windows\ServiceProfiles\LocalService\AppData\Roaming\PandaRemote\log\` (lines starting `Panda:`). Common causes: outbound HTTPS to remote.pandatechs.com blocked, token expired or used up, wrong `SITE` |
| "enrollment refused: device was revoked" | Un-revoke first, then reinstall with a fresh token |
| Technician gets "Access denied" | See the table in [technician-guide.md](technician-guide.md) |
| Policy change not visible | Consent: immediate. Banner: restart the service (`sc stop PandaRemote && sc start PandaRemote`) or wait for a reboot |
