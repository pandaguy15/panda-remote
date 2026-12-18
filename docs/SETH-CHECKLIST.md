# What Seth must do

Everything else is built. These steps need your accounts, money, DNS or decisions.

## Before go-live

- [ ] **1. VM**: create an Ubuntu 24.04 VM with a public IPv4 address (2 vCPU / 4 GB / 40 GB is plenty), with disk encryption on.
- [ ] **2. DNS**: add an `A` record `remote.pandatechs.com → <VM IPv4>`, TTL 300.
- [ ] **3. Ports**: in the provider firewall (if any), allow inbound TCP 22 (ideally only from your office), 80, 443,
      21115–21119 and UDP 443 and 21116. `install.sh` configures ufw on the VM itself.
- [ ] **4. Install the server** (on the VM):
      ```bash
      sudo apt-get install -y git
      sudo git clone https://github.com/<org>/panda-remote.git /opt/panda-remote
      sudo PANDA_DOMAIN=remote.pandatechs.com ACME_EMAIL=<your email> \
           ADMIN_ALLOW_CIDRS="<office public IP>/32" /opt/panda-remote/server/install.sh
      ```
      Then:
      - [ ] Copy the printed **public key**.
      - [ ] `sudo cat /root/panda-remote-admin.txt` and log in at `https://remote.pandatechs.com/_admin/`. Change the password.
      - [ ] Create a group `technicians` and users `seth` and `zubair` in it.
      - [ ] **Back up `/opt/panda-remote/server/data/keys/`** somewhere safe and offline.
- [ ] **5. GitHub repository**: create `panda-remote` on GitHub and push this repo.
      ```bash
      git remote add origin git@github.com:<org>/panda-remote.git
      git push -u origin main --tags
      ```
      - **AGPL**: the repo must be **public**, or the source otherwise offered to everyone who gets a binary.
      - The portal and app link to `https://github.com/pandaguy15/panda-remote`. If your org or repo name differs, edit
        `portal/source.html` and `client/overlay/flutter/lib/panda/panda_brand.dart` (`sourceUrl` stays on
        the portal page, which links to the repo).
- [ ] **6. GitHub secrets** (repo → Settings → Secrets and variables → Actions):
      - `PANDA_RS_PUB_KEY`: the public key from step 4.
      - `DEPLOY_SSH_KEY` / `DEPLOY_KNOWN_HOSTS`: generate and authorize the key:
        ```bash
        ssh-keygen -t ed25519 -N '' -C panda-remote-ci -f panda-ci          # your PC
        sudo /opt/panda-remote/server/scripts/add-deploy-key.sh "$(cat panda-ci.pub)"   # VM
        ssh-keyscan remote.pandatechs.com                                  # -> DEPLOY_KNOWN_HOSTS
        ```
        Put the contents of `panda-ci` (the private key) into `DEPLOY_SSH_KEY`, then delete the local copy.
- [ ] **7. Logo**: replace `client/branding/logo.png` (square PNG, at least 1024×1024, transparent background is
      fine). Also replace `portal/assets/logo.png` and `portal/assets/favicon.png`. Commit. Every icon is regenerated from that one file at build time.
- [ ] **8. Support phone**: if you want a phone number on the portal, uncomment and fill the line marked
      `support phone` in `portal/index.html`.
- [ ] **9. Code-signing certificate** (strongly recommended before customers see it):
      - Buy an OV code-signing certificate. Use a cloud HSM such as DigiCert KeyLocker, SSL.com eSigner or Azure Trusted Signing, so CI can sign. See [build-and-release.md](build-and-release.md#windows-code-signing).
      - Add `WINDOWS_CERT_PFX_BASE64` + `WINDOWS_CERT_PASSWORD`, or swap in the vendor's signing action. Signing turns itself on.
- [ ] **10. First release**: `git tag -a v1.0.0 -m "Panda Remote 1.0.0" && git push origin v1.0.0`.
      CI builds and publishes. Check `https://remote.pandatechs.com` shows the version and checksums.
- [ ] **11. Test end to end** with a spare PC (checklist in [upstream-updates.md](upstream-updates.md#procedure), step 4).
- [ ] **12. AV**: submit the release to Microsoft and the vendors in [av-false-positives.md](av-false-positives.md).

## Unattended clients (Phase 7), per managed client

- [ ] `sudo /opt/panda-remote/server/scripts/panda-admin.sh site add <client> --type school|police|fire|municipal|smb`
- [ ] `... site grant <client> --group technicians`
- [ ] Silent connect only with **written** authorization from the client: `site set <client> --allow-silent --authorized-by "..."`
- [ ] `... token create <client>`. Paste the printed `msiexec ... /qn SITE=... ENROLL_TOKEN=...` line into your RMM/GPO.
- [ ] Tell the client's IT to allow `remote.pandatechs.com` (TCP 443, 21115–21117, UDP 21116) and the code-signing publisher.

## Recommended soon after

- [ ] Point rustdesk-api login at Microsoft Entra ID or Google with **MFA** (OIDC, in the admin UI). Recommended for CJIS customers.
- [ ] Set `NOTIFY_WEBHOOK_URL` in `server/.env` (Teams/Slack/n8n) to get a message on every session.
- [ ] Copy `/var/backups/panda-remote/` off the VM nightly (NAS, B2, S3).
- [ ] Hook `panda-remote-healthcheck` failures into your monitoring.
- [ ] Apple Developer ID ($99/yr) if Mac customers matter. The macOS build is experimental and unsigned until then.
