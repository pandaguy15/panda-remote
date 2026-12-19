#!/usr/bin/env python3
"""Derive every icon/logo asset in the RustDesk tree from ONE source image.

    python3 make-icons.py <logo.png> <rustdesk-tree>

The single swap-in asset is client/branding/logo.png (square PNG, transparent
background, >= 1024x1024). Requires Pillow.
"""
import os
import sys

from PIL import Image

src, tree = sys.argv[1], sys.argv[2]
logo = Image.open(src).convert("RGBA")
if logo.width != logo.height:
    sys.exit(f"logo must be square, got {logo.size} (client/scripts/set-client-logo.sh pads it for you)")
if logo.width < 512:
    print(f"warning: logo is only {logo.width}px; 1024px+ recommended", file=sys.stderr)


def p(*parts):
    return os.path.join(tree, *parts)


def png(path, size):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    logo.resize((size, size), Image.LANCZOS).save(path, optimize=True)
    print("png ", path)


def ico(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    logo.save(path, sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    print("ico ", path)


def icns(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    logo.resize((1024, 1024), Image.LANCZOS).save(path)
    print("icns", path)


def banner(path, w, h, pad=4):
    """Logo centred on white, for the portable packer's extraction splash."""
    canvas = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    s = h - 2 * pad
    canvas.alpha_composite(logo.resize((s, s), Image.LANCZOS), ((w - s) // 2, pad))
    canvas.convert("RGB").save(path, optimize=True)
    print("png ", path)


def bmp(path, w, h, logo_box, left_panel=None):
    """WiX installer artwork (24-bit BMP): white, optional red side panel, logo in logo_box."""
    if not os.path.isdir(os.path.dirname(os.path.dirname(path))):
        return                                   # tree without res/msi (e.g. preview run)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    canvas = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    if left_panel:
        canvas.paste(Image.new("RGBA", (left_panel, h), (0xDD, 0x33, 0x33, 255)), (0, 0))
        disc = Image.new("RGBA", (logo_box[2] + 16, logo_box[2] + 16), (255, 255, 255, 255))
        canvas.alpha_composite(disc, (logo_box[0] - 8, logo_box[1] - 8))
    s = logo_box[2]
    canvas.alpha_composite(logo.resize((s, s), Image.LANCZOS), (logo_box[0], logo_box[1]))
    canvas.convert("RGB").save(path, "BMP")
    print("bmp ", path)


# Windows: exe/dll/tray/installer icons
ico(p("res", "icon.ico"))
ico(p("res", "tray-icon.ico"))          # Windows/Linux tray (src/tray.rs include_bytes!)
ico(p("flutter", "windows", "runner", "resources", "app_icon.ico"))
# Generic PNGs used by tray, Linux packaging, About etc.
png(p("res", "icon.png"), 512)
png(p("res", "32x32.png"), 32)
png(p("res", "64x64.png"), 64)
png(p("res", "128x128.png"), 128)
png(p("res", "128x128@2x.png"), 256)
png(p("res", "mac-icon.png"), 1024)
png(p("res", "mac-tray-dark-x2.png"), 44)
png(p("res", "mac-tray-light-x2.png"), 44)
# Flutter UI assets (assets/ is listed wholesale in pubspec.yaml)
png(p("flutter", "assets", "icon.png"), 256)
png(p("flutter", "assets", "logo.png"), 256)
png(p("flutter", "assets", "panda_logo.png"), 256)
# macOS bundle icon
icns(p("flutter", "macos", "Runner", "AppIcon.icns"))
# MSI (upstream WiX project picks these up when present: res/msi/preprocess.py)
bmp(p("res", "msi", "Package", "Resources", "WixUIBannerBmp.bmp"), 493, 58, (493 - 52, 3, 48))
bmp(p("res", "msi", "Package", "Resources", "WixUIDialogBmp.bmp"), 493, 312, (34, 40, 96), left_panel=164)
# Portable packer splash (shown while the single-file exe self-extracts)
label = p("libs", "portable", "src", "res", "label.png")
if os.path.exists(os.path.dirname(label)):
    banner(label, 96, 32)
