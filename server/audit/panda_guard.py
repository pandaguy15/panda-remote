"""Rate limiting and lockout for panda-audit's public endpoints.

Two mechanisms, both per client IP as seen through Caddy:

  * request rate   in-memory sliding window per (bucket, ip); over the limit -> 429.
                   Protects against floods; resets when the container restarts.
  * lockout        failures are counted in audit.db (survive restarts). Too many
                   failures inside the window lock the key (an IP, or a technician
                   account) for LOCK seconds. Every lock is written to the audit chain.

Defaults follow CJIS Security Policy 5.5.3 (no more than 5 consecutive invalid logon
attempts, then lock for at least 10 minutes). All values can be tuned in .env:

  GUARD_LOGIN_USER_FAILS=5     GUARD_LOGIN_USER_WINDOW=900   GUARD_LOGIN_USER_LOCK=900
  GUARD_LOGIN_IP_FAILS=20      GUARD_LOGIN_IP_WINDOW=3600    GUARD_LOGIN_IP_LOCK=3600
  GUARD_LOGIN_RATE=20          (requests / minute / IP to the login endpoints)
  GUARD_ENROLL_IP_FAILS=10     GUARD_ENROLL_IP_WINDOW=900    GUARD_ENROLL_IP_LOCK=900
  GUARD_ENROLL_RATE=120        (a school behind one NAT may enroll hundreds of PCs)
  GUARD_PANDA_RATE=600         (intent / authorize / unenroll / rmm)

An admin can lift a lock early:  panda-admin lock list | lock clear (--user U | --ip IP)
"""
import collections
import os
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS guard_fail (kind TEXT NOT NULL, key TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_guard_fail ON guard_fail(kind, key, at);
CREATE TABLE IF NOT EXISTS guard_lock (
  kind TEXT NOT NULL, key TEXT NOT NULL, until REAL NOT NULL, reason TEXT,
  PRIMARY KEY (kind, key)
);
"""


def _env(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# kind -> (max failures, window seconds, lock seconds)
POLICY = {
    "login-user": (_env("GUARD_LOGIN_USER_FAILS", 5), _env("GUARD_LOGIN_USER_WINDOW", 900),
                   _env("GUARD_LOGIN_USER_LOCK", 900)),
    "login-ip": (_env("GUARD_LOGIN_IP_FAILS", 20), _env("GUARD_LOGIN_IP_WINDOW", 3600),
                 _env("GUARD_LOGIN_IP_LOCK", 3600)),
    "enroll-ip": (_env("GUARD_ENROLL_IP_FAILS", 10), _env("GUARD_ENROLL_IP_WINDOW", 900),
                  _env("GUARD_ENROLL_IP_LOCK", 900)),
    "rmm-ip": (10, 900, 900),
}
# bucket -> requests per minute per IP
RATES = {
    "login": _env("GUARD_LOGIN_RATE", 20),
    "enroll": _env("GUARD_ENROLL_RATE", 120),
    "panda": _env("GUARD_PANDA_RATE", 600),
}


class Guard:
    def __init__(self, db, chain):
        self.db = db          # () -> sqlite3 connection on audit.db
        self.chain = chain    # (record) -> None, appends to the audit hash chain
        self._mu = threading.Lock()
        self._hits = collections.defaultdict(collections.deque)
        with self.db() as con:
            con.executescript(SCHEMA)

    # --- request rate (memory) ------------------------------------------------
    def rate_ok(self, bucket, ip):
        limit = RATES.get(bucket, 600)
        if limit <= 0:
            return True
        now = time.monotonic()
        with self._mu:
            q = self._hits[(bucket, ip)]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self._hits) > 50000:  # bound memory under a spoofed-source flood
                self._hits.clear()
        return True

    # --- lockouts (audit.db) --------------------------------------------------
    def locked(self, kind, key):
        """Seconds left on a lock, or 0."""
        if not key:
            return 0
        with self.db() as con:
            r = con.execute("SELECT until FROM guard_lock WHERE kind=? AND key=?", (kind, key)).fetchone()
        left = (r[0] - time.time()) if r else 0
        return int(left) + 1 if left > 0 else 0

    def fail(self, kind, key, ip=None, **detail):
        """Record a failure; returns lock seconds if this failure caused a lock, else 0."""
        if not key:
            return 0
        max_fails, window, lock_s = POLICY[kind]
        now = time.time()
        with self.db() as con:
            con.execute("DELETE FROM guard_fail WHERE at < ?", (now - 86400,))
            con.execute("INSERT INTO guard_fail(kind, key, at) VALUES(?,?,?)", (kind, key, now))
            n = con.execute("SELECT COUNT(*) FROM guard_fail WHERE kind=? AND key=? AND at>=?",
                            (kind, key, now - window)).fetchone()[0]
            if n < max_fails:
                return 0
            con.execute("INSERT OR REPLACE INTO guard_lock(kind, key, until, reason) VALUES(?,?,?,?)",
                        (kind, key, now + lock_s, f"{n} failures in {window}s"))
            con.execute("DELETE FROM guard_fail WHERE kind=? AND key=?", (kind, key))
        self.chain({"kind": "security", "action": "lockout", "lock_kind": kind, "key": key,
                    "ip": ip, "seconds": lock_s, "failures": n, **detail})
        return lock_s

    def success(self, kind, key):
        """A success resets the failure count for that key (consecutive failures)."""
        if key:
            with self.db() as con:
                con.execute("DELETE FROM guard_fail WHERE kind=? AND key=?", (kind, key))

    def clear(self, kind, key):
        with self.db() as con:
            n = con.execute("DELETE FROM guard_lock WHERE kind=? AND key=?", (kind, key)).rowcount
            con.execute("DELETE FROM guard_fail WHERE kind=? AND key=?", (kind, key))
        return n

    def list_locks(self):
        with self.db() as con:
            return con.execute("SELECT kind, key, until, reason FROM guard_lock WHERE until > ? "
                               "ORDER BY until", (time.time(),)).fetchall()
