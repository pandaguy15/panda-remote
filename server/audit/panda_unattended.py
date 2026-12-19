"""Panda Remote Service (unattended) — enrollment, connect authorization, revocation.

Mounted into panda-audit (same process, same audit.db). Endpoints, all under /api/panda/:

  POST enroll       device, first start after the MSI install
                    {enroll_token, site, id, password, hostname, platform, version, uuid}
                    -> {device_token, policy}
                    Stores the device's long random password in the site's shared address
                    book (rustdesk-api) — the ONLY copy outside the device. Technicians see
                    it there only after logging in to rustdesk-api.
  POST intent       technician app, right before it connects
                    Authorization: Bearer <rustdesk-api access token>
                    {device_id, tech_rustdesk_id}
                    Token is validated against rustdesk-api (user must exist and be enabled)
                    and the user must have a rule on the device's site collection (or be
                    admin). Records a 120 s single-use intent.
  POST authorize    device, on every unattended login after the password matched
                    {device_id, device_token, peer_id, peer_name}
                    -> {allow, consent, banner, technician, reason}
                    allow only if: device enrolled and not revoked, site not disabled, and an
                    unexpired intent exists from that technician RustDesk ID. Consumed on use.
  POST unenroll     device, on uninstall (best effort) {device_id, device_token}
  GET  rmm/devices  RMM hook (disabled unless PANDA_RMM_TOKEN is set): read-only inventory.
                    Authorization: Bearer <PANDA_RMM_TOKEN>. No passwords are ever returned.

Admin operations live in panda_admin.py (CLI) and act on the same tables.
"""
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger("panda-unattended")

API_DB = os.environ.get("RUSTDESK_API_DB", "/api-data/rustdeskapi.db")
ADMIN_USER = os.environ.get("PANDA_SVC_ADMIN_USER", "admin")
ADMIN_PASS = os.environ.get("PANDA_SVC_ADMIN_PASSWORD", "")
RMM_TOKEN = os.environ.get("PANDA_RMM_TOKEN", "").strip()
INTENT_TTL = int(os.environ.get("PANDA_INTENT_TTL", "120"))
ID_RE = re.compile(r"^[0-9]{6,12}$|^[A-Za-z0-9_-]{6,32}$")
SITE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
SITE_TYPES = ("school", "police", "fire", "municipal", "smb", "other")
# CJIS/FERPA customers: consent prompt is ON by default and stays ON unless the
# site record is explicitly changed with --allow-silent (documented authorization).
CONSENT_DEFAULT_ON = ("school", "police", "fire", "municipal")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
  name          TEXT PRIMARY KEY,          -- client/site tag, e.g. acme-isd
  display_name  TEXT NOT NULL,
  site_type     TEXT NOT NULL,             -- school|police|fire|municipal|smb|other
  consent       INTEGER NOT NULL DEFAULT 1,-- 1 = customer must click Accept
  banner        INTEGER NOT NULL DEFAULT 1,-- 1 = on-screen "session active" window
  notify        INTEGER NOT NULL DEFAULT 1,-- 1 = webhook notify on connect
  notify_url    TEXT,                      -- per-site webhook (falls back to NOTIFY_WEBHOOK_URL)
  silent_authorized_by TEXT,               -- who at the client authorized silent connect, and when
  collection_id INTEGER,                   -- rustdesk-api address book collection
  disabled      INTEGER NOT NULL DEFAULT 0,
  created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS enroll_tokens (
  token_hash  TEXT PRIMARY KEY,            -- sha256(token); the token itself is never stored
  site        TEXT NOT NULL REFERENCES sites(name),
  expires_at  TEXT NOT NULL,
  max_uses    INTEGER NOT NULL,
  uses        INTEGER NOT NULL DEFAULT 0,
  note        TEXT,
  created_at  TEXT NOT NULL,
  revoked     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS devices (
  device_id     TEXT PRIMARY KEY,          -- RustDesk ID
  site          TEXT NOT NULL,
  hostname      TEXT, platform TEXT, version TEXT, uuid TEXT,
  token_hash    TEXT NOT NULL,             -- sha256(device_token)
  enrolled_at   TEXT NOT NULL,
  last_seen_at  TEXT,
  revoked_at    TEXT,
  revoked_by    TEXT,
  ab_row_id     INTEGER                    -- rustdesk-api address book row
);
CREATE TABLE IF NOT EXISTS intents (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id     TEXT NOT NULL,
  tech_rd_id    TEXT NOT NULL,             -- technician's own RustDesk ID (LoginRequest.my_id)
  tech_user     TEXT NOT NULL,             -- rustdesk-api username
  created_at    REAL NOT NULL,
  used_at       REAL
);
CREATE INDEX IF NOT EXISTS idx_intents_dev ON intents(device_id, tech_rd_id);
"""


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def iso(t=None):
    return (t or utcnow()).isoformat(timespec="seconds")


def sha(v):
    return hashlib.sha256(v.encode()).hexdigest()


def init(con):
    con.executescript(SCHEMA)


# --------------------------------------------------------------------------- rustdesk-api
class RustdeskApi:
    """Thin client for rustdesk-api: admin API for writes, read-only SQLite for lookups."""

    def __init__(self, upstream):
        self.upstream = upstream
        self._token = None
        self._lock = threading.Lock()

    # -- admin API (writes)
    def _admin(self, path, body=None, method="POST", retry=True):
        if not ADMIN_PASS:
            raise RuntimeError("PANDA_SVC_ADMIN_PASSWORD not set; cannot write address book")
        with self._lock:
            if not self._token:
                r = self._req("/api/admin/login", {"username": ADMIN_USER, "password": ADMIN_PASS,
                                                     "platform": "panda-svc"})
                if r.get("code") != 0:
                    raise RuntimeError(f"rustdesk-api admin login failed: {r.get('message')}")
                self._token = r["data"]["token"]
            token = self._token
        r = self._req(path, body, method, {"api-token": token})
        if r.get("code") in (401, 403) and retry:
            self._token = None
            return self._admin(path, body, method, retry=False)
        if r.get("code") != 0:
            raise RuntimeError(f"rustdesk-api {path}: {r.get('message')}")
        return r.get("data")

    def _req(self, path, body=None, method="POST", headers=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.upstream + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return {"code": e.code, **json.loads(e.read() or b"{}")}
            except ValueError:
                return {"code": e.code, "message": str(e)}

    def ensure_collection(self, name):
        """Create (or find) the admin-owned shared collection for a site; returns its id."""
        uid = self.admin_user_id()
        c = self.ro().execute("SELECT id FROM address_book_collections WHERE user_id=? AND name=?",
                              (uid, name)).fetchone()
        if c:
            return c[0]
        self._admin("/api/admin/address_book_collection/create", {"user_id": uid, "name": name})
        return self.ro().execute("SELECT id FROM address_book_collections WHERE user_id=? AND name=?",
                                 (uid, name)).fetchone()[0]

    def upsert_device(self, collection_id, device_id, password, hostname, platform, site):
        uid = self.admin_user_id()
        row = self.ro().execute(
            "SELECT row_id FROM address_books WHERE user_id=? AND id=? AND collection_id=?",
            (uid, device_id, collection_id)).fetchone()
        body = {"id": device_id, "user_id": uid, "collection_id": collection_id,
                "password": password, "hostname": hostname or "", "alias": hostname or device_id,
                "platform": platform or "", "tags": [site, "unattended"]}
        if row:
            body["row_id"] = row[0]
            self._admin("/api/admin/address_book/update", body)
            return row[0]
        self._admin("/api/admin/address_book/create", body)
        return self.ro().execute(
            "SELECT row_id FROM address_books WHERE user_id=? AND id=? AND collection_id=?",
            (uid, device_id, collection_id)).fetchone()[0]

    def delete_device(self, row_id):
        if row_id:
            self._admin("/api/admin/address_book/delete", {"row_id": row_id})

    # -- read-only DB (lookups)
    def ro(self):
        con = sqlite3.connect(f"file:{API_DB}?mode=ro", uri=True, timeout=10)
        return con

    def admin_user_id(self):
        r = self.ro().execute("SELECT id FROM users WHERE username=?", (ADMIN_USER,)).fetchone()
        if not r:
            raise RuntimeError(f"rustdesk-api user {ADMIN_USER!r} not found")
        return r[0]

    def user_from_token(self, bearer):
        """Validate a technician's client access token with rustdesk-api itself."""
        r = self._req("/api/currentUser", {}, "POST", {"Authorization": f"Bearer {bearer}"})
        name = r.get("name")
        if not name or r.get("status", 1) != 1:
            return None
        u = self.ro().execute("SELECT id, username, group_id, is_admin, status FROM users WHERE username=?",
                              (name,)).fetchone()
        if not u or u[4] != 1:
            return None
        return {"id": u[0], "username": u[1], "group_id": u[2], "is_admin": bool(u[3])}

    def can_access(self, user, collection_id):
        if user["is_admin"]:
            return True
        r = self.ro().execute(
            "SELECT 1 FROM address_book_collection_rules WHERE collection_id=? AND rule>=1 AND "
            "((type=1 AND to_id=?) OR (type=2 AND to_id=?))",
            (collection_id, user["id"], user["group_id"])).fetchone()
        return bool(r)


# --------------------------------------------------------------------------- handlers
class Unattended:
    def __init__(self, dbf, upstream, audit_chain):
        self.db = dbf
        self.api = RustdeskApi(upstream)
        self.chain = audit_chain  # callable(record) -> appends to the hash-chained log
        with self.db() as con:
            init(con)

    def _audit(self, action, **kw):
        self.chain({"received_at": iso(), "kind": "panda", "action": action, "data": kw})

    def policy(self, site_row):
        return {"site": site_row["name"], "consent": bool(site_row["consent"]),
                "banner": bool(site_row["banner"]), "notify": bool(site_row["notify"])}

    # POST /api/panda/enroll
    def enroll(self, body, ip):
        tok = str(body.get("enroll_token") or "")
        site = str(body.get("site") or "").lower()
        dev = str(body.get("id") or "")
        pw = str(body.get("password") or "")
        if not (tok and SITE_RE.match(site) and ID_RE.match(dev)):
            return 400, {"error": "bad request"}
        if len(pw) < 24:
            return 400, {"error": "password too short (device must generate >= 24 random chars)"}
        uuid = str(body.get("uuid") or "")[:128]
        with self.db() as con:
            con.row_factory = sqlite3.Row
            srow = con.execute("SELECT * FROM sites WHERE name=?", (site,)).fetchone()
            existing = con.execute("SELECT revoked_at, revoked_by, uuid FROM devices WHERE device_id=?",
                                   (dev,)).fetchone()
        if not srow or srow["disabled"]:
            self._audit("enroll-denied", device_id=dev, site=site, reason="site unknown or disabled", ip=ip)
            return 403, {"error": "enrollment token invalid, expired, used up, or for another site"}
        if existing and existing["revoked_at"] and existing["revoked_by"] != "uninstall":
            # An admin revocation is sticky; only `panda-admin device unrevoke` lifts it.
            self._audit("enroll-denied-revoked", device_id=dev, site=site, ip=ip)
            return 403, {"error": "device was revoked; un-revoke it with panda-admin first"}
        if existing and not existing["revoked_at"] and existing["uuid"] and existing["uuid"] != uuid:
            # Same ID, different machine: never let a token holder take over an enrolled
            # device's address-book password and device token.
            self._audit("enroll-denied-conflict", device_id=dev, site=site, ip=ip)
            return 409, {"error": "this ID is already enrolled from another machine; "
                                  "an admin must run `panda-admin device forget` first"}
        # Claim one use atomically: concurrent enrollments can never exceed max_uses.
        with self.db() as con:
            claimed = con.execute(
                "UPDATE enroll_tokens SET uses=uses+1 WHERE token_hash=? AND site=? AND revoked=0"
                " AND uses<max_uses AND expires_at>=?", (sha(tok), site, iso())).rowcount == 1
        if not claimed:
            self._audit("enroll-denied", device_id=dev, site=site, ip=ip)
            return 403, {"error": "enrollment token invalid, expired, used up, or for another site"}
        try:
            cid = srow["collection_id"] or self.api.ensure_collection(f"Site: {site}")
            row_id = self.api.upsert_device(cid, dev, pw, body.get("hostname"), body.get("platform"), site)
        except Exception:
            with self.db() as con:  # give the use back; the device retries later
                con.execute("UPDATE enroll_tokens SET uses=uses-1 WHERE token_hash=?", (sha(tok),))
            raise
        device_token = secrets.token_urlsafe(32)
        with self.db() as con:
            con.execute("UPDATE sites SET collection_id=? WHERE name=?", (cid, site))
            con.execute(
                "INSERT INTO devices(device_id, site, hostname, platform, version, uuid, token_hash,"
                " enrolled_at, last_seen_at, ab_row_id) VALUES(?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(device_id) DO UPDATE SET site=excluded.site, hostname=excluded.hostname,"
                " platform=excluded.platform, version=excluded.version, uuid=excluded.uuid,"
                " token_hash=excluded.token_hash, enrolled_at=excluded.enrolled_at,"
                " last_seen_at=excluded.last_seen_at, ab_row_id=excluded.ab_row_id,"
                " revoked_at=NULL, revoked_by=NULL"
                # never resurrect a device an admin revoked in the meantime
                " WHERE devices.revoked_at IS NULL OR devices.revoked_by='uninstall'",
                (dev, site, str(body.get("hostname") or "")[:128], str(body.get("platform") or "")[:32],
                 str(body.get("version") or "")[:32], uuid,
                 sha(device_token), iso(), iso(), row_id))
            stored = con.execute("SELECT changes()").fetchone()[0] == 1
            if not stored:
                con.execute("UPDATE enroll_tokens SET uses=uses-1 WHERE token_hash=?", (sha(tok),))
        if not stored:
            try:
                self.api.delete_device(row_id)
            except Exception as e:
                log.warning("address book cleanup failed for %s: %s", dev, e)
            self._audit("enroll-denied-revoked", device_id=dev, site=site, ip=ip)
            return 403, {"error": "device was revoked; un-revoke it with panda-admin first"}
        self._audit("enroll", device_id=dev, site=site, hostname=body.get("hostname"), ip=ip)
        return 200, {"device_token": device_token, "policy": self.policy(srow)}

    # POST /api/panda/intent
    def intent(self, body, bearer, ip):
        dev = str(body.get("device_id") or "")
        tech_rd = str(body.get("tech_rustdesk_id") or "")
        if not (bearer and ID_RE.match(dev) and ID_RE.match(tech_rd)):
            return 400, {"error": "bad request"}
        user = self.api.user_from_token(bearer)
        if not user:
            self._audit("intent-denied", device_id=dev, tech_rd_id=tech_rd, reason="bad token", ip=ip)
            return 401, {"error": "not logged in"}
        with self.db() as con:
            d = con.execute("SELECT d.site, d.revoked_at, s.collection_id FROM devices d "
                            "JOIN sites s ON s.name=d.site WHERE d.device_id=?", (dev,)).fetchone()
            if not d:
                # Not an unattended device (e.g. attended Support session): nothing to do.
                return 200, {"unattended": False}
            if d[1]:
                return 403, {"error": "device revoked"}
            if not self.api.can_access(user, d[2]):
                self._audit("intent-denied", device_id=dev, tech=user["username"], reason="no site access", ip=ip)
                return 403, {"error": "no access to this client"}
            con.execute("DELETE FROM intents WHERE created_at < ?", (time.time() - 3600,))
            con.execute("INSERT INTO intents(device_id, tech_rd_id, tech_user, created_at) VALUES(?,?,?,?)",
                        (dev, tech_rd, user["username"], time.time()))
        return 200, {"unattended": True, "ttl": INTENT_TTL}

    # POST /api/panda/authorize
    def authorize(self, body, ip):
        dev = str(body.get("device_id") or "")
        dtok = str(body.get("device_token") or "")
        peer = str(body.get("peer_id") or "")
        if not (ID_RE.match(dev) and dtok and ID_RE.match(peer)):
            return 400, {"allow": False, "reason": "bad request"}
        code, res, intent_id = self._decide(dev, dtok, peer)
        # Writes + audit happen outside the read transaction (one writer at a time).
        with self.db() as con:
            if code != 403:
                ver = str(body.get("version") or "")[:32]
                con.execute("UPDATE devices SET last_seen_at=?, version=COALESCE(NULLIF(?, ''), version)"
                            " WHERE device_id=?", (iso(), ver, dev))
            if intent_id:
                t = time.time()
                # Atomic claim: a concurrent authorize that read the same intent loses here.
                won = con.execute("UPDATE intents SET used_at=? WHERE id=? AND used_at IS NULL",
                                  (t, intent_id)).rowcount == 1
                # One connect can post more than one intent; a leftover must never
                # authorize a later connection, so consume every pending intent of the pair.
                con.execute("UPDATE intents SET used_at=? WHERE device_id=? AND tech_rd_id=? "
                            "AND used_at IS NULL", (t, dev, peer))
                if not won and res["allow"]:
                    res = {"allow": False, "reason": "connect intent already used; reconnect"}
        if res["allow"]:
            self._audit("authorize", device_id=dev, peer_id=peer, ip=ip,
                        **{k: v for k, v in res.items() if k != "allow"})
        else:
            self._audit("authorize-denied", device_id=dev, peer_id=peer, reason=res["reason"], ip=ip)
        return code, res

    def _decide(self, dev, dtok, peer):
        deny = lambda reason, code=200: (code, {"allow": False, "reason": reason}, None)  # noqa: E731
        with self.db() as con:
            con.row_factory = sqlite3.Row
            d = con.execute("SELECT * FROM devices WHERE device_id=?", (dev,)).fetchone()
            if not d or not hmac.compare_digest(d["token_hash"], sha(dtok)):
                return deny("device not enrolled", 403)
            if d["revoked_at"]:
                return deny("device revoked")
            srow = con.execute("SELECT * FROM sites WHERE name=?", (d["site"],)).fetchone()
            if not srow or srow["disabled"]:
                return deny("site disabled")
            it = con.execute("SELECT id, tech_user FROM intents WHERE device_id=? AND tech_rd_id=? "
                             "AND used_at IS NULL AND created_at>=? ORDER BY id DESC LIMIT 1",
                             (dev, peer, time.time() - INTENT_TTL)).fetchone()
        if not it:
            return deny("technician not signed in to Panda Remote Technician")
        # Re-check the technician is still enabled right now (immediate revoke).
        u = self.api.ro().execute("SELECT status FROM users WHERE username=?", (it["tech_user"],)).fetchone()
        if not u or u[0] != 1:
            return deny("technician disabled")
        return 200, {"allow": True, "technician": it["tech_user"], **self.policy(srow)}, it["id"]

    # POST /api/panda/unenroll
    def unenroll(self, body, ip):
        dev, dtok = str(body.get("device_id") or ""), str(body.get("device_token") or "")
        with self.db() as con:
            d = con.execute("SELECT token_hash, ab_row_id FROM devices WHERE device_id=?", (dev,)).fetchone()
            if not d or not hmac.compare_digest(d[0], sha(dtok)):
                return 403, {"error": "unknown device"}
            con.execute("UPDATE devices SET revoked_at=?, revoked_by='uninstall' WHERE device_id=?", (iso(), dev))
        try:
            self.api.delete_device(d[1])
        except Exception as e:
            log.warning("address book delete failed for %s: %s", dev, e)
        self._audit("unenroll", device_id=dev, ip=ip)
        return 200, {"ok": True}

    # GET /api/panda/rmm/devices  (future Panda RMM integration hook)
    def rmm_devices(self, bearer):
        if not RMM_TOKEN:
            return 404, {"error": "not enabled"}
        if not hmac.compare_digest(bearer or "", RMM_TOKEN):
            return 401, {"error": "unauthorized"}
        with self.db() as con:
            con.row_factory = sqlite3.Row
            rows = con.execute("SELECT device_id, site, hostname, platform, version, uuid, enrolled_at,"
                               " last_seen_at, revoked_at FROM devices ORDER BY site, hostname").fetchall()
        return 200, {"devices": [dict(r) for r in rows]}

    def device_site(self, device_id):
        """Site an enrolled device belongs to (also after revocation), or None."""
        if not device_id:
            return None
        with self.db() as con:
            r = con.execute("SELECT site FROM devices WHERE device_id=?", (device_id,)).fetchone()
        return r[0] if r else None

    def notify_settings(self, site):
        """(enabled, per-site url) for panda-audit's notify-on-connect."""
        if not site:
            return True, None
        with self.db() as con:
            r = con.execute("SELECT notify, notify_url FROM sites WHERE name=?", (site,)).fetchone()
        return (bool(r[0]), r[1]) if r else (True, None)
