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
| push tag `v1.2.3` | builds everything, publishes to the portal, creates GitHub Release `v1.2.3` |
| *Run workflow* (manual) | builds. Tick *publish* to push to the portal, *macOS* for the experimental Mac build |

Jobs:
1. `bridge` generates the Flutter↔Rust bridge once.
2. `windows` × {support, technician, service} produces:
   - `PandaRemoteSupport.exe`, a single-file portable exe that self-extracts and needs no install.
   - `PandaRemoteTechnician.exe`.
   - `PandaRemoteService.msi`.
3. `linux` × {support, technician} produces `.tar.gz` files.
4. `macos` is optional and experimental. The `.dmg` is unsigned and not notarized, so Gatekeeper blocks it until we have an Apple Developer ID.
5. `publish`:
   - Computes `SHA256SUMS.txt` and `manifest.json` (which the portal reads to show checksums and the version).
   - Rsyncs everything to `remote.pandatechs.com/downloads/`, binaries first and manifest last.
   - Creates the GitHub Release.

Each file is published twice: a versioned name (`PandaRemoteSupport-1.2.3-windows-x64.exe`) and a stable name
(`PandaRemoteSupport.exe`), which is what the portal buttons link to.

`.github/workflows/server-ci.yml` runs on server/portal changes. It runs shellcheck, `docker compose config`,
`caddy validate`, python compile, and checks that the patch set still applies to the pinned upstream.

### Secrets and variables to create (Settings → Secrets and variables → Actions)

| Name | Kind | Value |
|---|---|---|
| `PANDA_RS_PUB_KEY` | secret | server public key (printed by install.sh) |
| `DEPLOY_SSH_KEY` | secret | private half of the CI deploy key (`panda-ci`) |
| `DEPLOY_KNOWN_HOSTS` | secret | output of `ssh-keyscan remote.pandatechs.com` |
| `DEPLOY_HOST` | variable (optional) | defaults to `remote.pandatechs.com` |
| `WINDOWS_CERT_PFX_BASE64` | secret (optional) | code-signing cert, see below |
| `WINDOWS_CERT_PASSWORD` | secret (optional) | its password |

Without `DEPLOY_SSH_KEY` the build still works. It just skips publishing, and you can download the artifacts from the run.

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
