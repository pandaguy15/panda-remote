#!/usr/bin/env python3
"""Unit tests for panda-brand (upload validation, SVG sanitizing, asset generation,
publish/reset/persistence). Run inside the panda-brand image (Pillow, defusedxml,
rsvg-convert):

    server/tests/run-brand-unit.sh
"""
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "brand"))

from PIL import Image, PngImagePlugin  # noqa: E402

import brand_assets as BA  # noqa: E402
from brand_assets import BrandError  # noqa: E402


def png(w=200, h=100, color=(20, 20, 20, 255), meta=False, mode="RGBA"):
    im = Image.new(mode, (w, h), color if mode == "RGBA" else color[:3])
    buf = io.BytesIO()
    if meta:
        info = PngImagePlugin.PngInfo()
        info.add_text("Author", "SECRET-AUTHOR-NAME")
        info.add_text("Comment", "<script>alert(1)</script>")
        im.save(buf, "PNG", pnginfo=info, exif=b"Exif\x00\x00MM\x00*\x00\x00\x00\x08\x00\x00")
    else:
        im.save(buf, "PNG")
    return buf.getvalue()


def ico(sizes=(16, 32, 64)):
    im = Image.new("RGBA", (max(sizes), max(sizes)), (200, 30, 30, 255))
    buf = io.BytesIO()
    im.save(buf, "ICO", sizes=[(s, s) for s in sizes])
    return buf.getvalue()


def chunks(data):
    out, i = [], 8
    while i < len(data):
        n = struct.unpack(">I", data[i:i + 4])[0]
        out.append(data[i + 4:i + 8].decode("latin1"))
        i += 12 + n
    return out


GOOD_SVG = b'''<?xml version="1.0"?>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 200 100">
  <defs><linearGradient id="g"><stop offset="0" stop-color="#DD3333"/><stop offset="1" stop-color="#000"/></linearGradient>
  <path id="p" d="M10 10 H 190 V 90 H 10 Z"/></defs>
  <style>.a{fill:url(#g)}</style>
  <use xlink:href="#p" class="a"/><circle cx="50" cy="50" r="30" fill="url(#g)"/>
</svg>'''


class Sniff(unittest.TestCase):
    def test_types(self):
        self.assertEqual(BA.sniff(png()), "png")
        self.assertEqual(BA.sniff(ico()), "ico")
        self.assertEqual(BA.sniff(GOOD_SVG), "svg")
        self.assertEqual(BA.sniff(b"\xef\xbb\xbf  <svg xmlns='http://www.w3.org/2000/svg'/>"), "svg")

    def test_wrong_types_named(self):
        for data, word in ((b"\xff\xd8\xff\xe0JFIF", "JPEG"), (b"GIF89a....", "GIF"), (b"MZ\x90\x00", "program"),
                           (b"PK\x03\x04", "ZIP"), (b"%PDF-1.7", "PDF"), (b"RIFF....WEBP", "WebP")):
            with self.assertRaises(BrandError) as c:
                BA.sniff(data)
            self.assertIn(word, str(c.exception))
            self.assertIn("Only PNG, SVG or ICO", str(c.exception))

    def test_unknown(self):
        with self.assertRaises(BrandError):
            BA.sniff(b"hello world")
        with self.assertRaises(BrandError):
            BA.sniff(b"<html><script>x</script></html>")


class Raster(unittest.TestCase):
    def test_metadata_stripped(self):
        src, _ = BA.check_logo("png", png(meta=True))
        self.assertNotIn(b"SECRET-AUTHOR-NAME", src["data"])
        self.assertNotIn(b"script", src["data"])
        c = chunks(src["data"])
        for bad in ("tEXt", "zTXt", "iTXt", "eXIf", "iCCP", "tIME"):
            self.assertNotIn(bad, c)

    def test_png_named_png_but_jpeg(self):
        buf = io.BytesIO()
        Image.new("RGB", (100, 100)).save(buf, "JPEG")
        with self.assertRaises(BrandError):
            BA.check_logo(BA.sniff(buf.getvalue()) if False else "png", buf.getvalue())

    def test_truncated(self):
        with self.assertRaises(BrandError) as c:
            BA.check_logo("png", png()[:60])
        self.assertIn("could not be read", str(c.exception))

    def test_dimensions(self):
        with self.assertRaises(BrandError):
            BA.check_logo("png", png(20, 20))                 # too small
        with self.assertRaises(BrandError):
            BA.check_logo("png", png(900, 100))               # 9:1
        with self.assertRaises(BrandError) as c:
            BA.check_logo("png", png(5000, 1000, mode="RGB"))
        self.assertIn("4096", str(c.exception))
        _, w = BA.check_logo("png", png(120, 40))
        self.assertTrue(any("blurry" in x for x in w))

    def test_bomb(self):
        # 20000x20000 header, tiny file: must be refused before decoding
        ihdr = struct.pack(">IIBBBBB", 20000, 20000, 8, 6, 0, 0, 0)
        def chunk(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
        data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"\0" * 100)) + chunk(b"IEND", b"")
        with self.assertRaises(BrandError):
            BA.check_logo("png", data)

    def test_transparent(self):
        with self.assertRaises(BrandError) as c:
            BA.check_logo("png", png(color=(0, 0, 0, 0)))
        self.assertIn("transparent", str(c.exception))

    def test_large_logo_downscaled(self):
        src, _ = BA.check_logo("png", png(2000, 1000, mode="RGB"))
        self.assertLessEqual(src["height"], 320)
        self.assertLessEqual(src["width"], 1600)

    def test_favicon(self):
        with self.assertRaises(BrandError):
            BA.check_favicon("png", png(300, 100))            # not square
        with self.assertRaises(BrandError):
            BA.check_favicon("png", png(32, 32))              # too small
        src, w = BA.check_favicon("png", png(64, 64))
        self.assertTrue(any("512" in x for x in w))
        self.assertEqual(Image.open(io.BytesIO(src["data"])).size, (512, 512))

    def test_ico_upload_uses_largest_frame(self):
        src, _ = BA.check_favicon("ico", ico((16, 32, 128)))
        self.assertEqual(src["type"], "png")
        src2, _ = BA.check_logo("ico", ico((16, 64)))
        self.assertEqual((src2["width"], src2["height"]), (64, 64))


class Svg(unittest.TestCase):
    def clean(self, data):
        out, w, h, removed = BA.sanitize_svg(data)
        return out.decode(), removed

    def test_good_svg_kept(self):
        out, removed = self.clean(GOOD_SVG)
        self.assertEqual(removed, [])
        self.assertIn('url(#g)', out)
        self.assertIn('href="#p"', out)
        src, _ = BA.check_logo("svg", GOOD_SVG)
        self.assertEqual((src["width"], src["height"]), (200, 100))

    def test_script_and_events_removed(self):
        evil = b'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" onload="alert(1)">
<script>alert(document.cookie)</script><script xlink:href="https://evil.example/x.js" xmlns:xlink="http://www.w3.org/1999/xlink"/>
<rect width="10" height="10" onclick="steal()" onmouseover="x()" fill="red"/>
<foreignObject><body xmlns="http://www.w3.org/1999/xhtml"><iframe src="https://evil.example"/></body></foreignObject>
<a href="javascript:alert(1)"><rect width="5" height="5"/></a>
<image href="https://evil.example/track.png" width="10" height="10"/>
<use href="https://evil.example/sprite.svg#icon"/>
<animate attributeName="href" to="javascript:alert(1)"/><set attributeName="onload" to="alert(1)"/>
<rect width="1" height="1" style="fill:url(https://evil.example/t)"/>
<rect width="1" height="1" fill="url(https://evil.example/t)"/>
<style>@import url("https://evil.example/x.css"); .a{fill:red}</style>
<style>.b{background:url(https://evil.example/t.png)}</style>
<rect width="1" height="1" xml:base="https://evil.example/"/>
</svg>'''
        out, removed = self.clean(evil)
        low = out.lower()
        for bad in ("script", "onload", "onclick", "onmouseover", "foreignobject", "iframe", "javascript:",
                    "evil.example", "<image", "<a ", "animate", "<set", "@import", "xml:base"):
            self.assertNotIn(bad, low, bad)
        self.assertIn("rect", low)
        self.assertTrue(removed)
        BA.render_svg(out.encode(), height=64)          # still draws

    def test_doctype_entities_refused(self):
        bomb = b'''<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><text>&b;</text></svg>'''
        xxe = b'''<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><text>&x;</text></svg>'''
        for d in (bomb, xxe):
            with self.assertRaises(BrandError) as c:
                BA.sanitize_svg(d)
            self.assertIn("DOCTYPE", str(c.exception))

    def test_not_svg_or_unsized(self):
        with self.assertRaises(BrandError):
            BA.sanitize_svg(b'<html xmlns="http://www.w3.org/1999/xhtml"/>')
        with self.assertRaises(BrandError):
            BA.sanitize_svg(b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>')
        with self.assertRaises(BrandError):
            BA.sanitize_svg(b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><rect')
        out, w, h, _ = BA.sanitize_svg(b'<svg xmlns="http://www.w3.org/2000/svg" width="64px" height="32"><rect width="9" height="9"/></svg>')
        self.assertEqual((w, h), (64, 32))
        self.assertIn(b'viewBox="0 0 64 32"', out)

    def test_svg_draws_nothing(self):
        with self.assertRaises(BrandError):
            BA.check_logo("svg", b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"></svg>')

    def test_svg_favicon_shape(self):
        with self.assertRaises(BrandError):
            BA.check_favicon("svg", GOOD_SVG)          # 2:1
        sq = GOOD_SVG.replace(b'viewBox="0 0 200 100"', b'viewBox="0 0 100 100"')
        src, _ = BA.check_favicon("svg", sq)
        self.assertEqual(src["type"], "svg")


class Build(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_full_set(self):
        logo, _ = BA.check_logo("png", png(400, 120, (30, 30, 30, 255)))
        fav, _ = BA.check_favicon("png", png(512, 512, (221, 51, 51, 255)))
        v = BA.version_of(logo, fav)
        info = BA.build_set(self.d, logo, fav, v)
        files = set(os.listdir(self.d))
        for f in ("logo.png", "favicon.ico", "favicon-16.png", "favicon-32.png", "favicon-48.png",
                  "apple-touch-icon.png", "icon-192.png", "icon-512.png", "og-image.png",
                  "site.webmanifest", "v", "logo-file", "src-logo.png", "src-favicon.png"):
            self.assertIn(f, files)
        self.assertNotIn("on-dark", files)
        for name, size in (("favicon-16.png", 16), ("favicon-32.png", 32), ("favicon-48.png", 48),
                           ("apple-touch-icon.png", 180), ("icon-192.png", 192), ("icon-512.png", 512),
                           ("og-image.png", (1200, 630))):
            im = Image.open(os.path.join(self.d, name))
            self.assertEqual(im.size, size if isinstance(size, tuple) else (size, size), name)
        self.assertEqual(Image.open(os.path.join(self.d, "apple-touch-icon.png")).mode, "RGB")  # opaque
        ic = Image.open(os.path.join(self.d, "favicon.ico"))
        self.assertEqual(sorted(ic.info["sizes"]), [(16, 16), (32, 32), (48, 48)])
        m = json.load(open(os.path.join(self.d, "site.webmanifest")))
        self.assertEqual(m["theme_color"], "#DD3333")
        self.assertTrue(all(i["src"].endswith("?v=" + v) for i in m["icons"]))
        self.assertEqual(open(os.path.join(self.d, "v")).read(), v)
        self.assertEqual(len(info["fingerprint"]), 16)

    def test_svg_set(self):
        logo, _ = BA.check_logo("svg", GOOD_SVG)
        fav, _ = BA.check_favicon("svg", GOOD_SVG.replace(b"0 0 200 100", b"0 0 100 100"))
        BA.build_set(self.d, logo, fav, BA.version_of(logo, fav))
        self.assertEqual(open(os.path.join(self.d, "logo-file")).read(), "logo.svg")
        self.assertTrue(os.path.exists(os.path.join(self.d, "favicon.svg")))
        self.assertEqual(Image.open(os.path.join(self.d, "icon-512.png")).size, (512, 512))

    def test_light_logo_gets_backing(self):
        white = Image.new("RGBA", (300, 100), (0, 0, 0, 0))
        white.paste(Image.new("RGBA", (260, 60), (255, 255, 255, 255)), (20, 20))
        buf = io.BytesIO()
        white.save(buf, "PNG")
        logo, _ = BA.check_logo("png", buf.getvalue())
        self.assertTrue(BA.needs_backing(BA.logo_raster(logo)))
        dark, _ = BA.check_logo("png", png(300, 100, (10, 10, 10, 255)))
        self.assertFalse(BA.needs_backing(BA.logo_raster(dark)))
        fav, _ = BA.check_favicon("png", png(512, 512))
        info = BA.build_set(self.d, logo, fav, "x")
        self.assertTrue(info["on_dark"])
        self.assertTrue(os.path.exists(os.path.join(self.d, "on-dark")))

    def test_version_and_fingerprint(self):
        a, _ = BA.check_logo("png", png(200, 100, (10, 10, 10, 255)))
        b, _ = BA.check_logo("png", png(200, 100, (10, 10, 11, 255)))
        f, _ = BA.check_favicon("png", png(64, 64))
        self.assertEqual(BA.version_of(a, f), BA.version_of(dict(a), dict(f)))
        self.assertNotEqual(BA.version_of(a, f), BA.version_of(b, f))
        im = Image.new("RGBA", (256, 256), (255, 255, 255, 255))
        im.paste(Image.new("RGBA", (128, 128), (221, 51, 51, 255)), (0, 0))
        fp1 = BA.fingerprint(im)
        fp2 = BA.fingerprint(im.resize((100, 100)))
        im2 = im.transpose(Image.FLIP_LEFT_RIGHT)
        self.assertTrue(BA.same_picture(fp1, fp2))
        self.assertFalse(BA.same_picture(fp1, BA.fingerprint(im2)))


class Store(unittest.TestCase):
    """apply_change / ensure_current against a temp DATA_DIR, audit stubbed."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.defaults = os.path.join(self.root, "defaults")
        os.makedirs(self.defaults)
        open(os.path.join(self.defaults, "logo.png"), "wb").write(png(256, 256, (20, 20, 20, 255)))
        open(os.path.join(self.defaults, "favicon.png"), "wb").write(png(256, 256, (221, 51, 51, 255)))
        os.environ.update(DATA_DIR=os.path.join(self.root, "data"), DEFAULTS_DIR=self.defaults,
                          DOWNLOADS_DIR=os.path.join(self.root, "dl"))
        sys.modules.pop("brand", None)
        import brand
        self.b = brand
        self.audits = []
        self.fail_audit = False

        def audit(rec):
            if self.fail_audit:
                raise BrandError("audit log unavailable (test); nothing was changed")
            self.audits.append(rec)
        brand.audit = audit

    def tearDown(self):
        shutil.rmtree(self.root)

    def live(self):
        return open(os.path.join(self.b.DATA, "current", "v")).read()

    def test_init_set_reset(self):
        st0 = self.b.ensure_current()
        v0 = self.live()
        self.assertEqual(st0["logo"]["source"], "default")
        self.assertEqual(self.audits, [])                     # init is not a person's change
        logo, _ = BA.check_logo("png", png(300, 100, (0, 0, 200, 255)))
        st1 = self.b.apply_change("set-logo", "seth", "1.2.3.4", logo=logo)
        self.assertNotEqual(self.live(), v0)
        self.assertEqual(st1["logo"]["source"], "upload")
        self.assertEqual(st1["logo"]["by"], "seth")
        self.assertEqual(st1["favicon"]["source"], "default")
        a = self.audits[-1]
        self.assertEqual((a["action"], a["by"], a["previous"]), ("set-logo", "seth", v0))
        self.assertNotIn("data", json.dumps(a))               # no file contents in the audit record
        self.b.apply_change("reset-logo", "seth", "1.2.3.4", reset=("logo",))
        self.assertEqual(self.live(), v0)                     # same sources -> same version
        self.assertEqual([h["action"] for h in self.b.history(10)][:2], ["reset-logo", "set-logo"])

    def test_audit_failure_changes_nothing(self):
        self.b.ensure_current()
        v0 = self.live()
        self.fail_audit = True
        logo, _ = BA.check_logo("png", png(300, 100, (0, 200, 0, 255)))
        with self.assertRaises(BrandError):
            self.b.apply_change("set-logo", "seth", None, logo=logo)
        self.assertEqual(self.live(), v0)

    def test_upload_survives_restart_and_generator_update(self):
        self.b.ensure_current()
        logo, _ = BA.check_logo("png", png(300, 100, (0, 0, 200, 255)))
        self.b.apply_change("set-logo", "seth", None, logo=logo)
        v1 = self.live()
        self.b.ensure_current()                               # restart: nothing changes
        self.assertEqual(self.live(), v1)
        BA.BUILD_REV, old = "test-next", BA.BUILD_REV          # upgrade with a new generator
        try:
            st = self.b.ensure_current()
            self.assertEqual(st["logo"]["source"], "upload")  # upload kept
            self.assertNotEqual(self.live(), v1)
            src = self.b.read_src(os.path.realpath(os.path.join(self.b.DATA, "current")), "logo")
            self.assertEqual(src["data"], logo["data"])
        finally:
            BA.BUILD_REV = old

    def test_new_repo_default_followed_only_when_default(self):
        self.b.ensure_current()
        v0 = self.live()
        open(os.path.join(self.defaults, "favicon.png"), "wb").write(png(256, 256, (0, 120, 0, 255)))
        self.b.ensure_current()
        self.assertNotEqual(self.live(), v0)                  # default favicon followed
        fav, _ = BA.check_favicon("png", png(256, 256, (9, 9, 9, 255)))
        self.b.apply_change("set-favicon", "z", None, fav=fav)
        v2 = self.live()
        open(os.path.join(self.defaults, "favicon.png"), "wb").write(png(256, 256, (0, 0, 120, 255)))
        self.b.ensure_current()
        self.assertEqual(self.live(), v2)                     # uploaded favicon is not overridden

    def test_prune(self):
        self.b.ensure_current()
        for i in range(9):
            logo, _ = BA.check_logo("png", png(300, 100, (i * 20, 0, 0, 255)))
            self.b.apply_change("set-logo", "seth", None, logo=logo)
        gens = [g for g in os.listdir(os.path.join(self.b.DATA, "gens")) if not g.startswith(".")]
        self.assertLessEqual(len(gens), self.b.KEEP_GENS)
        self.assertIn(self.live(), gens)

    def test_client_logo_comparison(self):
        st = self.b.ensure_current()
        self.assertEqual(self.b.comparison(st, None)[0], "none")
        os.makedirs(os.environ["DOWNLOADS_DIR"])
        fav = Image.open(os.path.join(self.b.DATA, "current", "icon-512.png"))
        m = {"version": "1.0.0", "client_logo": {"fingerprint": BA.fingerprint(fav), "png_base64": "AAAA"}}
        json.dump(m, open(os.path.join(os.environ["DOWNLOADS_DIR"], "manifest.json"), "w"))
        self.assertEqual(self.b.comparison(st, self.b.client_logo())[0], "same")
        m["client_logo"]["fingerprint"] = "%016x" % (int(st["favicon_fingerprint"], 16) ^ 0xFFFFFFFF)
        json.dump(m, open(os.path.join(os.environ["DOWNLOADS_DIR"], "manifest.json"), "w"))
        self.assertEqual(self.b.comparison(st, self.b.client_logo())[0], "differs")


class ReleaseRecord(unittest.TestCase):
    """portal/scripts/stage-release.py records the client logo; panda-brand compares it."""

    def test_stage_release_records_client_logo(self):
        import subprocess
        repo = os.path.abspath(os.path.join(HERE, "..", ".."))
        logo = os.path.join(repo, "client", "branding", "logo.png")
        if not os.path.exists(os.path.join(repo, "portal", "scripts", "stage-release.py")):
            self.skipTest("repo root not mounted")
        d = tempfile.mkdtemp()
        try:
            art = os.path.join(d, "art")
            os.makedirs(art)
            for n in ("PandaRemoteSupport.exe", "PandaRemoteSupport-9.9.9-windows-x64.exe"):
                open(os.path.join(art, n), "w").write("x")
            r = subprocess.run([sys.executable, os.path.join(repo, "portal", "scripts", "stage-release.py"),
                                art, "9.9.9", os.path.join(d, "out")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            m = json.load(open(os.path.join(d, "out", "releases", "9.9.9", "current", "manifest.json")))
            cl = m["client_logo"]
            self.assertEqual(cl["fingerprint"], BA.fingerprint(Image.open(logo).convert("RGBA")))
            self.assertTrue(cl["png_base64"])
            self.assertEqual(len(cl["source_sha256"]), 64)
            self.assertEqual([f["name"] for f in m["files"]], ["PandaRemoteSupport.exe"])   # no extra files
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main(verbosity=1)
