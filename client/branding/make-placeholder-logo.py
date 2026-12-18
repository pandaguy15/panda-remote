#!/usr/bin/env python3
"""Generate the PLACEHOLDER Panda logo (client/branding/logo.png, 1024x1024).

Replace logo.png with the final art (square PNG, transparent background,
>= 1024x1024) — every icon/ico/icns/splash is derived from it by
client/scripts/make-icons.py at build time. This script only exists so the
repo has something to build with until then.
"""
import sys
from PIL import Image, ImageDraw

S = 1024
RED = (221, 51, 51, 255)      # #DD3333
WHITE = (255, 255, 255, 255)
INK = (31, 35, 40, 255)

img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([32, 32, S - 32, S - 32], radius=220, fill=RED)
# ears
for cx in (300, 724):
    d.ellipse([cx - 120, 170, cx + 120, 410], fill=INK)
# face
d.ellipse([190, 250, 834, 860], fill=WHITE)
# eye patches + eyes
for cx, tilt in ((385, -1), (639, 1)):
    d.ellipse([cx - 95, 450, cx + 95, 620], fill=INK)
    d.ellipse([cx - 28 + tilt * 10, 505, cx + 28 + tilt * 10, 561], fill=WHITE)
# nose + mouth
d.ellipse([462, 640, 562, 710], fill=INK)
d.arc([430, 660, 512, 760], start=20, end=160, fill=INK, width=14)
d.arc([512, 660, 594, 760], start=20, end=160, fill=INK, width=14)

out = sys.argv[1] if len(sys.argv) > 1 else "logo.png"
img.save(out, optimize=True)
print("wrote", out)
