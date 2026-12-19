# What Seth must do

Everything else is built. These steps need your accounts, money, DNS or decisions.

## Before you push

- [ ] **0. Commit identity.** Every commit is authored as `Seth Thompson <sthompson@pandatechs.com>`. Once the repo is public,
      that name and work address are public, the same as on any open-source project. If you'd rather use a role address or
      GitHub's no-reply address, say so **before the first push**: changing it later rewrites history.
      The pre-publish scan (gitleaks + trufflehog over the full history, plus manual searches) found **no secrets**.

## Before go-live

- [ ] **1. VM**: create an Ubuntu 24.04 VM with a public IPv4 address (2 vCPU / 4 GB / 40 GB is plenty), with disk encryption on.
- [ ] **2. DNS**: add an `A` record `remote.pandatechs.com → <VM IPv4>`, TTL 300. **Don't add an AAAA (IPv6) record**:
      the admin allowlist and lockouts would see every IPv6 visitor as the same address.
- [ ] **3. Ports**: in the provider firewall (if any), allow inbound TCP 22 (ideally only from your office), 80, 443,
      21115–21119 and UDP 443 and 21116. `install.sh` configures ufw on the VM itself.
- [ ] **4. Install the server** (on the VM, one command). First:
      - Log in to the VM **as your own sudo user with an SSH key**, not as root and not with a password. The installer
        switches SSH to key-only, and it only does that once it has seen your key work.
      - Optionally dry-check the VM: `sudo PANDA_DOMAIN=remote.pandatechs.com /opt/panda-remote/server/install.sh --preflight`.
        This checks the OS, RAM, disk, ports, and that DNS points at this VM. It changes nothing.

      Then install:
      ```bash
      sudo apt-get install -y git
      sudo git clone https://github.com/pandaguy15/panda-remote.git /opt/panda-remote
      sudo PANDA_DOMAIN=remote.pandatechs.com ACME_EMAIL=<your email> \
           ADMIN_ALLOW_CIDRS="<office public IP>/32" /opt/panda-remote/server/install.sh
      ```
      (Run it without the variables and it asks for them.) It installs:
      - Docker, ufw (only 22, 80, 443, 443/udp, 21115–21119, 21116/udp), fail2ban, automatic security updates and chrony;
      - the stack, the backup timer, and the `pandaops` user for the watcher;

      It ends with a **PASS/FAIL summary**. Re-running it is always safe: it repairs and upgrades, and never touches
      keys or data.
      - `ADMIN_ALLOW_CIDRS` is **required and fail-closed**: empty or invalid stops the install.
        - Without a static office IP, use `ADMIN_ALLOW_CIDRS=none` and the SSH tunnel:
          `ssh -L 8081:127.0.0.1:8081 you@remote.pandatechs.com`, then open `http://localhost:8081/_admin/`.
        - To change it later: edit `server/.env`, then run `sudo server/scripts/admin-allow.sh`.
      - [ ] **Prove SSH still works**: when the installer says so, open a **second** terminal and run
            `ssh -t you@remote.pandatechs.com sudo /opt/panda-remote/server/install.sh --confirm-ssh`.
            If you don't, the SSH change undoes itself after 10 minutes, so you can't be locked out.

      Then:
      - [ ] Copy the **public key** and the **admin password** it prints. They are printed once, and also kept in
            `/root/panda-remote-secrets.txt` (root-only). Put them in your password manager.
      - [ ] Log in at `https://remote.pandatechs.com/_admin/` and change the password. Then update `ADMIN_PASSWORD` in
            `/root/panda-remote-secrets.txt`, so re-runs can still check the service account.
      - [ ] Create a group `technicians` and users `seth` and `zubair` in it.
- [ ] **5. Backup key: take it OFF the server** (the install output shows these commands):
      ```bash
      sudo cat /root/panda-remote-backup-key.txt     # store in your password manager AND on an offline USB stick
      sudo /opt/panda-remote/server/scripts/backup.sh
      sudo /opt/panda-remote/server/scripts/restore.sh --verify \
           "$(ls -1t /var/backups/panda-remote/*.tar.age | head -n1)" /root/panda-remote-backup-key.txt
      sudo shred -u /root/panda-remote-backup-key.txt  # only after "backup OK" and the key is stored twice
      ```
      - Nightly encrypted backups (02:45) go to **`/var/backups/panda-remote/`** on the VM, 30 days kept. They contain
        the server key pair, the address books (device passwords), the audit log, `.env` and the TLS certificates.
      - [ ] **Off-box copy**: either set `BACKUP_RSYNC_TARGET=user@your-nas:/path/` in `server/.env` (plus an ssh
            key at `/root/.ssh/panda-backup`), or have your backup system pull `/var/backups/panda-remote/` daily.
            A backup that only exists on the VM doesn't survive losing the VM.
      - Without the key **and** without any backup, losing the VM means rebuilding every client and reinstalling
        every unattended PC.
- [ ] **6. GitHub repository**: create `panda-remote` on GitHub and push this repo.
      ```bash
      git remote add origin git@github.com:pandaguy15/panda-remote.git
      git push -u origin main --tags
      ```
      - **AGPL**: the repo must be **public**, or the source otherwise offered to everyone who gets a binary.
      - The portal and app link to `https://github.com/pandaguy15/panda-remote`. If your org or repo name differs, edit
        `portal/source.html` and `client/overlay/flutter/lib/panda/panda_brand.dart`.
      - The `Secret scan` workflow runs gitleaks over the whole history on every push. Keep it green.
- [ ] **7. GitHub secrets** (repo → Settings → Secrets and variables → Actions):
      - `PANDA_RS_PUB_KEY`: the public key from step 4.
      - `DEPLOY_SSH_KEY` / `DEPLOY_KNOWN_HOSTS`: generate and authorize the key:
        ```bash
        ssh-keygen -t ed25519 -N '' -C panda-remote-ci -f panda-ci          # your PC
        sudo /opt/panda-remote/server/scripts/add-deploy-key.sh "$(cat panda-ci.pub)"   # VM
        ssh-keyscan remote.pandatechs.com                                  # -> DEPLOY_KNOWN_HOSTS
        ```
        Put the contents of `panda-ci` (the private key) into `DEPLOY_SSH_KEY`, then delete the local copy.
- [ ] **8. Logo** (two separate logos, see `docs/branding.md`):
      - **Portal** (download page logo + favicon): any time, live at once. Open
        https://remote.pandatechs.com/_admin/brand/ from the office, sign in, upload, preview, **Save**.
        Or on the VM: `sudo server/scripts/panda-admin.sh branding set-logo ~/logo.png` (and `set-favicon`).
        To make your logo the *default* too (used after "Reset"), also commit it as
        `portal/assets/logo.png` and `portal/assets/favicon.png`.
      - **Client program** (exe/MSI/tray/app icon): `client/scripts/set-client-logo.sh ~/logo.png`, look at
        `client/branding/preview/contact-sheet.png`, commit, and release it like any client change
        (step 10 dry run, step 11 spare PC, then tag). The portal and the programs can show different
        logos until that release is out; `/_admin/brand/` tells you when they differ.
- [ ] **9. Support phone**: if you want a phone number on the portal, uncomment and fill the line marked
      `support phone` in `portal/index.html`.
- [ ] **10. CI dry run** (before any tag): GitHub → Actions → *Panda Remote client build* → *Run workflow*, with
      **dry_run** ticked (the default). It needs no secrets and never signs or publishes. Expect about 1–1.5 hours.
      These jobs must be green:
      - `windows` (Support, Technician, Service MSI)
      - `windows-smoke` (MSI install → upgrade → uninstall)
      - `linux`
      - `portal-bundle` (checksums and portal links)

      `macos` may fail; it's experimental. If anything else is red, send me the run link.
      Download the `portal-release-…` artifact and try `PandaRemoteSupport.exe` on the spare PC (step 13). If you set
      `PANDA_RS_PUB_KEY` before the dry run, it can even connect.
- [ ] **11. Code-signing certificate** (strongly recommended before customers see it):
      - Buy an OV code-signing certificate. Use a cloud HSM such as DigiCert KeyLocker, SSL.com eSigner or Azure Trusted Signing, so CI can sign. See [build-and-release.md](build-and-release.md#windows-code-signing).
      - Add `WINDOWS_CERT_PFX_BASE64` + `WINDOWS_CERT_PASSWORD`, or swap in the vendor's signing action. Signing turns itself on (never in dry runs).
- [ ] **12. First release**, after the dry run is green: `git tag -a v1.0.0 -m "Panda Remote 1.0.0" && git push origin v1.0.0`.
      CI builds, smoke-tests and publishes. Check `https://remote.pandatechs.com` shows *Version 1.0.0* and the checksums.
- [ ] **13. Spare-PC test.** These are what CI can't prove; full table in
      [build-and-release.md](build-and-release.md#what-a-github-hosted-dry-run-cannot-prove).
      - [ ] Download `PandaRemoteSupport.exe` from the portal in Edge. Note any SmartScreen or Defender warning.
            `Get-FileHash` matches the portal.
      - [ ] *Properties → Details* shows Panda Remote, Panda Technologies and the version.
            *Digital Signatures* tab: present once you sign.
      - [ ] The app shows a code, a password, *Ready*, and **v1.0.0** in the footer. A technician connects with code +
            password, the customer must click Accept, the red bar shows, and *End support* ends it.
      - [ ] Unattended: on the server, `panda-admin.sh site add test --type smb`, `site grant test --group technicians` and
            `token create test`. Then on the PC (elevated) run the printed `msiexec … /qn` line.
            - [ ] `panda-admin.sh device list --site test` shows it with version 1.0.0.
            - [ ] Connect while signed in to the Technician app: it works. Signed out: refused.
            - [ ] Connect at the Windows sign-in screen, through a UAC prompt, and after a reboot.
      - [ ] Upgrade: when 1.0.1 exists, run the **same** msiexec line with the new MSI.
            - [ ] `PandaRemote.exe --panda-status` shows the same `id` and `password_fp` and the new version.
            - [ ] The PC is still in the address book and you can still connect.
      - [ ] Uninstall from *Apps & features*: the device disappears from the address book, and nothing named PandaRemote
            is left in `C:\Program Files`, `C:\ProgramData` or `services.msc`.
- [ ] **14. AV**: submit the release to Microsoft and the vendors in [av-false-positives.md](av-false-positives.md).
- [ ] **15. Ops watcher** (Claude Code monitors the server, fixes server bugs and deploys them; full guide:
      [ops-watcher.md](ops-watcher.md)):
      - [ ] On your PC: `ssh-keygen -t ed25519 -f ~/.ssh/panda-ops -C panda-ops`. The private key stays on your PC,
            never in the repo.
      - [ ] On the VM: `sudo /opt/panda-remote/server/scripts/add-ops-key.sh "<contents of panda-ops.pub>" --from "<office IP>/32"`.
      - [ ] On your PC:
            - `ssh-keyscan remote.pandatechs.com >> ~/.ssh/known_hosts`
            - `ssh -i ~/.ssh/panda-ops pandaops@remote.pandatechs.com status` should print container JSON.
      - [ ] First check by hand: `python3 ops/watch.py`, then read `docs/ops-reports/<newest>.md`.
      - [ ] Then in Claude Code, in the repo: "run the ops watcher per ops/WATCHER-PROMPT.md". To repeat it, use
            `/loop 4h …` or the cron lines in [ops-watcher.md](ops-watcher.md#5-schedule-it).
      - The key can only run `panda-ops`. It cannot read keys, passwords, databases or customer data, change the
        firewall or SSH, or deploy changes to the installer or ops scripts (you deploy those:
        `sudo server/scripts/deploy.sh <tag>`). Revoke it with `add-ops-key.sh --remove panda-ops`.

## Unattended clients (Phase 7), per managed client

- [ ] `sudo /opt/panda-remote/server/scripts/panda-admin.sh site add <client> --type school|police|fire|municipal|smb`
- [ ] `... site grant <client> --group technicians`
- [ ] Silent connect only with **written** authorization from the client: `site set <client> --allow-silent --authorized-by "..."`
- [ ] `... token create <client>` (default 14 days, 250 PCs; `--days 1-90 --uses 1-5000`). Paste the printed
      `msiexec ... /qn SITE=... ENROLL_TOKEN=...` line into your RMM/GPO.
- [ ] Tell the client's IT to allow `remote.pandatechs.com` (TCP 443, 21115–21117, UDP 21116) and the code-signing publisher.
- [ ] **Updates**: push the new MSI with the same msiexec line (see [unattended.md](unattended.md#pushing-an-updated-build-to-enrolled-devices)).
      Try one PC first.

## Routine

| When | What |
|---|---|
| Server update | `sudo server/scripts/update.sh vX.Y.Z`. It fetches, then `deploy.sh` checks, takes a backup and snapshot, restarts in stages, health + connection test, and rolls back by itself on failure. Undo a good update: `sudo server/scripts/rollback.sh stack` (`list` shows the last 3) |
| Watcher says ESCALATE | Read the top of `docs/ops-reports/<newest>.md`; it says what and why |
| Pending client release | `docs/PENDING-CLIENT-RELEASE.md` lists client fixes the watcher merged but may not release. To approve: CI dry run, spare-PC test, `git tag -a vX.Y.Z && git push origin main vX.Y.Z`, mark the entry `[released vX.Y.Z]`. To reject: revert and mark `[rejected]` |
| Watcher deploy refused (protected files) | It changed the installer/ops/deploy scripts: review the commit, then `sudo server/scripts/deploy.sh <tag>` yourself |
| Repair the server | `sudo server/install.sh` again (idempotent). Remove: `--uninstall` (keeps data + keys); start over: `--reset` (moves data aside, NEW key) |
| Bad client release | `sudo server/scripts/rollback.sh portal` (the last 3 releases are kept on the server) |
| Technician locked out | `sudo server/scripts/panda-admin.sh lock list` / `lock clear --user NAME` |
| Monthly | `restore.sh --verify` the newest backup with the offline key; skim `audit-report.sh --days 30`; delete old `docs/ops-reports/` you don't need |
| Someone leaves | `panda-admin.sh tech revoke NAME` (takes effect on their next connection attempt) |
| New technician | `printf '%s' "$TEMP_PW" \| sudo server/scripts/panda-admin.sh tech add NAME --group technicians --nickname "Name"`; they change it at first sign-in |
| Change the portal logo / favicon | `/_admin/brand/` (upload, preview, Save; "Reset to default" undoes) or `panda-admin.sh branding set-logo FILE`. Live at once, in the backup and audit log |
| Change the client logo | `client/scripts/set-client-logo.sh FILE` → review the contact sheet → commit → client release (you tag it) |

## Recommended soon after

- [ ] Point rustdesk-api login at Microsoft Entra ID or Google with **MFA** (OIDC, in the admin UI). Recommended for CJIS customers.
- [ ] Set `NOTIFY_WEBHOOK_URL` in `server/.env` (Teams/Slack/n8n) to get a message on every session.
- [ ] Hook `panda-remote-healthcheck` failures into your monitoring. It also alerts on stale backups and an invalid admin allowlist.
- [ ] Apple Developer ID ($99/yr) if Mac customers matter. The macOS build is experimental and unsigned until then.
