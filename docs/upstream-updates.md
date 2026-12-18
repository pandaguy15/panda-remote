# Updating to a new RustDesk release

The fork is a **patch set**, so an upgrade means re-applying four small patches to a new upstream tag.

What the patches touch in upstream files:

| Patch | Upstream files | Size |
|---|---|---|
| 0001 core hooks | `src/lib.rs` (1 line), `src/common.rs` (1 line), `src/server/connection.rs` (gate method + 3 hook lines) | small |
| 0002 Flutter UI | `desktop_home_page.dart`, `common.dart`, `tabbar_widget.dart`, `server_page.dart`, `main.dart` | small |
| 0003 metadata | `Cargo.toml`, `libs/portable/Cargo.toml`, `Runner.rc`, `CMakeLists.txt` (Win/Linux), `main.cpp`, `AppInfo.xcconfig` | strings only |
| 0004 unattended | `connection.rs` (gate), `client/io_loop.rs`, `server.rs`, `core_main.rs`, `ui_session_interface.rs` (1-3 lines each; the last keeps the sign-in token away from the open-source hbbs) | small |

Everything else is in overlay files that upstream never touches: `src/panda.rs` and `flutter/lib/panda/*`.

## Procedure

```bash
# 0. branch
git switch -c upstream/1.5.6

# 1. point at the new release
$EDITOR client/UPSTREAM          # RUSTDESK_TAG=1.5.6, RUSTDESK_COMMIT=<full sha of the tag>

# 2. try the patches (git am --3way)
client/scripts/apply.sh
```

**If a patch fails**, `apply.sh` stops inside `git am`:

```bash
cd client/work/rustdesk
git status                      # conflicted files
$EDITOR <file>                  # re-apply the hook by hand (they are tiny)
git add <file> && git am --continue
cd -
client/scripts/refresh-patches.sh   # writes client/patches/*.patch back from the work tree
```

Then:

1. **Re-check option keys and APIs** that `src/panda.rs` uses. Upstream sometimes renames them:
   `grep -n "OPTION_" client/overlay/src/panda.rs` against `libs/base/src/config/keys.rs`.
   Also check the `Config::set_permanent_password` / `post_request` signatures.
2. **Mirror CI toolchain bumps.** Compare the new upstream `.github/workflows/flutter-build.yml` env block
   (`RUST_VERSION`, `FLUTTER_VERSION`, `VCPKG_COMMIT_ID`, Flutter engine hash, bridge versions) with
   `client-build.yml` and `client/docker/Dockerfile.linux`.
3. Build (Linux locally: `client/scripts/docker-build-linux.sh`; Windows through CI with *Run workflow*).
4. **Test the security-critical behaviour** before release:
   - [ ] Support: a wrong password never shows the Accept prompt; the right password shows it; Dismiss rejects.
   - [ ] Support: closing the window ends the session; the next launch shows a new password.
   - [ ] Support: no settings, server fields, install button or address book visible.
   - [ ] Service: unattended connect is refused when not signed in, works when signed in with a site grant,
         prompts when the client policy says consent, is refused after `device revoke`.
   - [ ] Audit: `audit-report.sh --all` shows the test sessions with the right mode, technician and duration.
   - [ ] Exe properties (Windows → Properties → Details) show Panda Technologies / Panda Remote.
5. Commit (`client/UPSTREAM`, `client/patches/`, any overlay changes), merge, tag a new Panda Remote version.

## Server components

`server/.env` pins `RUSTDESK_SERVER_VERSION` (hbbs/hbbr), `RUSTDESK_API_VERSION`, `CADDY_VERSION` and
`PYTHON_IMAGE_VERSION`.
- rustdesk-server and clients are protocol-compatible across minor versions. Update the server first.
- For rustdesk-api, check that the tables panda-audit reads still exist (`users`, `groups`,
  `address_books`, `address_book_collections`, `address_book_collection_rules`, `user_tokens`). Run the
  Phase 7 lab test from [unattended.md](unattended.md) on a staging copy first.

## Security releases

Watch https://github.com/rustdesk/rustdesk/security/advisories and the releases feed. Upstream
security fixes justify an out-of-band Panda release using this procedure.
