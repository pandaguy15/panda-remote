#!/usr/bin/env python3
"""panda-brand: the download portal's logo and favicon, changeable at runtime.

    python3 brand.py serve                        admin page (behind Caddy at /_admin/brand/)
    python3 brand.py set-logo    --by NAME < FILE  (what panda-admin.sh branding ... runs)
    python3 brand.py set-favicon --by NAME < FILE
    python3 brand.py reset [--logo|--favicon] --by NAME
    python3 brand.py show | history

Storage, DATA_DIR (= server/data/branding: outside git, in the daily backup):
  gens/<version>/           one complete generated set: logo, favicons + .ico, apple-touch,
                            192/512 manifest icons, site.webmanifest, og-image.png, sources
  current -> gens/<version> the live set. Caddy serves it at /brand/ and stamps <version>
                            into the portal HTML (?v=...) so every change shows at once.
  history.jsonl             who / when / what for every change (never file contents)
Defaults: DEFAULTS_DIR (= portal/assets in git). "Reset" follows whatever is there.

Every change is written to the hash-chained audit log (panda-audit /internal/event)
BEFORE it goes live; if the audit log cannot be written, nothing changes.
"""
import argparse
import datetime as dt
import fcntl
import html
import ipaddress
import json
import logging
import os
import secrets
import shutil
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import brand_assets as BA
from brand_assets import BrandError

DATA = os.environ.get("DATA_DIR", "/data")
DEFAULTS = os.environ.get("DEFAULTS_DIR", "/defaults")
DOWNLOADS = os.environ.get("DOWNLOADS_DIR", "/portal-downloads")
API_DB = os.environ.get("RUSTDESK_API_DB", "/api-data/rustdeskapi.db")
AUDIT_URL = os.environ.get("AUDIT_URL", "http://audit:8080")
# rustdesk-api itself, only for its captcha (read-only GETs; sign-in still goes through panda-audit)
API_URL = os.environ.get("RUSTDESK_API_URL", "http://api:21114")
GROUPS = {g.strip() for g in os.environ.get("BRAND_GROUPS", "technicians").split(",") if g.strip()}
MAX_BYTES = int(os.environ.get("BRAND_MAX_BYTES", str(2 * 1024 * 1024)))
TRUST_PROXY = ipaddress.ip_network(os.environ.get("TRUST_PROXY", "172.31.250.0/24"))
LISTEN = os.environ.get("LISTEN", "0.0.0.0:8080")
PREFIX = "/_admin/brand"
KEEP_GENS = 5
SESSION_IDLE, SESSION_MAX = 1800, 8 * 3600
STAGE_TTL = 3600
KINDS = ("logo", "favicon")

log = logging.getLogger("panda-brand")
_tlock = threading.Lock()


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def p(*parts):
    return os.path.join(DATA, *parts)


# =========================================================================== storage
class Lock:
    """Cross-process lock (web service + CLI run in different processes)."""

    def __enter__(self):
        os.makedirs(DATA, exist_ok=True)
        self.f = open(p(".lock"), "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        _tlock.acquire()
        return self

    def __exit__(self, *a):
        _tlock.release()
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def read_src(d, kind):
    for t in ("svg", "png"):
        f = os.path.join(d, f"src-{kind}.{t}")
        if os.path.exists(f):
            with open(f, "rb") as fh:
                return {"type": t, "data": fh.read()}
    return None


def default_src(kind):
    """The repo default (portal/assets): logo.svg|logo.png, favicon.svg|favicon.png|favicon.ico."""
    for ext in ("svg", "png", "ico"):
        f = os.path.join(DEFAULTS, f"{kind}.{ext}")
        if os.path.exists(f):
            with open(f, "rb") as fh:
                data = fh.read()
            src, _w = (BA.check_logo if kind == "logo" else BA.check_favicon)(BA.sniff(data), data)
            return src
    raise BrandError(f"no default {kind} in {DEFAULTS}")


def current_dir():
    c = p("current")
    return os.path.realpath(c) if os.path.isdir(c) else None


def load_state():
    d = current_dir()
    if not d:
        return None
    try:
        with open(os.path.join(d, "state.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_json(path, obj):
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=2)
    os.replace(tmp, path)


def make_gen(logo, fav, meta):
    """Build (or reuse) gens/<version>; returns (version, dir, build info)."""
    version = BA.version_of(logo, fav)
    gdir = p("gens", version)
    if not os.path.isdir(gdir):
        tmp = p("gens", f".{version}.{os.getpid()}.tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        info = BA.build_set(tmp, logo, fav, version)
        write_json(os.path.join(tmp, "build.json"), info)
        os.replace(tmp, gdir)
    with open(os.path.join(gdir, "build.json")) as f:
        info = json.load(f)
    state = {"version": version, "build_rev": BA.BUILD_REV, "updated_at": now(), **info, **meta}
    write_json(os.path.join(gdir, "state.json"), state)
    return version, gdir, state


def switch(version):
    link = p(f".current.{os.getpid()}")
    if os.path.lexists(link):
        os.unlink(link)
    os.symlink(os.path.join("gens", version), link)
    os.replace(link, p("current"))


def prune_gens():
    cur = os.path.basename(current_dir() or "")
    gens = [g for g in os.listdir(p("gens")) if not g.startswith(".") and g != cur]
    gens.sort(key=lambda g: os.path.getmtime(p("gens", g)), reverse=True)
    for g in gens[KEEP_GENS - 1:]:
        shutil.rmtree(p("gens", g), ignore_errors=True)
    for g in os.listdir(p("gens")):
        if g.startswith(".") and time.time() - os.path.getmtime(p("gens", g)) > 3600:
            shutil.rmtree(p("gens", g), ignore_errors=True)


def history_add(rec):
    with open(p("history.jsonl"), "a") as f:
        f.write(json.dumps(rec) + "\n")


def history(n=20):
    try:
        with open(p("history.jsonl")) as f:
            lines = f.readlines()[-n:]
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def audit(rec):
    """Write to the hash-chained audit log; raises BrandError if that is not possible."""
    body = json.dumps({"kind": "branding", **rec}).encode()
    req = urllib.request.Request(AUDIT_URL + "/internal/event", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            if r.status != 200:
                raise BrandError(f"audit log refused the record ({r.status}); nothing was changed")
    except urllib.error.HTTPError as e:
        raise BrandError(f"audit log refused the record ({e.code}); nothing was changed")
    except (urllib.error.URLError, OSError) as e:
        raise BrandError(f"audit log unavailable ({e}); nothing was changed")


def describe(src):
    w, h = src.get("width"), src.get("height")
    if w is None:
        try:
            if src["type"] == "svg":
                _svg, w, h, _r = BA.sanitize_svg(src["data"])
                w, h = round(w), round(h)
            else:
                w, h = BA.Image.open(BA.io.BytesIO(src["data"])).size
        except Exception:
            w = h = None
    return {"type": src["type"], "sha256": BA.sha256(src["data"]), "bytes": len(src["data"]), "width": w, "height": h}


def apply_change(action, by, ip=None, logo=None, fav=None, reset=()):
    """Publish a new set. logo/fav = new normalized source or None (keep current);
    reset = kinds going back to the repo default. Returns the new state."""
    with Lock():
        cur = current_dir()
        old = load_state() or {}
        srcs, origin = {}, {}
        for kind, new in (("logo", logo), ("favicon", fav)):
            if kind in reset:
                srcs[kind], origin[kind] = default_src(kind), "default"
            elif new is not None:
                srcs[kind], origin[kind] = new, "upload"
            else:
                srcs[kind] = (read_src(cur, kind) if cur else None) or default_src(kind)
                origin[kind] = (old.get(kind) or {}).get("source", "default")
        meta = {k: {**describe(srcs[k]), "source": origin[k],
                    "by": by if (k in reset or (k == "logo" and logo) or (k == "favicon" and fav)) else (old.get(k) or {}).get("by"),
                    "at": now() if (k in reset or (k == "logo" and logo) or (k == "favicon" and fav)) else (old.get(k) or {}).get("at")}
                for k in KINDS}
        version, _gdir, state = make_gen(srcs["logo"], srcs["favicon"], meta)
        rec = {"action": action, "by": by, "ip": ip, "version": version, "previous": old.get("version"),
               "logo": {k: meta["logo"][k] for k in ("type", "sha256", "width", "height", "source")},
               "favicon": {k: meta["favicon"][k] for k in ("type", "sha256", "width", "height", "source")}}
        audit(rec)                                  # fail closed: no audit record, no change
        switch(version)
        history_add({"at": now(), **rec})
        prune_gens()
        log.info("branding %s by %s -> %s", action, by, version)
        return state


def ensure_current():
    """At start: make sure a live set exists, and rebuild it when the generator changed
    or a kind that follows the repo default has a new default. No content change by a
    person -> history only (the audit log records changes people make)."""
    os.makedirs(p("gens"), exist_ok=True)
    with Lock():
        cur, st = current_dir(), load_state()
        srcs, meta, why = {}, {}, None
        for kind in KINDS:
            have = read_src(cur, kind) if cur else None
            info = (st or {}).get(kind) or {}
            if have is None or info.get("source", "default") == "default":
                d = default_src(kind)
                if have is None or have["data"] != d["data"]:
                    why = why or ("initial defaults" if not cur else f"repo default {kind} changed")
                have = d
                info = {**info, "source": "default"}
            srcs[kind] = have
            meta[kind] = {**describe(have), "source": info.get("source", "default"),
                          "by": info.get("by"), "at": info.get("at")}
        if cur and st and st.get("build_rev") == BA.BUILD_REV and not why:
            return st
        why = why or "generator updated"
        version, _g, state = make_gen(srcs["logo"], srcs["favicon"], meta)
        switch(version)
        history_add({"at": now(), "action": "rebuild", "by": "system", "reason": why, "version": version})
        prune_gens()
        log.info("branding set rebuilt (%s) -> %s", why, version)
        return state


# =========================================================================== client logo
def client_logo():
    """What the published client build contains (portal-bundle writes it into manifest.json)."""
    try:
        with open(os.path.join(DOWNLOADS, "manifest.json")) as f:
            m = json.load(f)
    except (OSError, ValueError):
        return None
    cl = m.get("client_logo") or {}
    png = cl.get("png_base64", "")
    return {"version": m.get("version"), "published": m.get("published"),
            "fingerprint": cl.get("fingerprint"), "sha256": cl.get("source_sha256"),
            "data_url": ("data:image/png;base64," + png) if png and len(png) < 200000 and png.isascii() else None}


def comparison(state, cl):
    if not cl:
        return "none", "No client release has been published to the portal yet."
    if not cl.get("fingerprint"):
        return "unknown", f"Client {cl.get('version')} was published before logo tracking; its logo is not recorded."
    if BA.same_picture(cl["fingerprint"], (state or {}).get("favicon_fingerprint")) or \
            BA.same_picture(cl["fingerprint"], (state or {}).get("fingerprint")):
        return "same", f"Client {cl['version']} uses the same picture as the portal."
    return "differs", (f"Client {cl['version']} has a different logo from the portal. To change the program's logo, "
                       "see 'Client program logo' in docs/branding.md (needs a new client release).")


# =========================================================================== web
SESSIONS = {}      # token -> {user, ip, csrf, created, seen}
STAGES = {}        # (token, kind) -> {"src", "warnings", "dir", "version", "at", "name"}


def in_trust(ip):
    try:
        return ipaddress.ip_address(ip) in TRUST_PROXY
    except ValueError:
        return False


def api_user(username):
    try:
        con = sqlite3.connect(f"file:{API_DB}?mode=ro", uri=True, timeout=10)
        r = con.execute("SELECT u.username, u.is_admin, u.status, COALESCE(g.name,'') FROM users u "
                        "LEFT JOIN groups g ON g.id=u.group_id WHERE u.username=?", (username,)).fetchone()
    except sqlite3.Error:
        return None
    if not r or r[2] != 1:
        return None
    if not (r[1] or r[3] in GROUPS):
        return None
    return {"username": r[0], "admin": bool(r[1]), "group": r[3]}


def api_get(path, ip):
    req = urllib.request.Request(API_URL + path, headers={"X-Forwarded-For": ip, "User-Agent": "panda-brand"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return (json.loads(r.read() or b"{}") or {}).get("data") or {}
    except (urllib.error.URLError, OSError, ValueError):
        return {}


def captcha_for(ip):
    """rustdesk-api asks for a captcha from an address after repeated failed admin sign-ins.
    Returns {"id", "b64"} when it does, else None."""
    if not api_get("/api/admin/login-options", ip).get("need_captcha"):
        return None
    c = api_get("/api/admin/captcha", ip).get("captcha") or {}
    if not (isinstance(c.get("id"), str) and str(c.get("b64", "")).startswith("data:image/png;base64,")):
        return None
    return {"id": c["id"][:64], "b64": c["b64"]}


def verify_login(username, password, ip, captcha="", captcha_id=""):
    """Through panda-audit's guarded sign-in (lockout + rate limit + audit), then role check."""
    body = json.dumps({"username": username, "password": password, "platform": "web",
                       "captcha": captcha, "captcha_id": captcha_id}).encode()
    req = urllib.request.Request(AUDIT_URL + "/api/admin/login", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "X-Forwarded-For": ip,
                                          "User-Agent": "panda-brand"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            res = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("message")
        except ValueError:
            msg = None
        return None, msg or ("Too many attempts; try again later." if e.code == 429 else "Sign-in failed.")
    except (urllib.error.URLError, OSError, ValueError):
        return None, "The sign-in service is unavailable."
    if res.get("code") != 0:
        if "aptcha" in str(res.get("message", "")):
            return None, ("Type the characters shown in the picture." if not captcha
                          else "The characters did not match the picture; try the new one.")
        return None, "Wrong username or password."
    u = api_user(username)
    if not u:
        return None, "This account may not change branding (admins and the technicians group only)."
    return u, None


def stage_cleanup():
    t = time.time()
    for k, v in list(STAGES.items()):
        if t - v["at"] > STAGE_TTL or k[0] not in SESSIONS:
            shutil.rmtree(v["dir"], ignore_errors=True)
            STAGES.pop(k, None)
    sdir = p("staging")
    if os.path.isdir(sdir):
        live = {v["dir"] for v in STAGES.values()}
        for n in os.listdir(sdir):
            d = os.path.join(sdir, n)
            if d not in live and t - os.path.getmtime(d) > 300:
                shutil.rmtree(d, ignore_errors=True)


def stage(token, kind, data, name):
    fmt = BA.sniff(data)
    src, warnings = (BA.check_logo if kind == "logo" else BA.check_favicon)(fmt, data)
    cur = current_dir()
    other = "favicon" if kind == "logo" else "logo"
    osrc = (read_src(cur, other) if cur else None) or default_src(other)
    logo, fav = (src, osrc) if kind == "logo" else (osrc, src)
    version = BA.version_of(logo, fav)
    d = p("staging", secrets.token_hex(8))
    info = BA.build_set(d, logo, fav, version)
    old = STAGES.pop((token, kind), None)
    if old:
        shutil.rmtree(old["dir"], ignore_errors=True)
    STAGES[(token, kind)] = {"src": src, "warnings": warnings, "dir": d, "version": version,
                             "at": time.time(), "name": name, "info": info}
    if info["on_dark"] and kind == "logo":
        warnings.append("The logo is mostly white/very light on a transparent background, so the portal shows it on a red badge to keep it visible.")
    return STAGES[(token, kind)]


PAGE_CSS = """
:root{--red:#DD3333;--ink:#1d1d1f;--muted:#6b6b70;--line:#e6e6e9}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--ink);background:#fff}
header{border-top:4px solid var(--red);border-bottom:1px solid var(--line);padding:14px 24px;display:flex;align-items:center;gap:12px}
header strong{font-size:18px}header .sp{flex:1}main{max-width:980px;margin:0 auto;padding:24px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:0 0 12px}.muted{color:var(--muted)}
section{border:1px solid var(--line);border-radius:12px;padding:20px;margin:18px 0}
.mock{border:1px solid var(--line);border-top:4px solid var(--red);border-radius:8px;height:64px;display:flex;align-items:center;gap:12px;padding:0 16px;background:#fff}
.mock img{height:40px;width:auto;max-width:240px}.mock img.on-dark{background:var(--red);padding:4px 8px;border-radius:8px;box-sizing:content-box;height:32px}
.row{display:flex;gap:18px;flex-wrap:wrap;align-items:flex-end}.fav figure{margin:0;text-align:center;font-size:12px;color:var(--muted)}
.fav img{display:block;margin:0 auto 4px;image-rendering:auto;border:1px dashed var(--line)}
.og{max-width:360px;border:1px solid var(--line);border-radius:8px}
button,.btn{font:inherit;border-radius:8px;border:1px solid var(--line);background:#fff;padding:8px 14px;cursor:pointer}
button.primary{background:var(--red);border-color:var(--red);color:#fff;font-weight:600}button.danger{color:var(--red);border-color:var(--red)}
.stage{margin-top:14px;padding:14px;border-radius:10px;background:#fff7f7;border:1px solid #f3c9c9}
.err{color:#a40000;background:#fff0f0;border:1px solid #f3c9c9;border-radius:8px;padding:10px;margin-top:10px}
.warn{color:#7a4b00}.ok{color:#1d7a35}table{border-collapse:collapse;width:100%;font-size:13px}td,th{text-align:left;padding:6px;border-bottom:1px solid var(--line)}
code{font-size:12px}.cmp{display:flex;gap:24px;align-items:center}.cmp figure{margin:0;text-align:center}.cmp img{max-height:96px;max-width:240px}
label.file{display:inline-block}input[type=file]{font:inherit}
form.login{max-width:360px}form.login img.captcha{display:block;margin:6px 0;border:1px solid var(--line);border-radius:6px;background:#fff}form.login input{display:block;width:100%;padding:8px;margin:4px 0 12px;font:inherit;border:1px solid var(--line);border-radius:8px}
"""

PAGE_JS = r"""
const csrf = document.body.dataset.csrf;
const base = document.body.dataset.base;
async function post(path, body, extra) {
  const r = await fetch(base + path, {method: 'POST', body: body || '', credentials: 'same-origin',
    headers: Object.assign({'X-CSRF': csrf}, extra || {})});
  let j = {}; try { j = await r.json(); } catch (e) {}
  if (!r.ok || j.error) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}
function esc(s) { const d = document.createElement('div'); d.textContent = s; return d.innerHTML; }
function showStage(kind, j) {
  const box = document.getElementById('stage-' + kind);
  const u = (f) => base + '/preview/' + kind + '/' + f + '?t=' + j.version;
  let h = '<h3>Preview (not live yet)</h3>';
  if (kind === 'logo') {
    h += '<div class="mock"><img class="' + (j.on_dark ? 'on-dark' : '') + '" src="' + u(j.logo_file) + '" alt="">' +
         '<span><strong>Panda Remote</strong> Support</span></div>';
  } else {
    h += '<div class="row fav">' + [16, 32, 48].map(s => '<figure><img width="' + s + '" height="' + s + '" src="' + u('favicon-' + s + '.png') + '">' + s + 'px</figure>').join('') +
         '<figure><img width="90" height="90" src="' + u('apple-touch-icon.png') + '">Apple 180</figure>' +
         '<figure><img width="96" height="96" src="' + u('icon-192.png') + '">192</figure>' +
         '<figure><img width="128" height="128" src="' + u('icon-512.png') + '">512</figure></div>';
  }
  h += '<p><img class="og" src="' + u('og-image.png') + '" alt="social preview"></p>';
  if (j.warnings && j.warnings.length) h += '<ul class="warn">' + j.warnings.map(w => '<li>' + esc(w) + '</li>').join('') + '</ul>';
  h += '<p><button class="primary" data-save="' + kind + '">Save — make it live</button> <button data-discard="' + kind + '">Discard</button></p>';
  box.innerHTML = h; box.hidden = false;
}
function showErr(kind, msg) {
  const box = document.getElementById('stage-' + kind);
  box.innerHTML = '<div class="err">' + esc(msg) + '</div>'; box.hidden = false;
}
document.querySelectorAll('input[type=file][data-kind]').forEach(inp => {
  inp.addEventListener('change', async () => {
    const f = inp.files[0]; if (!f) return;
    const kind = inp.dataset.kind;
    try {
      const j = await post('/api/stage?kind=' + kind, await f.arrayBuffer(),
        {'Content-Type': 'application/octet-stream', 'X-Filename': encodeURIComponent(f.name)});
      showStage(kind, j);
    } catch (e) { showErr(kind, e.message); }
    inp.value = '';
  });
});
document.addEventListener('click', async (ev) => {
  const t = ev.target;
  try {
    if (t.dataset.save) { t.disabled = true; await post('/api/save?kind=' + t.dataset.save); location.reload(); }
    else if (t.dataset.discard) { await post('/api/discard?kind=' + t.dataset.discard); document.getElementById('stage-' + t.dataset.discard).hidden = true; }
    else if (t.dataset.reset) {
      if (!confirm('Put the ' + t.dataset.label + ' back to the Panda default? Visitors see it immediately.')) return;
      await post('/api/reset?kind=' + t.dataset.reset); location.reload();
    }
  } catch (e) { alert(e.message); t.disabled = false; }
});
"""


def esc(v):
    return html.escape(str(v if v is not None else ""), quote=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "panda-brand"
    sys_version = ""

    def log_message(self, fmt, *args):
        log.info("%s %s", self.client_ip(), fmt % args)

    # ------------------------------------------------------------------ plumbing
    def client_ip(self):
        peer = self.client_address[0]
        if in_trust(peer):
            xff = self.headers.get("X-Forwarded-For", "")
            if xff:
                return xff.split(",")[-1].strip()
        return peer

    def send(self, code, body, ctype="text/html; charset=utf-8", headers=()):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                         "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def json(self, code, obj):
        self.send(code, json.dumps(obj), "application/json")

    def session(self):
        raw = self.headers.get("Cookie", "")
        tok = None
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "panda_brand":
                tok = v
        s = SESSIONS.get(tok or "")
        t = time.time()
        if not s or t - s["seen"] > SESSION_IDLE or t - s["created"] > SESSION_MAX:
            SESSIONS.pop(tok or "", None)
            return None, None
        if not api_user(s["user"]):         # revoked / disabled / removed from the group
            SESSIONS.pop(tok, None)
            return None, None
        s["seen"] = t
        return tok, s

    def same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host", "")
        return urllib.parse.urlsplit(origin).netloc == host

    def body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return b""
        if n > limit:
            # read and drop it (Caddy caps requests at 8 MB) so the client gets the message,
            # not a connection reset
            left = n
            while left > 0:
                chunk = self.rfile.read(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
            raise BrandError(f"The file is {n / 1048576:.1f} MB; the maximum is {limit / 1048576:.0f} MB.")
        return self.rfile.read(n)

    # ------------------------------------------------------------------ routes
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/healthz":
            return self.send(200, "ok", "text/plain")
        if path == PREFIX + "/app.css":
            return self.send(200, PAGE_CSS, "text/css")
        if path == PREFIX + "/app.js":
            return self.send(200, PAGE_JS, "text/javascript")
        if path in (PREFIX, PREFIX + "/"):
            tok, s = self.session()
            return self.send(200, self.page(tok, s) if s else self.login_page(None, self.client_ip()))
        if path.startswith(PREFIX + "/preview/"):
            tok, s = self.session()
            if not s:
                return self.send(403, "sign in first", "text/plain")
            parts = path[len(PREFIX + "/preview/"):].split("/")
            if len(parts) != 2 or parts[0] not in KINDS or "/" in parts[1] or parts[1].startswith("."):
                return self.send(404, "not found", "text/plain")
            st = STAGES.get((tok, parts[0]))
            f = os.path.join(st["dir"], parts[1]) if st else None
            if not f or not os.path.isfile(f) or parts[1].startswith("src-"):
                return self.send(404, "not found", "text/plain")
            ctype = {"png": "image/png", "svg": "image/svg+xml", "ico": "image/x-icon"}.get(f.rsplit(".", 1)[-1])
            if not ctype:
                return self.send(404, "not found", "text/plain")
            with open(f, "rb") as fh:
                return self.send(200, fh.read(), ctype)
        if path == PREFIX + "/api/state":
            tok, s = self.session()
            if not s:
                return self.json(403, {"error": "sign in first"})
            st = load_state()
            cl = client_logo()
            return self.json(200, {"state": st, "client": {k: v for k, v in (cl or {}).items() if k != "data_url"},
                                   "comparison": comparison(st, cl)[0], "history": history(10)})
        self.send(404, "not found", "text/plain")

    def do_POST(self):
        u = urllib.parse.urlsplit(self.path)
        path, q = u.path, urllib.parse.parse_qs(u.query)
        ip = self.client_ip()
        if not self.same_origin():
            return self.json(403, {"error": "cross-site request refused"})
        if path == PREFIX + "/login":
            try:
                form = urllib.parse.parse_qs(self.body(8192).decode("utf-8", "replace"))
            except BrandError:
                return self.send(413, "too large", "text/plain")
            user = (form.get("username") or [""])[0].strip()[:128]
            pw = (form.get("password") or [""])[0][:256]
            cap = (form.get("captcha") or [""])[0].strip()[:16]
            cap_id = (form.get("captcha_id") or [""])[0][:64]
            u_, err = (verify_login(user, pw, ip, cap, cap_id) if user and pw
                       else (None, "Enter your username and password."))
            if not u_:
                return self.send(200, self.login_page(err, ip))
            tok = secrets.token_urlsafe(32)
            SESSIONS[tok] = {"user": u_["username"], "ip": ip, "csrf": secrets.token_urlsafe(24),
                             "created": time.time(), "seen": time.time()}
            cookie = f"panda_brand={tok}; Path={PREFIX}; HttpOnly; Secure; SameSite=Strict; Max-Age={SESSION_MAX}"
            return self.send(303, "", headers=(("Location", PREFIX + "/"), ("Set-Cookie", cookie)))
        tok, s = self.session()
        if path == PREFIX + "/logout":
            SESSIONS.pop(tok or "", None)
            return self.send(303, "", headers=(("Location", PREFIX + "/"),
                                               ("Set-Cookie", f"panda_brand=; Path={PREFIX}; Max-Age=0; HttpOnly; Secure; SameSite=Strict")))
        if not s:
            return self.json(403, {"error": "Your sign-in has expired; reload the page and sign in again."})
        if self.headers.get("X-CSRF") != s["csrf"]:
            return self.json(403, {"error": "missing or wrong CSRF token; reload the page"})
        kind = (q.get("kind") or [""])[0]
        try:
            if path == PREFIX + "/api/stage":
                if kind not in KINDS:
                    return self.json(400, {"error": "kind must be logo or favicon"})
                data = self.body(MAX_BYTES)
                if not data:
                    return self.json(400, {"error": "empty upload"})
                name = urllib.parse.unquote(self.headers.get("X-Filename", ""))[:120]
                with _tlock:
                    stage_cleanup()
                    st = stage(tok, kind, data, name)
                return self.json(200, {"ok": True, "version": st["version"], "warnings": st["warnings"],
                                       "logo_file": st["info"]["logo_file"], "on_dark": st["info"]["on_dark"]})
            if path == PREFIX + "/api/save":
                st = STAGES.get((tok, kind))
                if not st:
                    return self.json(400, {"error": "nothing to save: upload a file first"})
                state = apply_change(f"set-{kind}", s["user"], ip, **{"logo" if kind == "logo" else "fav": st["src"]})
                shutil.rmtree(st["dir"], ignore_errors=True)
                STAGES.pop((tok, kind), None)
                return self.json(200, {"ok": True, "version": state["version"]})
            if path == PREFIX + "/api/discard":
                st = STAGES.pop((tok, kind), None)
                if st:
                    shutil.rmtree(st["dir"], ignore_errors=True)
                return self.json(200, {"ok": True})
            if path == PREFIX + "/api/reset":
                kinds = KINDS if kind == "all" else (kind,)
                if not set(kinds) <= set(KINDS):
                    return self.json(400, {"error": "kind must be logo, favicon or all"})
                state = apply_change("reset-" + kind, s["user"], ip, reset=kinds)
                return self.json(200, {"ok": True, "version": state["version"]})
        except BrandError as e:
            return self.json(400 if "audit" not in str(e) else 503, {"error": str(e)})
        except Exception:
            log.exception("branding request failed")
            return self.json(500, {"error": "internal error; nothing was changed"})
        self.json(404, {"error": "not found"})

    # ------------------------------------------------------------------ pages
    def frame(self, body, csrf="", who=""):
        out = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
               f'<title>Portal branding — Panda Remote</title><link rel="stylesheet" href="{PREFIX}/app.css"></head>'
               f'<body data-csrf="{esc(csrf)}" data-base="{PREFIX}"><header><strong>Panda Remote</strong> <span class="muted">Portal branding</span>'
               f'<span class="sp"></span>')
        if who:
            out += (f'<span class="muted">{esc(who)}</span> <form method="post" action="{PREFIX}/logout" style="margin:0">'
                    f'<button>Sign out</button></form>')
        return out + f'</header><main>{body}</main><script src="{PREFIX}/app.js"></script></body></html>'

    def login_page(self, err=None, ip=None):
        e = f'<div class="err">{esc(err)}</div>' if err else ""
        c = captcha_for(ip) if ip else None
        cap = (f'<input type="hidden" name="captcha_id" value="{esc(c["id"])}">'
               f'<label>Characters in the picture<img class="captcha" src="{esc(c["b64"])}" alt="captcha">'
               f'<input name="captcha" autocomplete="off" required></label>') if c else ""
        return self.frame(f"""<h1>Sign in</h1><p class="muted">Use your Panda Remote admin or technician account.</p>{e}
<form class="login" method="post" action="{PREFIX}/login"><label>Username<input name="username" autocomplete="username" required></label>
<label>Password<input name="password" type="password" autocomplete="current-password" required></label>{cap}<button class="primary">Sign in</button></form>""")

    def page(self, tok, s):
        st = load_state() or {}
        v = esc(st.get("version", ""))
        lf = esc(st.get("logo_file", "logo.png"))
        dark = " on-dark" if st.get("on_dark") else ""

        def origin(k):
            i = st.get(k) or {}
            if i.get("source") == "upload":
                return f'Uploaded by <strong>{esc(i.get("by"))}</strong> {esc(i.get("at"))} · {esc(i.get("type", "").upper())} {esc(i.get("width"))}×{esc(i.get("height"))}'
            return "Panda default (portal/assets in the repository)"
        cl = client_logo()
        cmp_state, cmp_text = comparison(st, cl)
        cl_img = f'<img src="{esc(cl["data_url"])}" alt="client logo">' if cl and cl.get("data_url") else '<span class="muted">—</span>'
        cls = {"same": "ok", "differs": "warn"}.get(cmp_state, "muted")
        hist = "".join(
            f"<tr><td>{esc(h.get('at'))}</td><td>{esc(h.get('by'))}</td><td>{esc(h.get('action'))}</td><td><code>{esc(h.get('version'))}</code></td></tr>"
            for h in history(10))
        favs = "".join(f'<figure><img width="{n}" height="{n}" src="/brand/favicon-{n}.png?v={v}" alt="">{n}px</figure>' for n in (16, 32, 48))
        body = f"""<h1>Portal branding</h1>
<p class="muted">The logo and favicon of the download page at <strong>/</strong>. Changes go live immediately for visitors; no restart or deploy.
PNG, SVG or ICO, up to {MAX_BYTES // 1048576} MB. Live version <code>{v}</code>.</p>
<section><h2>Logo</h2>
<div class="mock"><img class="{dark.strip()}" src="/brand/{lf}?v={v}" alt=""><span><strong>Panda Remote</strong> Support</span></div>
<p class="muted">{origin("logo")}</p>
<p><label class="file">Upload a new logo: <input type="file" data-kind="logo" accept=".png,.svg,.ico,image/png,image/svg+xml,image/x-icon"></label>
<button class="danger" data-reset="logo" data-label="logo">Reset logo to default</button></p>
<p class="muted">Best: a transparent PNG at least 160 px tall, or an SVG. Wide logos are fine (up to 8:1).</p>
<div class="stage" id="stage-logo" hidden></div></section>
<section><h2>Favicon (browser tab, bookmarks, phone home screen)</h2>
<div class="row fav">{favs}<figure><img width="90" height="90" src="/brand/apple-touch-icon.png?v={v}" alt="">Apple 180</figure>
<figure><img width="96" height="96" src="/brand/icon-192.png?v={v}" alt="">192</figure><figure><img width="128" height="128" src="/brand/icon-512.png?v={v}" alt="">512</figure></div>
<p class="muted">{origin("favicon")}</p>
<p><label class="file">Upload a new favicon: <input type="file" data-kind="favicon" accept=".png,.svg,.ico,image/png,image/svg+xml,image/x-icon"></label>
<button class="danger" data-reset="favicon" data-label="favicon">Reset favicon to default</button></p>
<p class="muted">One square image (512×512 PNG or an SVG is best); 16, 32, 48, 180, 192, 512 px and favicon.ico are made from it.</p>
<div class="stage" id="stage-favicon" hidden></div></section>
<section><h2>Social preview (Open Graph)</h2><img class="og" src="/brand/og-image.png?v={v}" alt="">
<p class="muted">Shown when the portal link is shared in chat, e-mail or social media. Made automatically from the logo.</p></section>
<section><h2>Client program logo</h2>
<div class="cmp"><figure>{cl_img}<figcaption class="muted">In the published client{(" " + esc(cl.get("version"))) if cl and cl.get("version") else ""}</figcaption></figure>
<figure><img src="/brand/icon-192.png?v={v}" alt="" width="96" height="96"><figcaption class="muted">Portal favicon</figcaption></figure></div>
<p class="{cls}">{esc(cmp_text)}</p>
<p class="muted">The program's logo is built into each client release (client/branding/logo.png) and cannot be changed from this page.</p></section>
<section><h2>Recent changes</h2><table><tr><th>When (UTC)</th><th>Who</th><th>What</th><th>Version</th></tr>{hist}</table>
<p class="muted">Every change is also in the tamper-evident audit log.</p>
<p><button class="danger" data-reset="all" data-label="logo and favicon">Reset both to default</button></p></section>"""
        return self.frame(body, s["csrf"], s["user"])


def serve():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    while True:
        try:
            ensure_current()
            break
        except Exception as e:                  # never leave the portal without a set
            log.error("cannot build the branding set yet: %s (retrying)", e)
            time.sleep(10)
    host, port = LISTEN.rsplit(":", 1)
    srv = ThreadingHTTPServer((host, int(port)), Handler)
    log.info("panda-brand listening on %s", LISTEN)
    srv.serve_forever()


# =========================================================================== CLI
def cli():
    ap = argparse.ArgumentParser(prog="panda-admin.sh branding", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    for c in ("set-logo", "set-favicon"):
        x = sub.add_parser(c, help="new image on stdin (PNG, SVG or ICO)")
        x.add_argument("--by", default=os.environ.get("PANDA_OPERATOR", "cli"))
        x.add_argument("--name", default="")
    x = sub.add_parser("reset")
    x.add_argument("--logo", action="store_true")
    x.add_argument("--favicon", action="store_true")
    x.add_argument("--by", default=os.environ.get("PANDA_OPERATOR", "cli"))
    sub.add_parser("show")
    sub.add_parser("history")
    a = ap.parse_args()
    if a.cmd == "serve":
        return serve()
    logging.basicConfig(level=logging.WARNING)
    try:
        if a.cmd in ("set-logo", "set-favicon"):
            data = sys.stdin.buffer.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise BrandError(f"The file is larger than the maximum of {MAX_BYTES // 1048576} MB.")
            if not data:
                raise BrandError("No file on stdin (panda-admin.sh branding set-logo FILE).")
            kind = a.cmd.split("-", 1)[1]
            src, warnings = (BA.check_logo if kind == "logo" else BA.check_favicon)(BA.sniff(data), data)
            for w in warnings:
                print("warning:", w)
            st = apply_change(a.cmd, a.by, "cli", **{"logo" if kind == "logo" else "fav": src})
            if kind == "logo" and st.get("on_dark"):
                print("note: the logo is very light on a transparent background; the portal shows it on a red badge")
            print(f"{kind} is live: version {st['version']} (visitors see it on their next page load)")
        elif a.cmd == "reset":
            kinds = tuple(k for k, on in (("logo", a.logo), ("favicon", a.favicon)) if on) or KINDS
            st = apply_change("reset-" + ("all" if len(kinds) == 2 else kinds[0]), a.by, "cli", reset=kinds)
            print(f"{' and '.join(kinds)} back to the default: version {st['version']}")
        elif a.cmd == "show":
            st = load_state() or {}
            cl = client_logo()
            out = {"version": st.get("version"), "logo": st.get("logo"), "favicon": st.get("favicon"),
                   "on_dark": st.get("on_dark"),
                   "client_release": (cl or {}).get("version"), "client_vs_portal": comparison(st, cl)[1]}
            print(json.dumps(out, indent=2))
        elif a.cmd == "history":
            for h in reversed(history(50)):
                print(f"{h.get('at')}  {h.get('by', ''):16} {h.get('action', ''):16} {h.get('version', '')}  {h.get('reason', '')}")
    except BrandError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(cli())
