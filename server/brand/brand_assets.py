"""Validation and generation of the portal's branding assets (no I/O beyond temp files).

Everything an upload goes through before it can reach the public portal:

  sniff()          PNG / ICO / SVG only, by content (never by file name)
  load_raster()    decode, size limits, first frame only, pixels copied into a fresh
                   image (drops EXIF, ICC, text chunks and any other metadata)
  sanitize_svg()   defusedxml (no DTD/entities), element + attribute allow-list,
                   only local (#id) references, no scripts/events/foreignObject/images
  check_logo() / check_favicon()   dimension rules, warnings
  build_set()      writes one complete asset set (logo, favicons, .ico, manifest,
                   Open Graph image) into a directory
"""
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile

from PIL import Image
import xml.etree.ElementTree as ET

BUILD_REV = "1"           # bump when the generated set changes shape; sets are rebuilt at start
MAX_SIDE = 4096           # raster uploads larger than this are refused
MAX_SVG_ELEMENTS = 20000
RED = (0xDD, 0x33, 0x33)
FAVICON_SIZES = (16, 32, 48)
Image.MAX_IMAGE_PIXELS = MAX_SIDE * MAX_SIDE

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XML_NS = "http://www.w3.org/XML/1998/namespace"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

# Static drawing elements only. Anything else (script, foreignObject, image, a, iframe,
# animate/set, feImage, metadata, editor namespaces ...) is removed with its children.
SVG_ELEMENTS = {
    "svg", "g", "defs", "title", "desc", "symbol", "use", "style",
    "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
    "text", "tspan", "textPath",
    "linearGradient", "radialGradient", "stop", "pattern", "clipPath", "mask",
    "filter", "feGaussianBlur", "feOffset", "feBlend", "feColorMatrix", "feComposite",
    "feFlood", "feMerge", "feMergeNode", "feMorphology", "feDropShadow",
}
BAD_CSS = re.compile(r"@import|expression\s*\(|javascript:|behavior\s*:|-moz-binding|url\s*\(\s*(?!['\"]?#)", re.I)


class BrandError(Exception):
    """A message that can be shown to the person who uploaded the file."""


def sha256(b):
    return hashlib.sha256(b).hexdigest()


# --------------------------------------------------------------------------- sniff
def sniff(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:4] == b"\x00\x00\x01\x00":
        return "ico"
    head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith((b"<?xml", b"<svg", b"<!--")) and b"<svg" in data[:65536]:
        return "svg"
    for magic, name in ((b"\xff\xd8\xff", "a JPEG"), (b"GIF8", "a GIF"), (b"RIFF", "a WebP"),
                        (b"BM", "a BMP"), (b"%PDF", "a PDF"), (b"MZ", "a Windows program"),
                        (b"PK\x03\x04", "a ZIP/Office"), (b"II*\x00", "a TIFF"), (b"MM\x00*", "a TIFF"),
                        (b"\x00\x00\x00", "an HEIC/AVIF/video")):
        if data.startswith(magic):
            raise BrandError(f"This is {name} file. Only PNG, SVG or ICO files are allowed.")
    raise BrandError("Unrecognised file type. Only PNG, SVG or ICO files are allowed.")


# --------------------------------------------------------------------------- raster
def load_raster(data, fmt):
    """Decode PNG/ICO into a clean RGBA image (pixels only: no metadata survives)."""
    try:
        im = Image.open(io.BytesIO(data))
        want = {"png": "PNG", "ico": "ICO"}[fmt]
        if im.format != want:
            raise BrandError(f"The file is not a valid {fmt.upper()} image.")
        if fmt == "ico":
            sizes = sorted(im.info.get("sizes") or [im.size], key=lambda s: s[0] * s[1])
            im = im.ico.getimage(sizes[-1])
        w, h = im.size
        if w > MAX_SIDE or h > MAX_SIDE:
            raise BrandError(f"The image is {w}×{h} pixels; the maximum is {MAX_SIDE}×{MAX_SIDE}.")
        if getattr(im, "n_frames", 1) > 1:
            im.seek(0)            # animated PNG: first frame only
        im.load()
        if im.mode not in ("RGBA", "RGB", "LA", "L", "P", "1"):
            im = im.convert("RGB") if im.mode != "I;16" else im.point(lambda v: v / 256).convert("RGB")
        im = im.convert("RGBA")
        clean = Image.frombytes("RGBA", im.size, im.tobytes())
    except BrandError:
        raise
    except Image.DecompressionBombError:
        raise BrandError(f"The image is too large (more than {MAX_SIDE}×{MAX_SIDE} pixels).")
    except Exception:
        raise BrandError(f"The file could not be read as a {fmt.upper()} image (damaged, or not really {fmt.upper()}).")
    if clean.getchannel("A").getextrema()[1] == 0:
        raise BrandError("The image is completely transparent.")
    return clean


# --------------------------------------------------------------------------- svg
def _local(tag):
    if tag.startswith("{"):
        ns, _, name = tag[1:].partition("}")
        return ns, name
    return "", tag


def sanitize_svg(data):
    """Return (clean_svg_bytes, width, height, removed_list). Raises BrandError."""
    import defusedxml.ElementTree as DET          # lazy: CI's release tooling imports this module
    from defusedxml import DefusedXmlException    # for fingerprint() with Pillow only
    try:
        root = DET.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except DefusedXmlException:
        raise BrandError("SVG files with a DOCTYPE or entity declarations are not allowed.")
    except ET.ParseError as e:
        raise BrandError(f"The SVG is not valid XML ({e}).")
    ns, name = _local(root.tag)
    if name != "svg" or ns not in ("", SVG_NS):
        raise BrandError("The file is XML but not an SVG image.")
    removed = []
    count = 0

    def clean(el):
        nonlocal count
        for child in list(el):
            count += 1
            if count > MAX_SVG_ELEMENTS:
                raise BrandError(f"The SVG is too complex (more than {MAX_SVG_ELEMENTS} elements).")
            cns, cname = _local(child.tag) if isinstance(child.tag, str) else ("x", "comment")
            if cns not in ("", SVG_NS) or cname not in SVG_ELEMENTS:
                removed.append(f"<{cname}>")
                el.remove(child)
                continue
            if cname == "style":
                css = "".join(child.itertext())
                if BAD_CSS.search(css):
                    removed.append("<style> with external references")
                    el.remove(child)
                    continue
                for sub in list(child):
                    child.remove(sub)
                child.text = css
            clean_attrs(child)
            clean(child)

    def clean_attrs(el):
        for key in list(el.attrib):
            val = el.attrib[key]
            kns, kname = _local(key)
            low = re.sub(r"[\s\x00-\x1f]", "", val).lower()
            bad = (
                kname.lower().startswith("on")
                or kns not in ("", XLINK_NS, XML_NS)
                or (kname == "href" and not val.startswith("#"))
                or "javascript:" in low or "vbscript:" in low or "data:" in low
                or (kname == "style" and BAD_CSS.search(val))
                or ("url(" in low and not re.fullmatch(r"[^()]*(url\(['\"]?#[^()]*\)[^()]*)+", low))
                or (kns == XML_NS and kname == "base")
            )
            if bad:
                removed.append(f"{kname}=\"…\"")
                del el.attrib[key]

    clean_attrs(root)
    clean(root)

    def num(v):
        m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*(px)?\s*", v or "")
        return float(m.group(1)) if m else None

    w = h = None
    vb = (root.get("viewBox") or "").replace(",", " ").split()
    if len(vb) == 4:
        try:
            w, h = float(vb[2]), float(vb[3])
        except ValueError:
            w = h = None
    if not (w and h):
        w, h = num(root.get("width")), num(root.get("height"))
    if not (w and h) or w <= 0 or h <= 0:
        raise BrandError("The SVG needs a viewBox (or a width and height in pixels) so it can be sized.")
    if not root.get("viewBox"):
        root.set("viewBox", f"0 0 {w:g} {h:g}")
    out = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return out, w, h, removed


def render_svg(svg_bytes, width=None, height=None):
    """Rasterise sanitized SVG with rsvg-convert (no network, temp dir only) -> RGBA image."""
    with tempfile.TemporaryDirectory() as d:
        src, dst = os.path.join(d, "in.svg"), os.path.join(d, "out.png")
        with open(src, "wb") as f:
            f.write(svg_bytes)
        cmd = ["rsvg-convert", "--format", "png", "--keep-aspect-ratio", "--output", dst]
        if width:
            cmd += ["--width", str(width)]
        if height:
            cmd += ["--height", str(height)]
        try:
            r = subprocess.run(cmd + [src], capture_output=True, timeout=30, cwd=d)
        except subprocess.TimeoutExpired:
            raise BrandError("The SVG took too long to draw.")
        if r.returncode != 0 or not os.path.exists(dst):
            raise BrandError("The SVG could not be drawn (unsupported or broken drawing).")
        with Image.open(dst) as im:
            im.load()
            img = im.convert("RGBA")
    if img.getchannel("A").getextrema()[1] == 0:
        raise BrandError("The SVG draws nothing visible.")
    return img


# --------------------------------------------------------------------------- checks
def _aspect(w, h):
    return max(w / h, h / w)


def check_logo(fmt, data):
    """-> (source dict, warnings). source = {'type', 'data'} normalized, ready to store."""
    warnings = []
    if fmt == "svg":
        svg, w, h, removed = sanitize_svg(data)
        if removed:
            warnings.append("Removed from the SVG for safety: " + ", ".join(sorted(set(removed))[:8]) + ".")
        if _aspect(w, h) > 8:
            raise BrandError(f"The logo is {w:g}×{h:g}: too long and thin (maximum 8:1).")
        render_svg(svg, height=160)          # proves it draws
        return {"type": "svg", "data": svg, "width": round(w), "height": round(h)}, warnings
    im = load_raster(data, fmt)
    w, h = im.size
    if w < 32 or h < 32:
        raise BrandError(f"The logo is only {w}×{h} pixels; at least 32 pixels each way is needed.")
    if _aspect(w, h) > 8:
        raise BrandError(f"The logo is {w}×{h}: too long and thin (maximum 8:1).")
    if h < 80:
        warnings.append(f"The logo is only {h} pixels tall and may look blurry on sharp screens; 160 px or taller is better.")
    if h > 320 or w > 1600:
        im.thumbnail((1600, 320), Image.LANCZOS)
    return {"type": "png", "data": png_bytes(im), "width": im.width, "height": im.height}, warnings


def check_favicon(fmt, data):
    warnings = []
    if fmt == "svg":
        svg, w, h, removed = sanitize_svg(data)
        if removed:
            warnings.append("Removed from the SVG for safety: " + ", ".join(sorted(set(removed))[:8]) + ".")
        if _aspect(w, h) > 1.25:
            raise BrandError(f"A favicon must be (nearly) square; this SVG is {w:g}×{h:g}.")
        render_svg(svg, width=64, height=64)
        return {"type": "svg", "data": svg, "width": round(w), "height": round(h)}, warnings
    im = load_raster(data, fmt)
    w, h = im.size
    if min(w, h) < 48:
        raise BrandError(f"The favicon is only {w}×{h} pixels; at least 48×48 is needed (512×512 is best).")
    if _aspect(w, h) > 1.25:
        raise BrandError(f"A favicon must be (nearly) square; this image is {w}×{h}.")
    if min(w, h) < 180:
        warnings.append(f"The favicon is {w}×{h}; phones use 180–512 px icons, so those will be enlarged and soft. 512×512 is best.")
    return {"type": "png", "data": png_bytes(square(im, 512)), "width": 512, "height": 512}, warnings


# --------------------------------------------------------------------------- helpers
def png_bytes(im):
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def square(im, size):
    """Pad to a transparent square, then resize to size×size."""
    s = max(im.size)
    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    canvas.alpha_composite(im, ((s - im.width) // 2, (s - im.height) // 2))
    return canvas.resize((size, size), Image.LANCZOS)


def on_white(im):
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    bg.alpha_composite(im)
    return bg


def logo_raster(src, height=320):
    if src["type"] == "svg":
        return render_svg(src["data"], height=height)
    return Image.open(io.BytesIO(src["data"])).convert("RGBA")


def favicon_master(src):
    if src["type"] == "svg":
        return square(render_svg(src["data"], width=512, height=512), 512)
    return square(Image.open(io.BytesIO(src["data"])).convert("RGBA"), 512)


def needs_backing(im):
    """True when a transparent logo is mostly very light, i.e. nearly invisible on white."""
    a = im.getchannel("A")
    if a.getextrema()[0] >= 250:
        return False                       # opaque: the image brings its own background
    small = im.copy()
    small.thumbnail((128, 128))
    px = [p for p in small.getdata() if p[3] >= 128]
    if not px:
        return False

    def lum(c):
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    light = sum(1 for r, g, b, _ in px if (0.2126 * lum(r) + 0.7152 * lum(g) + 0.0722 * lum(b)) > 0.6)
    return light / len(px) >= 0.85


def fingerprint(im):
    """64-bit difference hash of the image as it looks on white (for 'same logo?' checks)."""
    g = square(on_white(im), 64)
    g = on_white(g).convert("L").resize((9, 8), Image.LANCZOS)
    p = list(g.getdata())
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (p[y * 9 + x] > p[y * 9 + x + 1])
    return f"{bits:016x}"


def same_picture(fp1, fp2, tolerance=10):
    if not fp1 or not fp2:
        return None
    return bin(int(fp1, 16) ^ int(fp2, 16)).count("1") <= tolerance


def version_of(logo, fav):
    h = hashlib.sha256()
    for part in (BUILD_REV, logo["type"], logo["data"], fav["type"], fav["data"]):
        h.update(part if isinstance(part, bytes) else part.encode())
        h.update(b"\0")
    return h.hexdigest()[:12]


# --------------------------------------------------------------------------- build
def build_set(out, logo, fav, version, title="Panda Remote Support"):
    """Write the complete asset set for (logo, fav) into directory out."""
    os.makedirs(out, exist_ok=True)

    def write(name, data):
        with open(os.path.join(out, name), "wb") as f:
            f.write(data)

    def save(name, im):
        write(name, png_bytes(im))

    # sources (kept so the set can be rebuilt after an upgrade)
    write(f"src-logo.{logo['type']}", logo["data"])
    write(f"src-favicon.{fav['type']}", fav["data"])

    # portal logo
    lr = logo_raster(logo)
    if logo["type"] == "svg":
        write("logo.svg", logo["data"])
        logo_file = "logo.svg"
    else:
        write("logo.png", logo["data"])
        logo_file = "logo.png"
    dark = needs_backing(lr)

    # favicons
    fm = favicon_master(fav)
    for s in FAVICON_SIZES:
        save(f"favicon-{s}.png", fm.resize((s, s), Image.LANCZOS))
    buf = io.BytesIO()
    fm.save(buf, "ICO", sizes=[(s, s) for s in FAVICON_SIZES])
    write("favicon.ico", buf.getvalue())
    if fav["type"] == "svg":
        write("favicon.svg", fav["data"])
    save("apple-touch-icon.png", on_white(fm.resize((180, 180), Image.LANCZOS)).convert("RGB"))
    save("icon-192.png", fm.resize((192, 192), Image.LANCZOS))
    save("icon-512.png", fm)

    # Open Graph / social preview: white card, red top bar, logo centred
    og = Image.new("RGBA", (1200, 630), (255, 255, 255, 255))
    og.paste(Image.new("RGBA", (1200, 12), RED + (255,)), (0, 0))
    lg = lr.copy()
    lg.thumbnail((760, 340), Image.LANCZOS)
    if lg.width < 380 and lg.height < 170:          # small source: enlarge, it's a preview card
        f = min(760 / lg.width, 340 / lg.height)
        lg = lr.resize((max(1, int(lr.width * f)), max(1, int(lr.height * f))), Image.LANCZOS)
    x, y = (1200 - lg.width) // 2, (630 - lg.height) // 2 + 6
    if dark:
        pad = 28
        card = Image.new("RGBA", (lg.width + 2 * pad, lg.height + 2 * pad), RED + (255,))
        og.alpha_composite(card, (x - pad, y - pad))
    og.alpha_composite(lg, (x, y))
    save("og-image.png", og.convert("RGB"))

    manifest = {
        "name": title, "short_name": "Panda Remote", "start_url": "/", "display": "browser",
        "background_color": "#ffffff", "theme_color": "#DD3333",
        "icons": [
            {"src": f"/brand/icon-192.png?v={version}", "sizes": "192x192", "type": "image/png"},
            {"src": f"/brand/icon-512.png?v={version}", "sizes": "512x512", "type": "image/png"},
        ],
    }
    write("site.webmanifest", json.dumps(manifest, indent=2).encode())
    write("logo-file", logo_file.encode())
    if dark:
        write("on-dark", b"1")
    write("v", version.encode())
    return {"logo_file": logo_file, "on_dark": dark, "fingerprint": fingerprint(lr),
            "favicon_fingerprint": fingerprint(fm)}


def data_url_png(im, size=128):
    im = im.copy()
    im.thumbnail((size, size), Image.LANCZOS)
    return "data:image/png;base64," + base64.b64encode(png_bytes(im)).decode()
