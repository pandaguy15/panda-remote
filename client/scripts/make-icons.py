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
    sys.exit(f"logo must be square, got {logo.size}")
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


# Windows: exe/dll/tray/installer icons
ico(p("res", "icon.ico"))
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
# Portable packer splash (shown while the single-file exe self-extracts)
label = p("libs", "portable", "src", "res", "label.png")
if os.path.exists(os.path.dirname(label)):
    banner(label, 96, 32)
