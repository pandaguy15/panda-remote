#!/usr/bin/env python3
"""panda-audit — Panda Remote session audit receiver.

Sits in front of rustdesk-api for the client audit endpoints:

    Caddy  /api/audit/conn, /api/audit/file  ->  panda-audit:8080  ->  api:21114

For every event posted by a Panda Remote client (the machine being supported) it

  1. appends the raw event to a hash-chained JSONL log (data/audit/events-YYYY-MM.jsonl)
     — each line carries sha256(prev_chain + event), so edits/deletions are detectable
     (scripts/audit-verify.sh);
  2. maintains a `sessions` table (SQLite, data/audit/audit.db): start, end, duration,
     technician id/name/IP, device id/hostname/public IP, mode (attended/unattended),
     site/client tag, consent policy, connection type;
  3. forwards the original request to rustdesk-api (in the background) so its admin
     UI keeps working; answers the client with an EMPTY 200 (RustDesk 1.5.x treats
     anything else as a failure and retries) and drops retries by their nonce;
  4. optionally POSTs a JSON notification to NOTIFY_WEBHOOK_URL (or the site's own
     webhook) when an authorized session starts ("notify on connect"; Teams/Slack/n8n).

It also serves the Panda Remote Service (unattended) endpoints /api/panda/* — see
panda_unattended.py — and guards sign-in: Caddy sends /api/login (technicians) and
/api/admin/login (admin UI) here; panda_guard.py rate-limits them per address and locks
an account (or an address) after repeated failures before rustdesk-api ever sees the
password. Enrollment and the RMM hook get the same per-address lockout. Every refusal
and lockout is written to the audit chain.

Standard library only. Configuration via environment:
    LISTEN=0.0.0.0:8080  UPSTREAM=http://api:21114  DATA_DIR=/data
    NOTIFY_WEBHOOK_URL=  (empty = disabled)   TRUST_PROXY=172.31.250.0/24
"""
import datetime as dt
import hashlib
import ipaddress
import json
import logging
import os
import sqlite3
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import panda_guard
import panda_unattended

LISTEN = os.environ.get("LISTEN", "0.0.0.0:8080")
UPSTREAM = os.environ.get("UPSTREAM", "http://api:21114").rstrip("/")
DATA_DIR = os.environ.get("DATA_DIR", "/data")
NOTIFY_URL = os.environ.get("NOTIFY_WEBHOOK_URL", "").strip()
TRUST_PROXY = ipaddress.ip_network(os.environ.get("TRUST_PROXY", "172.31.250.0/24"))
MAX_BODY = 64 * 1024
CONN_TYPES = {0: "remote desktop", 1: "file transfer", 2: "port forward",
              3: "camera", 4: "terminal"}

log = logging.getLogger("panda-audit")
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id       TEXT NOT NULL,          -- customer/device RustDesk ID (session code)
  conn_id         INTEGER NOT NULL,
  device_uuid     TEXT,
  device_hostname TEXT,
  device_ip       TEXT,                   -- public IP the device posted from
  mode            TEXT,                   -- attended | unattended
  edition         TEXT,                   -- support | service
  site            TEXT,                   -- client/site tag (unattended)
  consent_policy  INTEGER,                -- 1 = Accept click required
  client_version  TEXT,
  opened_at       TEXT NOT NULL,          -- TCP connection opened (UTC ISO-8601)
  authorized_at   TEXT,                   -- login succeeded (NULL = never authorized)
  closed_at       TEXT,
  duration_s      INTEGER,                -- closed_at - authorized_at (or opened_at)
  technician_id   TEXT,
  technician_name TEXT,
  technician_ip   TEXT,
  conn_type       TEXT,
  primary_auth    INTEGER,                -- RustDesk ConnAuditPrimaryAuth code
  session_id      TEXT,
  technician_login TEXT                   -- rustdesk-api account (unattended: from server authorization)
);
CREATE INDEX IF NOT EXISTS idx_sessions_device ON sessions(device_id, conn_id);
CREATE INDEX IF NOT EXISTS idx_sessions_opened ON sessions(opened_at);
CREATE TABLE IF NOT EXISTS file_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, device_id TEXT,
  technician_id TEXT, technician_name TEXT, direction INTEGER, path TEXT,
  is_file INTEGER, info TEXT, mode TEXT, site TEXT
);
CREATE TABLE IF NOT EXISTS chain_state (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS seen_nonces (nonce TEXT PRIMARY KEY, at REAL NOT NULL);  -- client retry dedupe
"""


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def db():
    con = sqlite3.connect(os.path.join(DATA_DIR, "audit.db"), timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    return con


def init():
    os.makedirs(DATA_DIR, exist_ok=True)
    with db() as con:
        con.executescript(SCHEMA)
        cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
        if "technician_login" not in cols:  # databases created before Phase 7
            con.execute("ALTER TABLE sessions ADD COLUMN technician_login TEXT")


def append_chain(record):
    """Append one event to this month's JSONL file with a running hash chain."""
    with db() as con:
        # BEGIN IMMEDIATE: one writer across processes (server + panda-admin CLI) so two
        # appends can never fork the chain from the same head.
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT v FROM chain_state WHERE k='head'").fetchone()
        prev = row[0] if row else "0" * 64
        line = json.dumps(record, sort_keys=True, separators=(",", ":"))
        chain = hashlib.sha256((prev + line).encode()).hexdigest()
        path = os.path.join(DATA_DIR, f"events-{record['received_at'][:7]}.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"prev": prev, "chain": chain, "event": record},
                               sort_keys=True, separators=(",", ":")) + "\n")
        con.execute("INSERT OR REPLACE INTO chain_state(k, v) VALUES('head', ?)", (chain,))


def s(v, n=256):
    return None if v is None else str(v)[:n]


def record_conn(ev, device_ip):
    action = ev.get("action", "")
    dev = s(ev.get("id"), 64) or ""
    conn = int(ev.get("conn_id") or 0)
    site = s(ev.get("panda_site"), 64)
    if not site and UNATTENDED and ev.get("panda_mode") == "unattended":
        # Refused logins carry no site from the client; take it from enrollment so
        # denied attempts are attributed to the right client in reports.
        site = UNATTENDED.device_site(dev)
    with db() as con:
        cur = con.execute(
            "SELECT id, opened_at, authorized_at FROM sessions WHERE device_id=? AND conn_id=? "
            "AND closed_at IS NULL ORDER BY id DESC LIMIT 1", (dev, conn)).fetchone()
        if action == "new" or cur is None:
            con.execute(
                "INSERT INTO sessions(device_id, conn_id, device_uuid, device_hostname, device_ip, mode,"
                " edition, site, consent_policy, client_version, opened_at, technician_ip, session_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (dev, conn, s(ev.get("uuid")), s(ev.get("panda_hostname")), device_ip,
                 s(ev.get("panda_mode"), 16), s(ev.get("panda_edition"), 16), site,
                 1 if ev.get("panda_consent") else 0, s(ev.get("panda_version"), 32), now(),
                 s(ev.get("ip"), 64), s(ev.get("session_id"), 64)))
            cur = con.execute("SELECT id, opened_at, authorized_at FROM sessions WHERE rowid=last_insert_rowid()").fetchone()
            if action == "new":
                return None
        sid, opened, authorized = cur
        if action == "":
            peer = ev.get("peer") or []
            tech_id = s(peer[0], 64) if len(peer) > 0 else None
            tech_name = s(peer[1], 128) if len(peer) > 1 else None
            ctype = ev.get("type")
            login = None
            if tech_id:  # unattended: the server authorization names the technician's account
                try:
                    r = con.execute("SELECT tech_user FROM intents WHERE device_id=? AND tech_rd_id=? AND "
                                    "used_at >= ? ORDER BY used_at DESC LIMIT 1",
                                    (dev, tech_id, dt.datetime.now().timestamp() - 600)).fetchone()
                    login = r[0] if r else None
                except sqlite3.OperationalError:
                    pass
            con.execute(
                "UPDATE sessions SET authorized_at=COALESCE(authorized_at, ?), technician_id=?, technician_name=?,"
                " conn_type=?, primary_auth=?, session_id=COALESCE(?, session_id),"
                " technician_login=COALESCE(?, technician_login) WHERE id=?",
                (now(), tech_id, tech_name, CONN_TYPES.get(ctype, s(ctype)), ev.get("primary_auth"),
                 s(ev.get("session_id"), 64), login, sid))
            return sid
        if action == "close":
            start = dt.datetime.fromisoformat(authorized or opened)
            end = dt.datetime.now(dt.timezone.utc)
            con.execute("UPDATE sessions SET closed_at=?, duration_s=? WHERE id=?",
                        (end.isoformat(timespec="seconds"), int((end - start).total_seconds()), sid))
    return None


def record_file(ev):
    peer = ev.get("peer") or []
    with db() as con:
        con.execute(
            "INSERT INTO file_events(at, device_id, technician_id, technician_name, direction, path, is_file, info, mode, site)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (now(), s(ev.get("id"), 64), s(peer[0], 64) if peer else None,
             s(peer[1], 128) if len(peer) > 1 else None, ev.get("type"), s(ev.get("path"), 1024),
             1 if ev.get("is_file") else 0, s(ev.get("info"), 4096), s(ev.get("panda_mode"), 16),
             s(ev.get("panda_site"), 64)))


def notify(session_id):
    with db() as con:
        con.row_factory = sqlite3.Row
        row = con.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    if row is None:
        return
    enabled, site_url = UNATTENDED.notify_settings(row["site"]) if UNATTENDED else (True, None)
    url = site_url or NOTIFY_URL
    if not (enabled and url):
        return
    body = {k: row[k] for k in row.keys()}
    body["text"] = (f"Panda Remote: {row['technician_name'] or row['technician_id']} connected to "
                    f"{row['device_hostname'] or row['device_id']} ({row['mode']}"
                    f"{', site ' + row['site'] if row['site'] else ''})")

    def send():
        try:
            req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:  # never block auditing on notifications
            log.warning("notify failed: %s", e)
    threading.Thread(target=send, daemon=True).start()


NONCE_TTL = 3600


def claim_nonce(nonce):
    """True if this nonce is new (and records it); False for a retry already stored."""
    with db() as con:
        con.execute("DELETE FROM seen_nonces WHERE at < ?", (dt.datetime.now().timestamp() - NONCE_TTL,))
        try:
            con.execute("INSERT INTO seen_nonces(nonce, at) VALUES(?, ?)", (nonce, dt.datetime.now().timestamp()))
            return True
        except sqlite3.IntegrityError:
            return False


def release_nonce(nonce):
    with db() as con:
        con.execute("DELETE FROM seen_nonces WHERE nonce=?", (nonce,))


def forward_upstream(path, raw, ip):
    try:
        req = urllib.request.Request(UPSTREAM + path, data=raw, method="POST", headers={
            "Content-Type": "application/json", "X-Forwarded-For": ip})
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:
        log.warning("forward to rustdesk-api failed: %s", e)


class Handler(BaseHTTPRequestHandler):
    server_version = "panda-audit"
    sys_version = ""

    def log_message(self, fmt, *args):
        log.info("%s %s", self.client_ip(), fmt % args)

    def client_ip(self):
        peer = self.client_address[0]
        try:
            if ipaddress.ip_address(peer) in TRUST_PROXY:
                # Caddy (the only proxy in front of us) sets/appends the real peer
                # address; earlier entries come from the client and are not trusted.
                xff = self.headers.get("X-Forwarded-For", "")
                if xff:
                    return xff.split(",")[-1].strip()
        except ValueError:
            pass
        return peer

    def reply(self, code, body=b'{"code":0,"message":"success","data":""}', ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def bearer(self):
        h = self.headers.get("Authorization", "")
        return h[7:].strip() if h[:7].lower() == "bearer " else ""

    def reply_json(self, code, obj):
        self.reply(code, json.dumps(obj).encode())

    def do_GET(self):
        if self.path == "/healthz":
            return self.reply(200, b"ok", "text/plain")
        if self.path == "/api/panda/rmm/devices":
            ip = self.client_ip()
            if not GUARD.rate_ok("panda", ip) or GUARD.locked("rmm-ip", ip):
                return self.reply_json(429, {"error": "too many requests"})
            code, res = UNATTENDED.rmm_devices(self.bearer())
            if code == 401:
                GUARD.fail("rmm-ip", ip, ip=ip)
            return self.reply_json(code, res)
        self.reply(404, b"not found", "text/plain")

    def internal_post(self):
        """Events from other Panda containers (panda-brand) on the stack network.
        Never routed by Caddy; anything that came through a proxy (X-Forwarded-For) or
        from outside the stack network is refused. Only 'branding' records are accepted."""
        peer = self.client_address[0]
        try:
            inside = ipaddress.ip_address(peer) in TRUST_PROXY
        except ValueError:
            inside = False
        if not inside or self.headers.get("X-Forwarded-For") or self.headers.get("Forwarded"):
            return self.reply(403, b'{"error":"forbidden"}')
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            return self.reply(413, b'{"error":"bad size"}')
        try:
            ev = json.loads(self.rfile.read(n))
        except ValueError:
            return self.reply(400, b'{"error":"bad json"}')
        if not isinstance(ev, dict) or ev.get("kind") != "branding":
            return self.reply(400, b'{"error":"unsupported kind"}')

        def clean(v, depth=0):
            if isinstance(v, dict) and depth < 2:
                return {s(k, 40): clean(x, depth + 1) for k, x in list(v.items())[:20]}
            if isinstance(v, (int, float, bool)) or v is None:
                return v
            return s(v, 200)
        data = clean({k: v for k, v in ev.items() if k != "kind"})
        try:
            locked_chain({"received_at": now(), "kind": "branding", "source": "panda-brand", "data": data})
        except Exception as e:
            log.error("branding audit record failed: %s", e)
            return self.reply(500, b'{"error":"audit write failed"}')
        log.info("branding %s by %s -> %s", data.get("action"), data.get("by"), data.get("version"))
        return self.reply(200)

    def do_POST(self):
        if self.path == "/internal/event":
            return self.internal_post()
        if self.path.startswith("/api/panda/"):
            return self.panda_post()
        if self.path in LOGIN_PATHS:
            return self.login_post()
        if self.path not in ("/api/audit/conn", "/api/audit/file"):
            return self.reply(404, b"not found", "text/plain")
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            return self.reply(413, b'{"error":"bad size"}')
        raw = self.rfile.read(n)
        try:
            ev = json.loads(raw)
            if not isinstance(ev, dict):
                raise ValueError("not an object")
        except ValueError:
            return self.reply(400, b'{"error":"bad json"}')
        ip = self.client_ip()
        kind = "conn" if self.path.endswith("/conn") else "file"
        nonce = s(ev.get("nonce"), 64)
        try:
            with _lock:
                if nonce and not claim_nonce(nonce):
                    return self.reply(200, b"")  # retry of an event already stored
                try:
                    append_chain({"received_at": now(), "kind": kind, "device_ip": ip, "data": ev})
                    if kind == "conn":
                        sid = record_conn(ev, ip)
                    else:
                        record_file(ev)
                        sid = None
                except Exception:
                    if nonce:
                        release_nonce(nonce)  # let the client's retry store it
                    raise
            if sid:
                notify(sid)
        except Exception as e:
            log.exception("failed to record audit event")
            # RustDesk retries 2xx-with-{"error"} bodies (same nonce).
            return self.reply(200, json.dumps({"error": f"panda-audit: {type(e).__name__}"}).encode())
        # Forward to rustdesk-api in the background (its admin UI shows the same
        # events); its reply never reaches the client.
        threading.Thread(target=forward_upstream, args=(self.path, raw, ip), daemon=True).start()
        # RustDesk 1.5.x treats only an EMPTY 2xx body as "stored".
        return self.reply(200, b"")


    def panda_post(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            return self.reply(413, b'{"error":"bad size"}')
        try:
            body = json.loads(self.rfile.read(n))
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.reply(400, b'{"error":"bad json"}')
        ip = self.client_ip()
        route = self.path[len("/api/panda/"):]
        if not GUARD.rate_ok("enroll" if route == "enroll" else "panda", ip):
            return self.reply_json(429, {"error": "too many requests, retry later", "allow": False})
        if route == "enroll":
            left = GUARD.locked("enroll-ip", ip)
            if left:
                return self.reply_json(429, {"error": f"too many failed enrollments from this address; retry in {left} s"})
        try:
            if route == "enroll":
                res = UNATTENDED.enroll(body, ip)
            elif route == "intent":
                res = UNATTENDED.intent(body, self.bearer(), ip)
            elif route == "authorize":
                res = UNATTENDED.authorize(body, ip)
            elif route == "unenroll":
                res = UNATTENDED.unenroll(body, ip)
            else:
                res = (404, {"error": "not found"})
        except Exception:
            log.exception("panda %s failed", route)
            res = (500, {"error": "server error", "allow": False})
        if route == "enroll":
            if res[0] in (400, 403, 409):
                GUARD.fail("enroll-ip", ip, ip=ip, site=str(body.get("site"))[:64])
            elif res[0] == 200:
                GUARD.success("enroll-ip", ip)
        self.reply_json(*res)

    def login_post(self):
        """Technician (/api/login) and admin (/api/admin/login) sign-in, proxied to
        rustdesk-api behind per-account and per-IP lockout plus a request-rate limit."""
        admin = self.path == "/api/admin/login"
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            return self.reply(413, b'{"error":"bad size"}')
        raw = self.rfile.read(n)
        try:
            body = json.loads(raw)
            user = str(body.get("username") or "").strip().lower()[:128] if isinstance(body, dict) else ""
        except ValueError:
            user = ""
        ip = self.client_ip()
        ukey = ("admin:" if admin else "") + user

        def refuse(msg, seconds):
            GUARD.chain({"kind": "security", "action": "login-refused", "admin": admin,
                         "username": user, "ip": ip, "reason": msg})
            text = f"{msg} Try again in {max(1, seconds // 60)} min, or ask a Panda admin to unlock it."
            if admin:
                return self.reply_json(429, {"code": 429, "message": text, "data": None})
            return self.reply_json(429, {"error": text})

        if not GUARD.rate_ok("login", ip):
            return refuse("Too many sign-in requests from this network.", 60)
        left = GUARD.locked("login-ip", ip)
        if left:
            return refuse("Too many failed sign-ins from this network.", left)
        left = GUARD.locked("login-user", ukey)
        if left:
            return refuse("This account is temporarily locked after repeated failed sign-ins.", left)

        req = urllib.request.Request(UPSTREAM + self.path, data=raw, method="POST", headers={
            "Content-Type": self.headers.get("Content-Type", "application/json"),
            "User-Agent": self.headers.get("User-Agent", "panda-audit"),
            "X-Forwarded-For": ip})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                status, out, ctype = r.status, r.read(), r.headers.get("Content-Type", "application/json")
        except urllib.error.HTTPError as e:
            status, out, ctype = e.code, e.read(), e.headers.get("Content-Type", "application/json")
        except Exception as e:
            log.warning("login upstream failed: %s", e)
            return self.reply_json(502, {"error": "sign-in service unavailable"})
        try:
            res = json.loads(out)
        except ValueError:
            res = {}
        ok = status == 200 and isinstance(res, dict) and (
            res.get("code") == 0 if admin else bool(res.get("access_token")))
        if ok:
            GUARD.success("login-user", ukey)
            GUARD.chain({"kind": "security", "action": "login", "admin": admin, "username": user, "ip": ip})
        else:
            GUARD.chain({"kind": "security", "action": "login-failed", "admin": admin,
                         "username": user, "ip": ip, "status": status})
            GUARD.fail("login-user", ukey, ip=ip, username=user)
            GUARD.fail("login-ip", ip, ip=ip)
        self.reply(status, out, ctype)


def locked_chain(record):
    with _lock:
        append_chain(record)


UNATTENDED = None
GUARD = None
LOGIN_PATHS = ("/api/login", "/api/admin/login")


def main():
    global UNATTENDED, GUARD
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    init()
    UNATTENDED = panda_unattended.Unattended(db, UPSTREAM, locked_chain)
    GUARD = panda_guard.Guard(db, lambda r: locked_chain({"received_at": now(), **r}))
    host, port = LISTEN.rsplit(":", 1)
    srv = ThreadingHTTPServer((host, int(port)), Handler)
    log.info("panda-audit listening on %s, upstream %s, notify=%s", LISTEN, UPSTREAM, bool(NOTIFY_URL))
    srv.serve_forever()


if __name__ == "__main__":
    main()
