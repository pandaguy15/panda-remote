# Build, signing and release

## How the client is built

`client/` is not a full copy of RustDesk. It is a **patch set** on a pinned upstream release:

```
client/UPSTREAM          RustDesk 1.5.5 @ c8fcee54…
client/patches/0001-…    core hooks: panda.rs module, consent gate, audit fields
client/patches/0002-…    Flutter UI hooks: Panda screen, red theme, titles, close = quit
client/patches/0003-…    product metadata: exe properties, binary names, bundle IDs
client/patches/0004-…    unattended: server authorization, technician intent, enrollment, CLI
client/overlay/          Panda-only files copied in (src/panda.rs, flutter/lib/panda/*)
client/branding/logo.png single source for every icon (make-icons.py generates .ico/.icns/png)
```

`client/scripts/apply.sh` clones the pinned tag into `client/work/rustdesk` (git-ignored), applies the
patches with `git am`, copies the overlay and generates icons. Everything Panda-specific in Rust is in
`src/panda.rs`. Upstream files only get small hooks (see [upstream-updates.md](upstream-updates.md)).

### Build-time configuration (never committed)

| Variable | Source in CI | Example |
|---|---|---|
| `PANDA_EDITION` | matrix | `support`, `technician`, `service` |
| `PANDA_RENDEZVOUS_SERVER` | repo variable (default) | `remote.pandatechs.com` |
| `PANDA_RS_PUB_KEY` | **secret** | contents of `server/data/keys/id_ed25519.pub` |
| `PANDA_API_SERVER` | repo variable (default) | `https://remote.pandatechs.com` |

They are compiled in with `option_env!`. `client/scripts/check-build-env.sh` stops the build if the key is
missing or malformed.

## CI (GitHub Actions)

`.github/workflows/client-build.yml`:

| Trigger | Result |
|---|---|
| *Run workflow* with **dry_run** ticked (the default) | builds everything, runs the MSI smoke test and the portal checks, uploads the artifacts to the run. **Never signs, never publishes, needs no secrets.** |
| *Run workflow*, dry_run off, *publish* ticked | real build (needs `PANDA_RS_PUB_KEY`), signed if a certificate is configured, published to the portal |
| push tag `v1.2.3` | real build, smoke test, publish, GitHub Release `v1.2.3` |

Jobs:
1. `prepare` decides the version (`1.2.3` from the tag, else `0.0.0-dev.<sha>`) and the mode.
   - In a dry run without `PANDA_RS_PUB_KEY`, every build job uses a **throwaway key**. Those binaries are fine for
     testing the build, installer and portal, but they cannot connect to the real server.
2. `bridge` generates the Flutter↔Rust bridge once.
3. `windows` × {support, technician, service}:
   - `PandaRemoteSupport.exe` and `PandaRemoteTechnician.exe` (single-file portable exes).
   - `PandaRemoteService.msi`, plus two smoke-test MSIs (versions 0.0.1 and 0.0.2) built from the same binaries.
   - Signing: skipped in dry runs; otherwise on when `WINDOWS_CERT_PFX_BASE64` exists, with a warning when it doesn't.
4. `windows-smoke`, on a clean Windows runner, with a stand-in API (`client/installer/smoke/fake_api.py`, trusted
   test certificate, hosts entry). `client/installer/smoke/smoke-test.ps1`:
   - **install** 0.0.1 silently with `SITE` and `ENROLL_TOKEN`:
     - the service is registered, automatic, LocalSystem and running;
     - exactly one *Panda Remote Service* entry in Programs and Features;
     - the exe version matches the release and its properties are Panda-branded;
     - the service enrolls exactly once and reports the right Panda version;
     - the device token, password and policy are stored, and the enrollment token is wiped from the registry.
   - **upgrade** to 0.0.2 with the same command line:
     - still one ARP entry, now at the new version;
     - same ID, device token, stored password and policy;
     - no second enrollment and no unenroll.
   - **uninstall** silently:
     - the server is told (unenroll);
     - no service or process remains;
     - no install folder, service config, `ProgramData\PandaRemote`, `HKLM\SOFTWARE\PandaRemote`, URL-handler keys or ARP entry remains.
   - Logs (msiexec verbose logs, redacted config snapshots, API calls) go to the `msi-smoke-logs` artifact.
5. `linux` × {support, technician} produces `.tar.gz` files.
6. `macos` (Support only) is attempted in every dry run, or when *build_macos* is ticked. It is experimental: a failure doesn't fail the run.
   The `.dmg` is unsigned and not notarized.
7. `portal-bundle` lays the release out exactly as the server keeps it (`portal/scripts/stage-release.py`):
   - `releases/<ver>/` holds every file.
   - `releases/<ver>/current/` holds the stable names the portal links to.
   - Each has its own `SHA256SUMS.txt` and `manifest.json`.
   - `portal/scripts/check-release.py` then checks:
     - every file's size and SHA-256;
     - that the manifest and the sums file list exactly the files present;
     - that every `/downloads/...` link in `portal/index.html` resolves (required files are an error, the Mac link only a warning).
   - It also checks a simulated server tree. The verified bundle is the `portal-release-<ver>` artifact, and its sums are in the run summary.
8. `publish` runs only for tags or non-dry runs with *publish*, and only if `portal-bundle` and the smoke test passed. It uploads in this order:
   - `releases/<ver>/` (kept for rollback);
   - the stable files;
   - the manifest and sums last, so the page never lists a file that isn't there yet.

Each file exists under a versioned name (`PandaRemoteSupport-1.2.3-windows-x64.exe`) and a stable name
(`PandaRemoteSupport.exe`). The portal buttons link to the stable name.

### Version numbers

- `PANDA_VERSION`, from the tag, is baked into the binary. It shows:
  - in the Support screen footer (`v1.2.3 · Open-source licenses`);
  - in the Technician and Service window titles;
  - in `PandaRemote.exe --panda-status`;
  - in every enrollment and authorization, so `panda-admin device list` shows which version each managed PC runs.
- `client/scripts/stamp-version.sh` writes it into the Flutter project. That sets the exe version resource (Windows
  *Properties → Details*), the macOS bundle version and the Linux bundle.
- The MSI ProductVersion is the numeric part (`1.2.3`); Programs and Features shows it.
- Upstream's own version (`crate::VERSION`, 1.5.x) is deliberately left unchanged, because peers use it to negotiate the protocol.

### Release retention and rollback

- The server keeps every published release in `portal/downloads/releases/<ver>/`.
  - A daily timer prunes down to `RELEASES_KEEP` (default 3, minimum 2) and never deletes the live one.
- To roll back:
  ```bash
  sudo server/scripts/rollback.sh portal            # back to the previous release
  sudo server/scripts/rollback.sh portal 1.0.1      # or a specific one
  sudo server/scripts/portal-release.sh list        # what is kept, which is live
  ```
  Before switching, rollback re-verifies the release's checksums. All releases also stay on GitHub Releases.

### What a GitHub-hosted dry run cannot prove

The dry run validates the build, the installer logic and the portal bundle. Some things need a real secret, server or PC. Check these in the spare-PC test (SETH-CHECKLIST step 11):

| Not covered by CI | Why | Check on the spare PC |
|---|---|---|
| Code signing | dry runs never sign; the first signed build is the first real test of `sign-windows.ps1` with your cert | *Properties → Digital Signatures* shows Panda Technologies on the exe and MSI; `signtool verify /pa /v` passes |
| Connecting to the real server | dry-run builds may carry a throwaway key; the runner can't reach `remote.pandatechs.com` ports | Support exe shows a code, status *Ready*; a technician connects with code + password |
| Real enrollment and authorization | the smoke test uses a stand-in API | after `msiexec … SITE= ENROLL_TOKEN=`, `panda-admin device list` shows the PC with the right version; a connect works only while the technician is signed in |
| Login screen, UAC prompts, reboot | runners have no interactive desktop | connect at the Windows sign-in screen, trigger a UAC prompt, reboot and reconnect |
| SmartScreen and antivirus | reputation is per real download | download from the portal in Edge; note any warning; run a Defender scan |
| Portal publish over SSH | needs `DEPLOY_SSH_KEY` and the server | after the first tag, the portal shows *Version x.y.z* and the checksums match `Get-FileHash` |
| macOS | experimental, unsigned | only if you ship Mac: open the `.dmg` on a Mac |

### Other workflows

- `.github/workflows/server-ci.yml` runs on server/portal changes:
  - shellcheck, `docker compose config`, `caddy validate` and a Python compile check;
  - a check that the patch set still applies to the pinned upstream.
  - Its `integration` job starts the real server stack and runs `server/tests/integration.sh` (81 checks): admin allowlist,
    sign-in and enrollment lockouts, token limits, revocation, audit chain, encrypted backup and restore, and portal
    release rollback.
- `.github/workflows/secret-scan.yml` runs gitleaks over the full git history on every push.

### Secrets and variables to create (Settings → Secrets and variables → Actions)

| Name | Kind | Value |
|---|---|---|
| `PANDA_RS_PUB_KEY` | secret | server public key (printed by install.sh) |
| `DEPLOY_SSH_KEY` | secret | private half of the CI deploy key (`panda-ci`) |
| `DEPLOY_KNOWN_HOSTS` | secret | output of `ssh-keyscan remote.pandatechs.com` |
| `DEPLOY_HOST` | variable (optional) | defaults to `remote.pandatechs.com` |
| `WINDOWS_CERT_PFX_BASE64` | secret (optional) | code-signing cert, see below |
| `WINDOWS_CERT_PASSWORD` | secret (optional) | its password |

Without `DEPLOY_SSH_KEY` the build still works. It just skips publishing, and you can download the artifacts from the run. A dry run needs none of these secrets.

### Releasing

```bash
git tag -a v1.0.0 -m "Panda Remote 1.0.0" && git push origin v1.0.0
```

Use the same version for client and server repo tags. The GitHub Release notes point at the tag as the AGPL
"corresponding source".

## Local builds

- **Linux** (any Docker host):
  ```bash
  cp client/panda.env.example client/panda.env && $EDITOR client/panda.env
  client/scripts/docker-build-linux.sh            # PANDA_EDITION=technician … to override
  ```
  The first run builds the `panda-remote-builder` image (~10 GB, about 30 minutes). Later runs reuse the
  cargo cache.
- **Windows** (dev box with VS 2022, LLVM 15, Flutter 3.24.5, Rust 1.75, vcpkg): follow the `windows`
  job steps in `client-build.yml`. They mirror upstream's `flutter-build.yml`.

## Windows code signing

The signing steps are **already in CI and switch themselves on** when `WINDOWS_CERT_PFX_BASE64` exists.
`client/scripts/sign-windows.ps1`:
- Signs every exe, dll and msi with SHA-256 and an RFC 3161 timestamp, skipping third-party driver files.
- Signs the inner files before packing, then the portable exe or MSI itself.
- Verifies every signature afterwards.

**Until you sign, expect warnings.**
- Windows SmartScreen shows *"Windows protected your PC"* for a new, unsigned exe (*More info → Run anyway*).
- Some AV engines flag unsigned remote-access tools, and RustDesk forks especially, as "RemoteAdmin" or PUA.

That is a poor first impression for a school secretary or a police records clerk, so signing is strongly recommended before go-live.

### Getting a certificate

- **Organization Validation (OV)** code-signing certificate from DigiCert, Sectigo, SSL.com, GlobalSign, etc.
  (about $200–500 per year).
  - Since June 2023 the private key must live on a hardware token or a cloud HSM. A plain `.pfx` file is no longer issued.
- **Recommended for CI:** a cloud-HSM offering that works headless, either the CA's cloud signing service (DigiCert KeyLocker, SSL.com eSigner, Sectigo) or **Azure Trusted Signing** (Microsoft, about $10/month, needs an
  organization with 3+ years of history).
  - These replace `signtool /f cert.pfx` with the vendor's signtool plug-in.
  - Swap the two `sign-windows.ps1` calls for the vendor action, e.g. `azure/trusted-signing-action`. The script is the only place to change.
- **EV** certificates no longer get instant SmartScreen reputation (Microsoft changed this in 2024). OV plus
  consistent signing builds reputation over a few weeks of downloads.
- If you do get an exportable `.pfx` (e.g. existing certificate):
  ```powershell
  [Convert]::ToBase64String([IO.File]::ReadAllBytes("panda.pfx")) | Set-Clipboard   # -> WINDOWS_CERT_PFX_BASE64
  ```

### macOS / Linux

macOS needs an Apple Developer ID ($99/year) plus notarization before the `.dmg` is customer-friendly. Linux
tarballs don't need signing. The checksums on the portal are the integrity check.

## Checksums

Every publish writes `SHA256SUMS.txt`. The portal shows the hashes next to the downloads. Customers' IT staff
(and AV vendors) can verify with:

```powershell
Get-FileHash .\PandaRemoteSupport.exe -Algorithm SHA256
```
