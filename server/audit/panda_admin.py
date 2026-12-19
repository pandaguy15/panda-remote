#!/usr/bin/env python3
"""panda-admin — manage Panda Remote Service (unattended) clients, devices and technicians.

Run on the server through the wrapper:   sudo server/scripts/panda-admin.sh <command> ...

  site add NAME --type school|police|fire|municipal|smb|other [--display "Acme ISD"]
           [--allow-silent --authorized-by "J. Doe, IT Director, 2026-12-18 email"]
           [--no-banner] [--no-notify] [--notify-url URL]
  site set NAME [--consent|--allow-silent --authorized-by ...] [--banner|--no-banner]
           [--notify|--no-notify] [--notify-url URL] [--disable|--enable]
  site list
  site grant NAME (--user USERNAME | --group GROUPNAME)     technician/group may see + connect
  site revoke-grant NAME (--user USERNAME | --group GROUPNAME)
  token create SITE [--days 14] [--uses 250] [--note TEXT]  prints token + silent install line
                                            (every token expires: 1-90 days; 1-5000 uses; --uses 1 = single-use)
  token list [SITE]
  token revoke TOKEN_PREFIX
  device list [--site SITE] [--all]
  device revoke DEVICE_ID [--by NAME]       immediate: next connect is refused, AB entry removed
  device unrevoke DEVICE_ID                 allow re-enrollment
  device forget DEVICE_ID                   delete the record (lets another machine enroll this ID)
  group add NAME [--shared]                 create a rustdesk-api user group (e.g. technicians)
  tech add USERNAME --group NAME [--nickname "Zubair"] [--email E]
                                            create a technician; the password is read from stdin
                                            (min 12 chars, never printed), e.g.
                                            printf '%s' "$PW" | panda-admin.sh tech add zubair --group technicians
  tech list
  tech revoke USERNAME                      disable the rustdesk-api user + kill all tokens
  tech enable USERNAME
  lock list                                 sign-in / enrollment lockouts in force
  lock clear (--user USERNAME | --admin-user USERNAME | --ip ADDRESS)
  bootstrap                                 (install.sh) create/refresh the panda-svc API account
"""
import argparse
import datetime as dt
import os
import re
import secrets
import sqlite3
import sys

import panda_unattended as pu

DATA_DIR = os.environ.get("DATA_DIR", "/data")
UPSTREAM = os.environ.get("UPSTREAM", "http://api:21114").rstrip("/")
DOMAIN = os.environ.get("PANDA_DOMAIN", "remote.pandatechs.com")


def db():
    con = sqlite3.connect(os.path.join(DATA_DIR, "audit.db"), timeout=30)
    con.row_factory = sqlite3.Row
    return con


def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def chain(record):
    # Admin actions are audited in the same hash chain as sessions.
    sys.path.insert(0, os.path.dirname(__file__))
    import panda_audit
    panda_audit.DATA_DIR = DATA_DIR
    panda_audit.append_chain(record)


def audit(action, **kw):
    chain({"received_at": pu.iso(), "kind": "admin", "action": action,
           "operator": os.environ.get("PANDA_OPERATOR", "unknown"), "data": kw})


def table(rows, cols):
    if not rows:
        print("(none)")
        return
    w = {c: max(len(c), *(len(str(r[c] if r[c] is not None else "")) for r in rows)) for c in cols}
    print("  ".join(c.ljust(w[c]) for c in cols))
    for r in rows:
        print("  ".join(str(r[c] if r[c] is not None else "").ljust(w[c]) for c in cols))


# ------------------------------------------------------------------ sites
def site_add(a, api):
    if not pu.SITE_RE.match(a.name):
        die("site name: lowercase letters, digits, dashes (e.g. acme-isd)")
    if a.type not in pu.SITE_TYPES:
        die(f"--type must be one of {', '.join(pu.SITE_TYPES)}")
    consent = 1
    if a.allow_silent:
        if not a.authorized_by:
            die("--allow-silent requires --authorized-by (who at the client authorized it, when, how)")
        consent = 0
    with db() as con:
        if con.execute("SELECT 1 FROM sites WHERE name=?", (a.name,)).fetchone():
            die("site exists (use: site set)")
    cid = api.ensure_collection(f"Site: {a.name}")
    with db() as con:
        con.execute("INSERT INTO sites(name, display_name, site_type, consent, banner, notify, notify_url,"
                    " silent_authorized_by, collection_id, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (a.name, a.display or a.name, a.type, consent, 0 if a.no_banner else 1,
                     0 if a.no_notify else 1, a.notify_url, a.authorized_by if not consent else None,
                     cid, pu.iso()))
    audit("site-add", site=a.name, type=a.type, consent=consent, authorized_by=a.authorized_by)
    print(f"site {a.name} created (address book collection 'Site: {a.name}', id {cid}); "
          f"consent prompt {'ON' if consent else 'OFF (silent connect authorized)'}")
    if a.type in pu.CONSENT_DEFAULT_ON and not consent:
        print(f"WARNING: {a.type} sites default to consent ON (CJIS/FERPA). Keep the written authorization on file.")
    print(f"next: panda-admin site grant {a.name} --group <technicians>; panda-admin token create {a.name}")


def site_set(a, api):
    sets, args = [], []
    if a.consent:
        sets += ["consent=1", "silent_authorized_by=NULL"]
    if a.allow_silent:
        if not a.authorized_by:
            die("--allow-silent requires --authorized-by")
        sets += ["consent=0", "silent_authorized_by=?"]
        args.append(a.authorized_by)
    for flag, col, val in ((a.banner, "banner", 1), (a.no_banner, "banner", 0), (a.notify, "notify", 1),
                           (a.no_notify, "notify", 0), (a.disable, "disabled", 1), (a.enable, "disabled", 0)):
        if flag:
            sets.append(f"{col}={val}")
    if a.notify_url is not None:
        sets.append("notify_url=?")
        args.append(a.notify_url or None)
    if not sets:
        die("nothing to change")
    with db() as con:
        n = con.execute(f"UPDATE sites SET {', '.join(sets)} WHERE name=?", (*args, a.name)).rowcount
    if not n:
        die("no such site")
    audit("site-set", site=a.name, changes=sets, authorized_by=a.authorized_by)
    print("updated. Consent changes apply to the next connection; banner changes after the device's next policy sync.")


def site_list(a, api):
    with db() as con:
        rows = con.execute("SELECT s.*, (SELECT COUNT(*) FROM devices d WHERE d.site=s.name AND d.revoked_at IS NULL)"
                           " AS devices FROM sites s ORDER BY name").fetchall()
    table(rows, ["name", "display_name", "site_type", "consent", "banner", "notify", "disabled", "devices",
                 "silent_authorized_by"])


def _target(a, api):
    con = api.ro()
    if a.user:
        r = con.execute("SELECT id FROM users WHERE username=?", (a.user,)).fetchone()
        return (1, r[0]) if r else die(f"no rustdesk-api user {a.user}")
    r = con.execute("SELECT id FROM groups WHERE name=?", (a.group,)).fetchone()
    return (2, r[0]) if r else die(f"no rustdesk-api group {a.group}")


def site_grant(a, api):
    with db() as con:
        s = con.execute("SELECT collection_id FROM sites WHERE name=?", (a.name,)).fetchone()
    if not s:
        die("no such site")
    typ, to_id = _target(a, api)
    api._admin("/api/admin/address_book_collection_rule/create",
               {"user_id": api.admin_user_id(), "collection_id": s[0], "rule": 1, "type": typ, "to_id": to_id})
    audit("site-grant", site=a.name, user=a.user, group=a.group)
    print("granted (read access to the site's address book = may connect to its devices)")


def site_revoke_grant(a, api):
    with db() as con:
        s = con.execute("SELECT collection_id FROM sites WHERE name=?", (a.name,)).fetchone()
    if not s:
        die("no such site")
    typ, to_id = _target(a, api)
    rows = api.ro().execute("SELECT id FROM address_book_collection_rules WHERE collection_id=? AND type=? AND to_id=?",
                            (s[0], typ, to_id)).fetchall()
    for (rid,) in rows:
        api._admin("/api/admin/address_book_collection_rule/delete", {"id": rid})
    audit("site-revoke-grant", site=a.name, user=a.user, group=a.group)
    print(f"removed {len(rows)} rule(s); takes effect on the next connect attempt")


# ------------------------------------------------------------------ tokens
def token_create(a, api):
    if not 1 <= a.days <= 90:
        die("--days must be 1-90 (tokens always expire)")
    if not 1 <= a.uses <= 5000:
        die("--uses must be 1-5000 (use 1 for a single machine)")
    with db() as con:
        if not con.execute("SELECT 1 FROM sites WHERE name=? AND disabled=0", (a.site,)).fetchone():
            die("no such (enabled) site")
        tok = "pe_" + secrets.token_urlsafe(24)
        exp = pu.iso(pu.utcnow() + dt.timedelta(days=a.days))
        con.execute("INSERT INTO enroll_tokens(token_hash, site, expires_at, max_uses, note, created_at)"
                    " VALUES(?,?,?,?,?,?)", (pu.sha(tok), a.site, exp, a.uses, a.note, pu.iso()))
    audit("token-create", site=a.site, prefix=tok[:10], expires_at=exp, max_uses=a.uses)
    print(f"Enrollment token for {a.site} (expires {exp}, max {a.uses} devices). Shown ONCE:\n\n  {tok}\n")
    print("Silent install (RMM / GPO / script, elevated):\n")
    print(f'  msiexec /i PandaRemoteService.msi /qn SITE={a.site} ENROLL_TOKEN={tok} /l*v %TEMP%\\panda-remote-install.log\n')
    print(f"Download: https://{DOMAIN}/downloads/PandaRemoteService.msi")


def token_list(a, api):
    with db() as con:
        q = "SELECT substr(token_hash,1,10) AS hash, site, expires_at, uses, max_uses, revoked, note FROM enroll_tokens"
        rows = con.execute(q + (" WHERE site=?" if a.site else "") + " ORDER BY created_at DESC",
                           (a.site,) if a.site else ()).fetchall()
    table(rows, ["hash", "site", "expires_at", "uses", "max_uses", "revoked", "note"])


def token_revoke(a, api):
    tok = a.token
    with db() as con:
        if tok.startswith("pe_"):
            n = con.execute("UPDATE enroll_tokens SET revoked=1 WHERE token_hash=?", (pu.sha(tok),)).rowcount
        else:
            n = con.execute("UPDATE enroll_tokens SET revoked=1 WHERE token_hash LIKE ?", (tok + "%",)).rowcount
    audit("token-revoke", token=tok[:10], count=n)
    print(f"revoked {n} token(s)")


# ------------------------------------------------------------------ devices
def device_list(a, api):
    q = "SELECT device_id, site, hostname, platform, version, enrolled_at, last_seen_at, revoked_at FROM devices"
    w, args = [], []
    if a.site:
        w.append("site=?")
        args.append(a.site)
    if not a.all:
        w.append("revoked_at IS NULL")
    with db() as con:
        rows = con.execute(q + (" WHERE " + " AND ".join(w) if w else "") + " ORDER BY site, hostname", args).fetchall()
    table(rows, ["device_id", "site", "hostname", "platform", "version", "enrolled_at", "last_seen_at", "revoked_at"])


def device_revoke(a, api):
    with db() as con:
        d = con.execute("SELECT ab_row_id FROM devices WHERE device_id=?", (a.device_id,)).fetchone()
        if not d:
            die("no such device")
        con.execute("UPDATE devices SET revoked_at=?, revoked_by=? WHERE device_id=?",
                    (pu.iso(), a.by or os.environ.get("PANDA_OPERATOR", "admin"), a.device_id))
        con.execute("DELETE FROM intents WHERE device_id=?", (a.device_id,))
    try:
        api.delete_device(d[0])
    except Exception as e:
        print(f"warning: address book entry not removed ({e}); remove it in the admin UI")
    audit("device-revoke", device_id=a.device_id, by=a.by)
    print(f"device {a.device_id} revoked: every new connection is refused from now on. "
          "Sessions already open stay up until closed — disconnect them from the device list in the admin UI if needed.")


def device_unrevoke(a, api):
    with db() as con:
        n = con.execute("UPDATE devices SET revoked_at=NULL, revoked_by=NULL WHERE device_id=?", (a.device_id,)).rowcount
    if not n:
        die("no such device")
    audit("device-unrevoke", device_id=a.device_id)
    print("un-revoked. Re-enroll the device (reinstall with a fresh token) to restore its address book entry.")


def device_forget(a, api):
    with db() as con:
        d = con.execute("SELECT ab_row_id FROM devices WHERE device_id=?", (a.device_id,)).fetchone()
        if not d:
            die("no such device")
        con.execute("DELETE FROM intents WHERE device_id=?", (a.device_id,))
        con.execute("DELETE FROM devices WHERE device_id=?", (a.device_id,))
    try:
        api.delete_device(d[0])
    except Exception as e:
        print(f"warning: address book entry not removed ({e}); remove it in the admin UI")
    audit("device-forget", device_id=a.device_id)
    print(f"device {a.device_id} forgotten: any machine with a valid token for its site may enroll this ID now.")


# ------------------------------------------------------------------ lockouts
def _guard():
    import panda_guard
    return panda_guard.Guard(lambda: db(), lambda r: audit(
        "guard-" + str(r.get("action", "")), **{k: v for k, v in r.items() if k != "action"}))


def lock_list(a, api):
    import time as _t
    rows = [{"kind": r[0], "key": r[1], "minutes_left": int((r[2] - _t.time()) // 60) + 1, "reason": r[3]}
            for r in _guard().list_locks()]
    table(rows, ["kind", "key", "minutes_left", "reason"])


def lock_clear(a, api):
    if a.user:
        kind, key = "login-user", a.user.lower()
    elif a.admin_user:
        kind, key = "login-user", "admin:" + a.admin_user.lower()
    else:
        kind, key = None, a.ip
    g = _guard()
    n = g.clear(kind, key) if kind else sum(g.clear(k, key) for k in ("login-ip", "enroll-ip", "rmm-ip"))
    audit("lock-clear", kind=kind or "ip", key=key, cleared=n)
    print(f"cleared {n} lock(s) for {key}")


# ------------------------------------------------------------------ technicians
def _set_user_status(api, username, status):
    r = api.ro().execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    if not r:
        die(f"no rustdesk-api user {username}")
    u = api._admin(f"/api/admin/user/detail/{r[0]}", None, "GET")
    form = {k: u.get(k) for k in ("id", "username", "email", "nickname", "avatar", "group_id", "is_admin", "remark")}
    form["status"] = status
    api._admin("/api/admin/user/update", form)
    return r[0]


def tech_revoke(a, api):
    uid = _set_user_status(api, a.username, 2)
    toks = api.ro().execute("SELECT id FROM user_tokens WHERE user_id=?", (uid,)).fetchall()
    if toks:
        api._admin("/api/admin/user_token/batchDelete", {"ids": [t[0] for t in toks]})
    with db() as con:
        con.execute("DELETE FROM intents WHERE tech_user=?", (a.username,))
    audit("tech-revoke", username=a.username, tokens=len(toks))
    print(f"{a.username}: disabled, {len(toks)} login token(s) deleted. Unattended connects are refused immediately.\n"
          "Also: rotate passwords of devices this technician may have copied (reinstall/re-enroll), "
          "and remove their Technician app from their computer.")


def group_add(a, api):
    r = api.ro().execute("SELECT id FROM groups WHERE name=?", (a.name,)).fetchone()
    if r:
        print(f"group {a.name} already exists (id {r[0]})")
        return
    api._admin("/api/admin/group/create", {"name": a.name, "type": 2 if a.shared else 1})
    r = api.ro().execute("SELECT id FROM groups WHERE name=?", (a.name,)).fetchone()
    if not r:
        die(f"rustdesk-api did not create group {a.name}")
    audit("group-add", group=a.name, shared=a.shared)
    print(f"group {a.name} created (id {r[0]})")


def tech_add(a, api):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,31}", a.username):
        die("username: 2-32 letters, digits, . _ -")
    pw = sys.stdin.read().rstrip("\n") if not sys.stdin.isatty() else ""
    if len(pw) < 12:
        die("pipe a password of at least 12 characters on stdin (it is never printed)")
    con = api.ro()
    g = con.execute("SELECT id FROM groups WHERE name=?", (a.group,)).fetchone()
    if not g:
        die(f"no group {a.group} (panda-admin group add {a.group})")
    if con.execute("SELECT id FROM users WHERE username=?", (a.username,)).fetchone():
        die(f"user {a.username} already exists (change its password in the admin UI)")
    api._admin("/api/admin/user/create", {"username": a.username, "nickname": a.nickname or a.username,
                                          "email": a.email or "", "group_id": g[0], "is_admin": False, "status": 1,
                                          "remark": "temporary password set by panda-admin: change at first sign-in"})
    r = api.ro().execute("SELECT id FROM users WHERE username=?", (a.username,)).fetchone()
    if not r:
        die(f"rustdesk-api did not create {a.username}")
    api._admin("/api/admin/user/changePwd", {"id": r[0], "password": pw})
    audit("tech-add", username=a.username, group=a.group)
    print(f"{a.username} created in {a.group} (id {r[0]}). The password is TEMPORARY: rustdesk-api cannot force a change, "
          "so ask them to change it after the first sign-in (admin UI or Technician app).")


def tech_list(a, api):
    q = ("SELECT u.username, COALESCE(g.name,''), u.is_admin, u.status, u.remark FROM users u "
         "LEFT JOIN groups g ON g.id=u.group_id ORDER BY u.username")
    for name, grp, adm, st, rem in api.ro().execute(q):
        print(f"{name:20} {grp:16} {'admin' if adm else 'tech':6} {'enabled' if st == 1 else 'DISABLED':8} {rem or ''}")


def tech_enable(a, api):
    _set_user_status(api, a.username, 1)
    audit("tech-enable", username=a.username)
    print(f"{a.username}: enabled")


def bootstrap(a, api):
    """Create the 'panda-svc' rustdesk-api admin account the service uses (run with admin creds)."""
    target_user = os.environ.get("PANDA_SVC_TARGET_USER", "panda-svc")
    target_pw = os.environ.get("PANDA_SVC_TARGET_PASSWORD", "")
    if len(target_pw) < 16:
        die("PANDA_SVC_TARGET_PASSWORD missing/short")
    con = api.ro()
    r = con.execute("SELECT id FROM users WHERE username=?", (target_user,)).fetchone()
    if not r:
        gid = con.execute("SELECT id FROM groups ORDER BY id LIMIT 1").fetchone()[0]
        api._admin("/api/admin/user/create", {"username": target_user, "nickname": "Panda Remote service",
                                              "group_id": gid, "is_admin": True, "status": 1,
                                              "remark": "used by panda-audit for enrollment; do not delete"})
        r = api.ro().execute("SELECT id FROM users WHERE username=?", (target_user,)).fetchone()
    api._admin("/api/admin/user/changePwd", {"id": r[0], "password": target_pw})
    print(f"{target_user} ready (id {r[0]})")


def main():
    p = argparse.ArgumentParser(prog="panda-admin", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="area", required=True)

    s = sub.add_parser("site").add_subparsers(dest="cmd", required=True)
    x = s.add_parser("add")
    x.add_argument("name")
    x.add_argument("--type", required=True)
    x.add_argument("--display")
    x.add_argument("--allow-silent", action="store_true")
    x.add_argument("--authorized-by")
    x.add_argument("--no-banner", action="store_true")
    x.add_argument("--no-notify", action="store_true")
    x.add_argument("--notify-url")
    x.set_defaults(fn=site_add)
    x = s.add_parser("set")
    x.add_argument("name")
    g = x.add_mutually_exclusive_group()
    g.add_argument("--consent", action="store_true")
    g.add_argument("--allow-silent", action="store_true")
    x.add_argument("--authorized-by")
    g = x.add_mutually_exclusive_group()
    g.add_argument("--banner", action="store_true")
    g.add_argument("--no-banner", action="store_true")
    g = x.add_mutually_exclusive_group()
    g.add_argument("--notify", action="store_true")
    g.add_argument("--no-notify", action="store_true")
    x.add_argument("--notify-url")
    g = x.add_mutually_exclusive_group()
    g.add_argument("--disable", action="store_true")
    g.add_argument("--enable", action="store_true")
    x.set_defaults(fn=site_set)
    s.add_parser("list").set_defaults(fn=site_list)
    for name, fn in (("grant", site_grant), ("revoke-grant", site_revoke_grant)):
        x = s.add_parser(name)
        x.add_argument("name")
        g = x.add_mutually_exclusive_group(required=True)
        g.add_argument("--user")
        g.add_argument("--group")
        x.set_defaults(fn=fn)

    t = sub.add_parser("token").add_subparsers(dest="cmd", required=True)
    x = t.add_parser("create")
    x.add_argument("site")
    x.add_argument("--days", type=int, default=14)
    x.add_argument("--uses", type=int, default=250)
    x.add_argument("--note")
    x.set_defaults(fn=token_create)
    x = t.add_parser("list")
    x.add_argument("site", nargs="?")
    x.set_defaults(fn=token_list)
    x = t.add_parser("revoke")
    x.add_argument("token", help="full token or the hash prefix from 'token list'")
    x.set_defaults(fn=token_revoke)

    d = sub.add_parser("device").add_subparsers(dest="cmd", required=True)
    x = d.add_parser("list")
    x.add_argument("--site")
    x.add_argument("--all", action="store_true")
    x.set_defaults(fn=device_list)
    x = d.add_parser("revoke")
    x.add_argument("device_id")
    x.add_argument("--by")
    x.set_defaults(fn=device_revoke)
    x = d.add_parser("unrevoke")
    x.add_argument("device_id")
    x.set_defaults(fn=device_unrevoke)
    x = d.add_parser("forget")
    x.add_argument("device_id")
    x.set_defaults(fn=device_forget)

    gr = sub.add_parser("group").add_subparsers(dest="cmd", required=True)
    x = gr.add_parser("add")
    x.add_argument("name")
    x.add_argument("--shared", action="store_true", help="rustdesk-api share group (members see each other's devices)")
    x.set_defaults(fn=group_add)

    h = sub.add_parser("tech").add_subparsers(dest="cmd", required=True)
    x = h.add_parser("add")
    x.add_argument("username")
    x.add_argument("--group", required=True)
    x.add_argument("--nickname")
    x.add_argument("--email")
    x.set_defaults(fn=tech_add)
    h.add_parser("list").set_defaults(fn=tech_list)
    for name, fn in (("revoke", tech_revoke), ("enable", tech_enable)):
        x = h.add_parser(name)
        x.add_argument("username")
        x.set_defaults(fn=fn)

    lk = sub.add_parser("lock").add_subparsers(dest="cmd", required=True)
    lk.add_parser("list").set_defaults(fn=lock_list)
    x = lk.add_parser("clear")
    g = x.add_mutually_exclusive_group(required=True)
    g.add_argument("--user")
    g.add_argument("--admin-user")
    g.add_argument("--ip")
    x.set_defaults(fn=lock_clear)

    sub.add_parser("bootstrap").set_defaults(fn=bootstrap)

    a = p.parse_args()
    with db() as con:
        pu.init(con)
    a.fn(a, pu.RustdeskApi(UPSTREAM))


if __name__ == "__main__":
    main()
