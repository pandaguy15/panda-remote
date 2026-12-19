#!/usr/bin/env python3
"""Install a new client program logo (the one source image every client icon comes from).

    client/scripts/set-client-logo.sh NEW-LOGO.(png|svg|ico)     (wrapper: runs this in Docker
                                                                  if Pillow is not installed)
What it does:
  1. checks the image (PNG, SVG or ICO; at least 256 px; square or nearly square),
     strips metadata, pads it to a square on transparent and writes
     client/branding/logo.png at 1024x1024;
  2. regenerates EVERY client icon from it into client/branding/preview/ (the same
     make-icons.py the build runs: Windows .ico + tray, MSI banner/dialog, macOS .icns,
     Linux sizes, in-app logo) and a contact sheet preview/contact-sheet.png to look at;
  3. adds an entry to docs/PENDING-CLIENT-RELEASE.md (a client logo change is a client
     release: Seth approves and tags it; nothing is published by this script).
"""
import datetime
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT = os.path.dirname(HERE)
REPO = os.path.dirname(CLIENT)
LOGO = os.path.join(CLIENT, "branding", "logo.png")
PREVIEW = os.path.join(CLIENT, "branding", "preview")
PENDING = os.path.join(REPO, "docs", "PENDING-CLIENT-RELEASE.md")


def die(msg):
    sys.exit(f"set-client-logo: {msg}")


def load(path):
    data = open(path, "rb").read()
    if len(data) > 20 * 1024 * 1024:
        die("file larger than 20 MB")
    if data.startswith(b"\x89PNG\r\n\x1a\n") or data[:4] == b"\x00\x00\x01\x00":
        im = Image.open(io.BytesIO(data))
        if im.format == "ICO":
            im = im.ico.getimage(max(im.info.get("sizes") or [im.size], key=lambda s: s[0] * s[1]))
        im.load()
        return im.convert("RGBA")
    head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith((b"<?xml", b"<svg", b"<!--")) and b"<svg" in data[:65536]:
        if b"<!DOCTYPE" in data[:4096] or b"<!ENTITY" in data:
            die("SVG with DOCTYPE/entities is not accepted")
        if not shutil.which("rsvg-convert"):
            die("SVG needs rsvg-convert (apt install librsvg2-bin), or run set-client-logo.sh which uses Docker")
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "o.png")
            r = subprocess.run(["rsvg-convert", "--format", "png", "--keep-aspect-ratio", "--width", "1024",
                                "--height", "1024", "--output", out, path], capture_output=True, timeout=60)
            if r.returncode != 0:
                die(f"rsvg-convert could not draw the SVG: {r.stderr.decode()[:200]}")
            return Image.open(out).convert("RGBA")
    die("only PNG, SVG or ICO files are accepted")


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return 2
    src = sys.argv[1]
    note = " ".join(sys.argv[2:]).strip()
    im = load(src)
    w, h = im.size
    if min(w, h) < 256:
        die(f"image is {w}x{h}; at least 256x256 is needed (1024x1024 recommended)")
    if max(w / h, h / w) > 1.25:
        die(f"image is {w}x{h}; the program icon must be square or nearly square")
    if im.getchannel("A").getextrema()[1] == 0:
        die("image is completely transparent")
    s = max(w, h)
    sq = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    sq.alpha_composite(im, ((s - w) // 2, (s - h) // 2))
    sq = sq.resize((1024, 1024), Image.LANCZOS)
    clean = Image.frombytes("RGBA", sq.size, sq.tobytes())       # pixels only, no metadata
    old = hashlib.sha256(open(LOGO, "rb").read()).hexdigest() if os.path.exists(LOGO) else None
    buf = io.BytesIO()
    clean.save(buf, "PNG", optimize=True)
    new = hashlib.sha256(buf.getvalue()).hexdigest()
    if new == old:
        print("set-client-logo: client/branding/logo.png already has this image; nothing to do")
        return 0
    with open(LOGO, "wb") as f:
        f.write(buf.getvalue())
    print(f"wrote client/branding/logo.png (1024x1024, sha256 {new[:16]}...)")
    if min(w, h) < 1024:
        print(f"note: the source is {w}x{h}; it was enlarged to 1024x1024 (a 1024 px source looks sharper on macOS)")

    # 2. regenerate every icon exactly as the build does, into preview/
    shutil.rmtree(PREVIEW, ignore_errors=True)
    tree = os.path.join(PREVIEW, "tree")
    for d in (("res", "msi", "Package"), ("libs", "portable", "src", "res")):
        os.makedirs(os.path.join(tree, *d), exist_ok=True)
    r = subprocess.run([sys.executable, os.path.join(HERE, "make-icons.py"), LOGO, tree], capture_output=True, text=True)
    if r.returncode != 0:
        die(f"make-icons.py failed: {r.stdout}{r.stderr}")
    made = [ln.split(None, 1)[1] for ln in r.stdout.splitlines() if ln.strip()]
    print(f"regenerated {len(made)} client icons into client/branding/preview/tree/")
    sheet(made)
    # 3. pending client release entry
    pending_entry(new, old, os.path.basename(src), len(made), note)
    print("added an entry to docs/PENDING-CLIENT-RELEASE.md\n")
    print("next: look at client/branding/preview/contact-sheet.png, then commit on a branch, merge,\n"
          "run the CI dry run, test on the spare PC and tag the client release yourself (SETH-CHECKLIST).")
    return 0


def sheet(files):
    tiles = []
    for f in files:
        try:
            im = Image.open(f)
            if im.format == "ICO":
                im = im.ico.getimage(max(im.info["sizes"], key=lambda s: s[0]))
            tiles.append((os.path.relpath(f, os.path.join(PREVIEW, "tree")), im.convert("RGBA")))
        except Exception:
            pass
    cell, cols = 160, 5
    rows = (len(tiles) + cols - 1) // cols
    canvas = Image.new("RGBA", (cols * cell, rows * cell * 2), (255, 255, 255, 255))
    for i, (_name, im) in enumerate(tiles):
        x, y = (i % cols) * cell, (i // cols) * cell * 2
        for j, bg in enumerate(((255, 255, 255, 255), (40, 40, 40, 255))):   # light and dark backgrounds
            box = Image.new("RGBA", (cell - 8, cell - 8), bg)
            t = im.copy()
            t.thumbnail((cell - 24, cell - 24), Image.LANCZOS)
            box.alpha_composite(t, ((box.width - t.width) // 2, (box.height - t.height) // 2))
            canvas.alpha_composite(box, (x + 4, y + j * cell + 4))
    canvas.convert("RGB").save(os.path.join(PREVIEW, "contact-sheet.png"))
    with open(os.path.join(PREVIEW, "contact-sheet.txt"), "w") as f:
        f.write("contact-sheet.png: each icon on white (top) and dark (bottom), left to right, row by row:\n")
        f.writelines(f"  {n}\n" for n, _ in tiles)
    print("contact sheet: client/branding/preview/contact-sheet.png")


def pending_entry(new, old, name, count, note):
    day = datetime.date.today().isoformat()
    entry = f"""## {day} client logo change

- Why: new client program logo{(": " + note) if note else ""} (source file `{name}`)
- Commits: (fill in after merging)
- Affects: all (Support exe, Service MSI, Technician, macOS, Linux): icon, tray icon, installer images, in-app logo
- Tests: client/scripts/set-client-logo.sh regenerated {count} icons from client/branding/logo.png
  (sha256 {new}{f", was {old}" if old else ""}); preview client/branding/preview/contact-sheet.png
- Not tested: how Windows shows the new icon in Explorer/taskbar/tray and the MSI dialogs (spare PC);
  the portal's admin page (/_admin/brand/) shows the logo of the PUBLISHED client until this is released
- Risk / rollback: cosmetic; revert client/branding/logo.png (git) and release again, or roll the portal back
  (server/scripts/rollback.sh portal)

"""
    text = open(PENDING).read()
    marker = "<!-- Open entries go below this line, newest first. -->"
    if marker not in text:
        die("docs/PENDING-CLIENT-RELEASE.md has no entries marker")
    text = text.replace(marker, marker + "\n\n" + entry.rstrip() + "\n", 1)
    with open(PENDING, "w") as f:
        f.write(text)


if __name__ == "__main__":
    sys.exit(main())
