# Pending client releases

Client-side changes change the program on customer machines: the Support exe, the
Service MSI and installer, the Technician app, or the client build workflow. The ops
watcher may fix, build, test and merge them. It never tags a `v*` release or publishes
to the portal. Each such change is listed here until Seth decides.

**How Seth approves:**
1. Read the entry and its test results.
2. Run the CI dry run (Actions > Panda Remote client build > Run workflow, "dry run"
   ticked) on `main`.
3. Test on the spare PC (SETH-CHECKLIST, step 11).
4. Release: `git tag -a vX.Y.Z -m "..." && git push origin main vX.Y.Z`.
5. Change the entry's heading to end with `[released vX.Y.Z]`.
6. For unattended PCs, push the new MSI through RMM/GPO (docs/unattended.md, "Updating").

**To reject:** revert the commits on `main` and end the heading with `[rejected]`.

The watcher reports every entry that is still open on each run (escalation:
"pending client release").

## Template

Copy this block for each change.

```
## YYYY-MM-DD short title

- Why: the bug or need, with the ops report that found it (docs/ops-reports/...)
- Commits: abc1234 (merged to main as def5678)
- Affects: Support exe / Service MSI / Technician / all
- Tests: what ran and the results (unit, Linux build, screenshots, CI dry-run link)
- Not tested: what only a Windows/macOS runner or the spare PC can check
- Risk / rollback: how to undo (portal: server/scripts/rollback.sh portal; MSI: previous version)
```

<!-- Open entries go below this line, newest first. -->

## 2026-12-19 CI dry-run fixes: MSI build and token in logs, macOS bundle, uninstall trace

- Why: the first full CI dry runs (Actions runs 50432244785, 50438012366) found:
  1. the Service MSI did not build (WiX 4 refuses an authored `MsiHiddenProperties`);
  2. the enrollment token was written into verbose MSI logs (`/l*v`) by the Registry table;
  3. the macOS build copied the service binary into a hard-coded `RustDesk.app`;
  4. uninstall did not report the unenroll to the server and left the service config
     folder (`ServiceProfiles\LocalService\AppData\Roaming\PandaRemote`) behind;
  5. Linux/Windows builds died on transient GitHub TLS timeouts while fetching git dependencies.
- Commits: on fix/ci-runner-deps (merged to main after a green dry run)
  - `client/installer/panda_msi.py`: no authored `MsiHiddenProperties`; SITE/ENROLL_TOKEN are written
    by a deferred DLL action `PandaStoreEnroll` (HideTarget) added to upstream's CustomActions.dll
  - `client/patches/0005-...`: macOS `Panda Remote.app`
  - `client/overlay/src/panda.rs`: `--panda-unenroll` leaves a trace (no secrets) in
    `C:\Windows\Temp\PandaRemote-uninstall.log` and retries removing a folder still in use.
    **Important fix:** Windows Installer runs the uninstall action as SYSTEM but with the
    installing user's environment, so the config path resolved into THAT USER's
    `%APPDATA%\PandaRemote`. The device was not unenrolled, and `--purge` deleted the
    user's own Panda Remote folder (seen in run 50445090764). Unenroll now re-runs itself
    with SYSTEM's profile, and refuses to unenroll or purge anything outside
    `ServiceProfiles\LocalService`. The smoke test checks that a user's folder survives.
  - `client/scripts/retry.sh` + workflow: fetch retries; build-steps.sh path fix
  - smoke test: device ID read from `enc_id`; token-not-in-log check; uninstall diagnostics
- Affects: Service MSI (install, uninstall); macOS build; build pipeline. Support and
  Technician exes are unchanged in behaviour.
- Tests: CI dry run 50451897016 all green: every build (Windows x3, Linux x2, macOS, portal), windows-smoke 43/43 (install, upgrade keeps enrollment, uninstall unenrolls + removes only the service config). Windows Support/Technician, both Linux
  builds and the portal bundle passed.
- Not tested: a real RMM push and a real uninstall on the spare PC (SETH-CHECKLIST step 11):
  after uninstall, check that the device shows as unenrolled in `panda-admin.sh device list`.
- Risk / rollback: MSI-only. If PandaStoreEnroll fails, the install stops with an error
  (Return=check) instead of installing an unenrolled service; the previous MSI stays installed.

## 2026-12-18 client icons: tray icon + installer images from the Panda logo; logo tracking

- Why: building the client-logo path (portal branding request) showed that
  `make-icons.py` never regenerated `res/tray-icon.ico`, the Windows/Linux tray icon
  (compiled in by `src/tray.rs`), so the tray still showed the upstream icon. The MSI
  also used WiX's default banner/dialog artwork.
- Commits: on feat/portal-branding (merged to main with server-v0.8.0)
- Affects: all editions (tray icon); Service MSI (installer banner 493x58 and dialog 493x312)
- Also: `client/scripts/set-client-logo.sh` (one command to change the client logo) and
  `stage-release.py` now records the client logo in the release's manifest.json, so the
  portal branding page can show it. Neither changes the program.
- Tests: set-client-logo.sh on a test SVG regenerated all 18 icons (contact sheet checked);
  brand unit test checks the manifest record; Linux build uses the same make-icons.py
- Not tested: the tray icon and MSI dialogs on Windows (CI dry run + spare PC)
- Risk / rollback: cosmetic; revert client/scripts/make-icons.py

