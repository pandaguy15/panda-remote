# Branding: portal logo vs. client program logo

There are **two separate logos**, changed in two different ways:

| | Portal logo + favicon | Client program logo |
|---|---|---|
| What it is | The download page at https://remote.pandatechs.com: header logo, browser-tab icon, bookmark / phone home-screen icons, the picture shown when the link is shared | The icon and in-app logo of Panda Remote Support / Service / Technician on customers' and technicians' computers: exe/MSI icon, tray icon, installer artwork, macOS/Linux icons |
| Where it lives | `server/data/branding/` on the server (not in git) | `client/branding/logo.png` in git |
| How to change it | Admin page **`/_admin/brand/`**, or `panda-admin.sh branding ...` | `client/scripts/set-client-logo.sh NEW.png`, then a **client release** |
| When it shows | At once, for every visitor (no restart, no deploy) | Only after a new client release is built, approved by Seth, tagged and published |
| Undo | "Reset to default" (page) or `branding reset` | Revert `client/branding/logo.png`, or roll the portal back to the previous release |

The admin page also shows **which logo the currently published client release contains**, next to
the portal favicon, and says whether they match. When you change the portal logo, the
client keeps its old logo until the next client release.

## Change the portal logo or favicon

### Admin page

1. From an address in `ADMIN_ALLOW_CIDRS` (the office), open **https://remote.pandatechs.com/_admin/brand/**.
2. Sign in with a Panda Remote **admin** account, or a member of the **technicians** group.
   Sign-in goes through the same lockout and rate limit as the admin UI, and shows the same
   captcha picture after repeated failures from your address. Set `BRAND_GROUPS` in
   `server/.env` to allow other groups. You are signed out after 30 idle minutes, and after
   8 hours at most.
3. Under **Logo** or **Favicon**, choose a file. The server checks it and shows a **preview**:
   the portal header, every favicon size and the social-media card. Any warnings are listed there.
4. Click **Save — make it live**. Visitors see it on their next page load.
5. **Reset logo / favicon / both to default** puts back the Panda default from `portal/assets/`.

Break-glass access, if the office IP changed: open an SSH tunnel to the VM
(`ssh -L 8081:127.0.0.1:8081 you@remote.pandatechs.com`), then go to
http://localhost:8081/_admin/brand/.

### Command line (scripting)

Run on the server:

```bash
sudo /opt/panda-remote/server/scripts/panda-admin.sh branding set-logo    ~/logo.svg
sudo /opt/panda-remote/server/scripts/panda-admin.sh branding set-favicon ~/favicon.png
sudo /opt/panda-remote/server/scripts/panda-admin.sh branding reset            # both
sudo /opt/panda-remote/server/scripts/panda-admin.sh branding reset --logo     # or --favicon
sudo /opt/panda-remote/server/scripts/panda-admin.sh branding show             # what is live + client comparison
sudo /opt/panda-remote/server/scripts/panda-admin.sh branding history
```

### What files are accepted

- **PNG, SVG or ICO only**, recognized by the file's content, not its name. JPEG, GIF, WebP,
  PDF, programs and anything else are refused with a message saying what the file is.
- At most **2 MB**. Requests over 8 MB are stopped by Caddy.
- **Logo:** at least 32 px each way, at most 4096×4096, no longer than 8:1. Use 160 px tall or
  more (or an SVG) so it looks sharp. Wide wordmarks are fine.
- **Favicon:** square or nearly square (at most 1.25:1), at least 48×48. 512×512 or an SVG is
  best. Smaller files are enlarged for phones, with a warning.
- **PNG/ICO** files are decoded and re-encoded. Only the pixels are kept: EXIF, ICC profiles,
  text chunks and other metadata are dropped. Animated PNGs keep only the first frame.
  For an ICO, the largest image inside it is used.
- **SVG** files are parsed safely: a DOCTYPE or entities are refused outright. Only plain
  drawing elements are kept. Scripts, event handlers (`onload`…), `foreignObject`, embedded or
  external images, links, animations, and any external `url()`/`href`/`@import` are removed.
  The preview lists what was removed. The file must then render (with `rsvg-convert`).
  On the portal, SVGs are served with `Content-Security-Policy: sandbox`.
- A logo that is **mostly white on a transparent background** would disappear on the white
  page. The portal shows such a logo on a red (#DD3333) badge, and the preview tells you so.

### What is generated from one upload

From the **favicon**:
- `favicon.ico` (16/32/48)
- `favicon-16/32/48.png`
- `apple-touch-icon.png` (180, on white)
- `icon-192.png` and `icon-512.png` (web manifest)
- `favicon.svg` (if you uploaded an SVG)

From the **logo**:
- `logo.png` or `logo.svg`
- `og-image.png` (1200×630 social preview: white card, red bar, logo centred)

Also generated: `site.webmanifest` (theme colour #DD3333).

The portal's `<link rel=icon>`, apple-touch-icon, manifest, `og:image` and header `<img>` all
point at `/brand/<file>?v=<version>`. The version is a hash of the current set. A new upload
gets a new version, so visitors and caches see it immediately. Versioned URLs are cached for
a year; the pages themselves are always revalidated.

### Storage, backup, upgrades

`server/data/branding/` holds:
- `gens/<version>/`: complete sets, with the last 5 kept
- `current`: a symlink to the live set, switched atomically
- `history.jsonl`: who, when and what

It is outside git, so `deploy.sh`, `update.sh`, rollbacks and `install.sh` re-runs never touch
it. It is in the daily encrypted backup as `branding.tar`, and `restore.sh` puts it back.

- After an upgrade that changes how sets are generated, `panda-brand` rebuilds the live set
  from the stored uploads at start.
- While the logo or favicon is still the default, a new default committed to
  `portal/assets/` is picked up automatically. Your uploads are never overridden.

### Audit

Every change (set, reset) is written to the hash-chained audit log **before** it goes live.
The record holds:
- who did it, from which IP, and the action
- the new and previous set versions
- each file's type, size, dimensions and SHA-256

It never holds file contents. If the audit log cannot be written, the change is refused and
nothing changes. To see changes, use `panda-admin.sh branding history`, the admin page's
"Recent changes", or the audit events (`"kind": "branding"`), which `audit-verify.sh` checks
with the rest of the chain.

## Change the client program logo

The client logo is compiled into every client build. Changing it is a **client release**,
which you approve yourself.

```bash
client/scripts/set-client-logo.sh ~/new-panda-logo.png "new 2027 logo"
```

The script:
1. **Checks the file.** It must be PNG, SVG or ICO, at least 256 px, and square or nearly
   square. It strips metadata and pads to a square.
2. **Writes `client/branding/logo.png`** at 1024×1024. This is the single source image.
3. **Regenerates every client icon** into `client/branding/preview/`, using the same
   `make-icons.py` the build runs. That covers:
   - Windows exe and app `.ico`, and the **tray icon**
   - MSI banner and dialog images
   - macOS `.icns` and tray
   - Linux 32/64/128/256 icons
   - in-app logo, and the portable splash

   It also makes `preview/contact-sheet.png`: every icon on white and on dark, so you can
   check them.
4. **Adds an entry** to `docs/PENDING-CLIENT-RELEASE.md`. It does not build, tag or publish anything.

Then:
1. Commit on a branch, merge to `main`.
2. Run the CI dry run (Actions → *Panda Remote client build* → *Run workflow*, dry run ticked).
3. Test on the spare PC (SETH-CHECKLIST step 11).
4. Tag the release yourself: `git tag -a vX.Y.Z -m "..." && git push origin main vX.Y.Z`.
5. Mark the PENDING entry `[released vX.Y.Z]`.

When the release is published, the release's `manifest.json` records its logo. The fingerprint
is computed when CI stages the release. `/_admin/brand/` then shows the new client logo
next to the portal's.

It needs Python 3 with Pillow, plus `rsvg-convert` for SVG files. Without them, the script runs
inside the `panda-remote-brand` Docker image, which it builds from `server/brand/Dockerfile` if
needed.

## For developers

| Piece | Where |
|---|---|
| Service, admin page, CLI | `server/brand/brand.py` |
| Validation, sanitizing, generation | `server/brand/brand_assets.py` |
| Image (Alpine + Pillow + defusedxml + rsvg-convert) | `server/brand/Dockerfile` |
| Routing | `server/Caddyfile`: `/brand/` (assets) and `/_admin/brand*` (admin page) |
| Portal templates | `portal/index.html` and `portal/source.html`, rendered by Caddy's `templates` |
| Audit endpoint | `panda-audit` `/internal/event`: stack network only, never routed by Caddy |
| Tests | `server/tests/brand_image_test.py` (run by `run-brand-unit.sh`), the `t_branding` section of `test_server.py`, and the branding checks in `vm-install-test.sh` |
