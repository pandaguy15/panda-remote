#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Panda Remote ops watcher: check the live server, write a dated report.

    python3 ops/watch.py                    full check, report in docs/ops-reports/
    python3 ops/watch.py --since 6h         look back 6 hours instead of 24
    python3 ops/watch.py --quick            skip downloading the client binaries
    python3 ops/watch.py --no-report        print the findings, write nothing

Runs on YOUR machine (or wherever Claude Code runs). It talks to the server only
as the restricted 'pandaops' SSH user, whose key can run nothing but panda-ops
(fixed, sanitized commands; see docs/ops-watcher.md), plus checks from the outside:
ports, TLS certificate, portal links and download checksums, and a real
rendezvous/relay connection test (server/ops/smoke_connect.py).

Configuration (never in the repo): environment variables, or
~/.config/panda-remote/ops.env with KEY=value lines:
    PANDA_OPS_HOST   server name          (default remote.pandatechs.com)
    PANDA_OPS_KEY    private key path     (default ~/.ssh/panda-ops)
    PANDA_OPS_USER   SSH user             (default pandaops)
    PANDA_OPS_PORT   SSH port             (default 22)
    PANDA_OPS_KNOWN_HOSTS  known_hosts file (default: ssh's own, ~/.ssh/known_hosts)
  Lab/test only (never for the real server):
    PANDA_OPS_RESOLVE=IP       connect to IP while using the host name (like curl --resolve)
    PANDA_OPS_INSECURE_TLS=1   accept a self-signed certificate (TLS_MODE="tls internal")

Exit: 0 all good, 1 findings to fix, 2 ESCALATE (tell Seth), 3 could not reach the server.
Report: docs/ops-reports/YYYY-MM-DD-HHMMZ.md (+ .json for tools). State for trend and
repeat detection: ~/.local/state/panda-remote-watch/state.json.
"""
import argparse
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import os
import re
import shlex
import socket
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS = os.path.join(REPO, "docs", "ops-reports")
STATE_DIR = os.path.expanduser("~/.local/state/panda-remote-watch")
SEV_ORDER = ["critical", "high", "medium", "low", "info"]
SERVICES = ("hbbs", "hbbr", "api", "audit", "brand", "caddy")
TCP_PORTS = (80, 443, 21115, 21116, 21117, 21118, 21119)
# Log lines that are normal internet noise or expected events, not bugs.
NOISE = [
    re.compile(p, re.I) for p in (
        r"http: TLS handshake error", r"tls: (no cipher suite|client offered only unsupported|unknown certificate)",
        r"no certificate matching", r"remote error: tls", r"EOF$", r"connection reset by peer",
        r"broken pipe", r"i/o timeout", r"Handshake failed", r"Relay request .* timeout",
        r"panda_guard: (denied|locked)", r"enroll-denied", r"authorize-denied", r"login-failed",
        r"pandasmoke\d+", r"HTTP/2 skipped because it requires TLS",  # our own smoke test / break-glass listener
    )
]


def log_level(line):
    """Level of a Caddy JSON or RustDesk log line: debug/info/warn/error, or '' if unknown."""
    m = re.match(r'\s*\{.*?"level"\s*:\s*"(\w+)"', line)
    if m:
        return {"warning": "warn"}.get(m.group(1).lower(), m.group(1).lower())
    m = re.search(r"\]\s*(TRACE|DEBUG|INFO|WARN|ERROR)\b", line)
    return m.group(1).lower() if m else ""


# ------------------------------------------------------------------ config
def lab_overrides(c):
    """PANDA_OPS_RESOLVE: send connections for the host name to a fixed IP (lab VMs without DNS)."""
    ip = c.get("PANDA_OPS_RESOLVE")
    if not ip:
        return
    real = socket.getaddrinfo

    def fake(host, *a, **kw):
        return real(ip if host == c["PANDA_OPS_HOST"] else host, *a, **kw)
    socket.getaddrinfo = fake


def tls_context(c):
    ctx = ssl.create_default_context()
    if c.get("PANDA_OPS_INSECURE_TLS") == "1":
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def load_conf():
    c = {"PANDA_OPS_HOST": "remote.pandatechs.com", "PANDA_OPS_KEY": "~/.ssh/panda-ops",
         "PANDA_OPS_USER": "pandaops", "PANDA_OPS_PORT": "22", "PANDA_OPS_RESOLVE": "", "PANDA_OPS_INSECURE_TLS": "",
         "PANDA_OPS_KNOWN_HOSTS": ""}
    p = os.path.expanduser("~/.config/panda-remote/ops.env")
    if os.path.exists(p):
        with open(p) as fh:
            lines = fh.read().splitlines()
        for line in lines:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                c[k.strip()] = v.strip().strip('"')
    for k in list(c):
        c[k] = os.environ.get(k, c[k])
    c["PANDA_OPS_KEY"] = os.path.expanduser(c["PANDA_OPS_KEY"])
    if os.path.abspath(c["PANDA_OPS_KEY"]).startswith(REPO + os.sep):
        sys.exit("watch: the ops private key must not live inside the repository")
    return c


# ------------------------------------------------------------------ local sanitizing (outside evidence)
_SALT = None


def _salt():
    global _SALT
    if _SALT is None:
        os.makedirs(STATE_DIR, exist_ok=True)
        p = os.path.join(STATE_DIR, "salt")
        if not os.path.exists(p):
            with open(p, "wb") as f:
                f.write(os.urandom(32))
            os.chmod(p, 0o600)
        with open(p, "rb") as fh:
            _SALT = fh.read()
    return _SALT


def scrub(text):
    def ip(m):
        try:
            a = ipaddress.ip_address(m.group(0))
        except ValueError:
            return m.group(0)
        if a.is_loopback or a.is_private and str(a).startswith("172.31.250."):
            return m.group(0)
        return "ip#" + hmac.new(_salt(), m.group(0).encode(), hashlib.sha256).hexdigest()[:6]
    text = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", ip, text)
    text = re.sub(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", "<email>", text)
    return text


# ------------------------------------------------------------------ findings
class LabTLS(Exception):
    pass


class Findings:
    def __init__(self):
        self.items = {}

    def add(self, sev, category, key, title, detail="", evidence=None, escalate=False, kind="ops", count=1):
        """kind: bug-server | bug-client | ops | security | integrity | info  (drives the fix loop)."""
        f = self.items.get(key)
        if f:  # de-duplicate: same key = same problem
            f["count"] += count
            if SEV_ORDER.index(sev) < SEV_ORDER.index(f["severity"]):
                f["severity"] = sev
            f["escalate"] = f["escalate"] or escalate
            return f
        f = {"key": key, "severity": sev, "category": category, "title": title, "detail": detail,
             "evidence": evidence, "escalate": escalate, "kind": kind, "count": count}
        self.items[key] = f
        return f

    def sorted(self):
        return sorted(self.items.values(), key=lambda f: (SEV_ORDER.index(f["severity"]), not f["escalate"], f["key"]))


# ------------------------------------------------------------------ remote (pandaops)
class Remote:
    def __init__(self, c):
        self.c = c
        self.dropped = []
        self.base = ["ssh", "-i", c["PANDA_OPS_KEY"], "-p", c["PANDA_OPS_PORT"], "-o", "BatchMode=yes",
                     "-o", "ConnectTimeout=15", "-o", "StrictHostKeyChecking=yes", "-o", "IdentitiesOnly=yes", "-T",
                     # one TCP connection for every check: the server's ufw rate-limits new SSH connections (limit 22/tcp)
                     "-o", "ControlMaster=auto", "-o", f"ControlPath={os.path.join(STATE_DIR, 'cm-%C')}",
                     "-o", "ControlPersist=120"]
        if c.get("PANDA_OPS_KNOWN_HOSTS"):
            self.base += ["-o", f"UserKnownHostsFile={os.path.expanduser(c['PANDA_OPS_KNOWN_HOSTS'])}"]
        if c.get("PANDA_OPS_RESOLVE"):
            self.base += ["-o", f"HostName={c['PANDA_OPS_RESOLVE']}", "-o", f"HostKeyAlias={c['PANDA_OPS_HOST']}"]
        self.base.append(f'{c["PANDA_OPS_USER"]}@{c["PANDA_OPS_HOST"]}')

    def run(self, *args, timeout=300):
        try:
            p = subprocess.run(self.base + [shlex.join(args)], capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return 124, "", f"timeout after {timeout}s"
        if p.returncode == 255 and not p.stdout:  # ssh itself failed, not the command
            self.dropped.append(f"{args[0]}: {scrub(p.stderr.strip())[-200:]}")
        return p.returncode, p.stdout, p.stderr

    def close(self):
        subprocess.run(self.base[:-1] + ["-O", "exit", self.base[-1]], capture_output=True, timeout=20)

    def json(self, *args, timeout=300):
        rc, out, err = self.run(*args, timeout=timeout)
        try:
            return rc, json.loads(out), err
        except ValueError:
            return rc, None, (out + err)[-2000:]


# ------------------------------------------------------------------ checks
def check_remote(r, F, since, ev, state):
    rc, v, err = r.json("version")
    if v is None:
        return False, err
    ev["version"] = v

    rc, st, err = r.json("status")
    if st:
        ev["status"] = st
        prev = state.get("restarts", {})
        cur = {}
        for row in st.get("containers", []):
            s = row["service"]
            cur[s] = row.get("restarts", 0)
            if row.get("state") != "running":
                F.add("critical", "containers", f"container-down:{s}", f"Container {s} is {row.get('state')}",
                      "A stopped service breaks sessions. panda-ops restart/up, then find the cause in its logs.",
                      row, kind="ops")
            elif row.get("health") not in ("-", "healthy"):
                F.add("high", "containers", f"container-unhealthy:{s}", f"Container {s} health is {row.get('health')}", "", row)
            if row.get("oom_killed"):
                F.add("high", "containers", f"oom:{s}", f"Container {s} was OOM-killed", "Needs more RAM or a memory leak fix.", row)
            if s in prev and cur[s] > prev[s]:
                F.add("high", "containers", f"restarts:{s}", f"Container {s} restarted {cur[s] - prev[s]}x since the last check",
                      "Crash loop or crash: look at errors for this service.", row, kind="bug-server")
        state["restarts"] = cur
        h = st.get("host", {})
        for name, d in (h.get("disks") or {}).items():
            if d["used_pct"] >= 90:
                F.add("critical", "host", f"disk:{name}", f"Disk '{name}' {d['used_pct']}% full", "Backups and the audit log stop when full.", d, escalate=True, kind="integrity")
            elif d["used_pct"] >= 80:
                F.add("high", "host", f"disk:{name}", f"Disk '{name}' {d['used_pct']}% full", "", d)
        if h.get("mem_used_pct", 0) >= 90:
            F.add("medium", "host", "mem", f"Memory {h['mem_used_pct']}% used", "", h)
        try:
            if float(h.get("load", ["0"])[1]) > 2 * (h.get("cpus") or 1):
                F.add("medium", "host", "load", f"5-minute load {h['load'][1]} on {h.get('cpus')} CPUs", "", h)
        except (ValueError, IndexError):
            pass
    else:
        F.add("high", "watcher", "status-failed", "panda-ops status failed", "", err[-800:])

    rc, er, err = r.json("errors", "--since", since)
    if er:
        ev["errors"] = er
        for g in er.get("groups", []):
            text = g["pattern"] + " " + g.get("example", "")
            if any(n.search(text) for n in NOISE):
                F.add("info", "logs", f"noise:{g['service']}:{g['pattern'][:80]}", f"{g['service']}: expected/noise ({g['count']}x)",
                      g["example"][:200], None, count=g["count"])
                continue
            crash = re.search(r"(?i)traceback|panicked|panic|fatal|exception|segfault", text)
            level = log_level(g.get("example", ""))
            if not crash and level in ("info", "debug"):
                F.add("info", "logs", f"noise:{g['service']}:{g['pattern'][:80]}", f"{g['service']}: {level} message ({g['count']}x)",
                      g["example"][:200], None, count=g["count"])
                continue
            sev = "high" if crash else ("low" if level == "warn" else "medium")
            F.add(sev, "logs", f"log:{g['service']}:{g['pattern'][:120]}",
                  f"{g['service']}: {'crash/stack trace' if crash else ('warning' if level == 'warn' else 'error')} x{g['count']}",
                  f"`{g['example'][:160]}` (first {g['first']}, last {g['last']})", g,
                  kind="bug-server" if crash else "ops", count=g["count"])

    rc, sec, err = r.json("security", "--since", since)
    if sec:
        ev["security"] = sec
        c = sec.get("counts", {})
        hours = max(1, len(sec.get("hourly", {})))
        lock = c.get("lockout", 0)
        fails = c.get("login-failed", 0) + c.get("login-refused", 0)
        enr = sum(v for k, v in c.items() if k.startswith("enroll-denied"))
        peak = max((sum(v for k, v in hv.items() if k != "login") for hv in sec.get("hourly", {}).values()), default=0)
        if lock >= 5 or peak >= 50:
            F.add("high", "security", "auth-spike", f"Auth attack signs: {lock} lockouts, peak {peak} failures/hour",
                  "Possible password guessing or enrollment-token brute force. Check sources; consider tightening ADMIN_ALLOW_CIDRS.",
                  {"counts": c, "top_failing_sources": sec.get("top_failing_sources")}, escalate=True, kind="security")
        elif lock or fails >= 10:
            F.add("medium", "security", "auth-failures", f"{fails} failed logins, {lock} lockouts in {since}", "", {"counts": c})
        if c.get("enroll-denied-revoked"):
            F.add("high", "security", "revoked-device-active", f"Revoked device(s) still trying to enroll ({c['enroll-denied-revoked']}x)",
                  "A revoked PC is still running the service: uninstall it on site.", {"counts": c}, escalate=True, kind="security")
        if enr and enr != c.get("enroll-denied-revoked"):
            F.add("low", "security", "enroll-denied", f"{enr} denied enrollments in {since}", "Usually expired/used tokens.", {"counts": c})
        ev["security_rate_per_hour"] = round((fails + enr) / hours, 1)

    rc, ses, err = r.json("sessions")
    if ses:
        ev["sessions"] = ses
        if ses.get("unclosed_older_than_12h", 0) > 20:
            F.add("low", "audit", "stale-sessions", f"{ses['unclosed_older_than_12h']} sessions never closed", "Clients that crashed or lost network; audit-prune closes them.", ses)

    rc, au, err = r.json("audit-verify", timeout=600)
    ev["audit_verify"] = au or err[-500:]
    if rc != 255 and (not au or not au.get("ok")):
        F.add("critical", "audit", "audit-chain", "AUDIT LOG CHAIN DOES NOT VERIFY",
              "Possible tampering or corruption of the CJIS/FERPA audit trail. Do not modify anything; escalate.",
              au or err[-500:], escalate=True, kind="integrity")

    rc, bk, err = r.json("backup-status")
    if bk:
        ev["backup"] = bk
        age = bk.get("newest_age_h")
        if bk.get("encrypted_backups", 0) == 0 or age is None:
            F.add("high", "backup", "backup-none", "No encrypted backup on the server", "Losing data/keys would orphan every client.", bk, escalate=True, kind="integrity")
        elif age > 48:
            F.add("critical", "backup", "backup-stale", f"Newest backup is {age} h old", "The daily backup job is failing.", bk, escalate=True, kind="integrity")
        elif age > 30:
            F.add("high", "backup", "backup-late", f"Newest backup is {age} h old", "", bk)
        if (bk.get("last_run") or {}).get("Result") not in (None, "", "success"):
            F.add("high", "backup", "backup-failed", f"Last backup run: {bk['last_run'].get('Result')}", "panda-ops journal panda-remote-backup.service", bk, kind="ops")
        if bk.get("identity_file_still_on_server"):
            F.add("high", "security", "backup-key-on-server", "Backup private key is still on the server",
                  "Anyone who gets the server also gets the backups. Move it offline (SETH-CHECKLIST step 5).", None, escalate=True, kind="security")
        if bk.get("unencrypted_legacy_archives"):
            F.add("medium", "security", "legacy-backups", "Unencrypted legacy backup archives exist", "Delete them once encrypted backups verify.", None)
        if not bk.get("offbox_target_configured"):
            F.add("low", "backup", "no-offbox", "Backups are not copied off the server (BACKUP_RSYNC_TARGET)", "", None)

    rc, out, err = r.run("health", timeout=240)
    ev["health"] = (out + err)[-3000:]
    if rc not in (0, 255):
        fails = [ln.strip() for ln in out.splitlines() if "FAIL" in ln]
        F.add("high", "health", "healthcheck", f"healthcheck FAILED ({len(fails)} item(s))", "; ".join(fails)[:500], fails, kind="ops")

    rc, out, err = r.run("smoke", timeout=180)
    ev["smoke_inside"] = (out + err)[-1500:]
    if rc not in (0, 255):
        F.add("critical", "connect", "smoke-inside", "Connection smoke test FAILS on the server", "Customers cannot connect.", (out + err)[-800:], kind="bug-server")

    rc, dl, err = r.run("deploy-log", "30")
    recs = []
    for line in dl.splitlines():
        try:
            recs.append(json.loads(line))
        except ValueError:
            pass
    ev["deploy_log_tail"] = recs[-10:]
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=24)).isoformat()
    recent = [x for x in recs if x.get("at", "") >= cutoff]
    if any(x.get("result") == "rollback-failed" for x in recent):
        F.add("critical", "deploy", "rollback-failed", "A ROLLBACK FAILED in the last 24 h", "The stack may be on an unknown version.",
              [x for x in recent if x.get("result") == "rollback-failed"], escalate=True, kind="integrity")
    rb = [x for x in recent if x.get("result") == "rolled-back" and x.get("action") == "deploy"]
    if len(rb) >= 2:
        F.add("high", "deploy", "repeated-rollbacks", f"{len(rb)} deploys rolled back in 24 h", "Stop deploying; the fix loop is failing.", rb, escalate=True)

    rc, cert, err = r.json("cert")
    if cert:
        ev["cert_inside"] = cert
    return True, ""


def check_outside(c, F, ev, quick, pubkey):
    host = c["PANDA_OPS_HOST"]
    reach = {}
    for p in TCP_PORTS:
        try:
            with socket.create_connection((host, p), timeout=6):
                reach[p] = "open"
        except OSError as e:
            reach[p] = type(e).__name__
    ev["tcp_from_outside"] = reach
    for p, s in reach.items():
        if s != "open":
            F.add("critical", "network", f"port:{p}", f"tcp/{p} NOT reachable from outside ({s})",
                  "Firewall/cloud security group or the service is down.", reach)

    # TLS certificate
    try:
        ctx = tls_context(c)
        if ctx.verify_mode == ssl.CERT_NONE:
            raise LabTLS()
        with socket.create_connection((host, 443), timeout=10) as s, ctx.wrap_socket(s, server_hostname=host) as t:
            cert = t.getpeercert()
        end = dt.datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=dt.timezone.utc)
        days = (end - dt.datetime.now(dt.timezone.utc)).days
        issuer = dict(x[0] for x in cert.get("issuer", ()))
        ev["tls"] = {"days_left": days, "issuer": issuer.get("organizationName") or issuer.get("commonName")}
        if days < 7:
            F.add("critical", "tls", "cert-expiry", f"TLS certificate expires in {days} days", "Caddy renewal is failing: check caddy logs (ACME).", ev["tls"], escalate=True, kind="ops")
        elif days < 20:
            F.add("high", "tls", "cert-expiry", f"TLS certificate expires in {days} days", "Caddy renews at 30 days left; it is late.", ev["tls"])
    except LabTLS:
        ev["tls"] = "not verified (PANDA_OPS_INSECURE_TLS=1, lab)"
    except (OSError, ssl.SSLError, ValueError, KeyError) as e:
        F.add("critical", "tls", "tls-error", f"HTTPS/TLS check failed: {type(e).__name__}", scrub(str(e))[:300], None)

    # portal + downloads
    base = f"https://{host}"

    def get(path, limit=None):
        req = urllib.request.Request(base + path, headers={"User-Agent": "panda-remote-watch", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=60, context=tls_context(c)) as resp:
            if limit is None:
                return resp.status, resp.read()
            h, n = hashlib.sha256(), 0
            for chunk in iter(lambda: resp.read(1 << 20), b""):
                h.update(chunk)
                n += len(chunk)
            return resp.status, (h.hexdigest(), n)

    try:
        st, page = get("/")
        page = page.decode("utf-8", "replace")
        links = sorted(set(re.findall(r'href="(/downloads/[^"#?]+)"', page)))
        ev["portal"] = {"status": st, "links": links}
        if re.search(r"<script[^>]+src=\"https?://", page):
            F.add("high", "portal", "third-party-script", "Portal page loads a third-party script", "The portal must stay tracker-free.", None, kind="bug-server")
    except (urllib.error.URLError, OSError) as e:
        F.add("critical", "portal", "portal-down", f"Portal not reachable: {scrub(str(e))[:200]}", "", None)
        return
    try:
        _, man = get("/downloads/manifest.json")
        man = json.loads(man)
        _, sums = get("/downloads/SHA256SUMS.txt")
        sums = dict(reversed(ln.split(None, 1)) for ln in sums.decode().splitlines() if ln.strip())
        sums = {k.lstrip("*").strip(): v for k, v in sums.items()}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            F.add("medium", "portal", "no-release", "No client release published on the portal yet",
                  "Expected before the first v* tag; afterwards the download button is broken.", None)
        else:
            F.add("high", "portal", "manifest", f"Download manifest/checksums: HTTP {e.code}", "", None)
        return
    except (urllib.error.URLError, OSError, ValueError) as e:
        F.add("high", "portal", "manifest", f"Download manifest/checksums unavailable: {scrub(str(e))[:200]}", "", None)
        return
    files = {f["name"]: f for f in man.get("files", [])}
    ev["manifest"] = {"version": man.get("version"), "files": [{k: f.get(k) for k in ("name", "size", "sha256")} for f in files.values()]}
    for name, f in files.items():
        if sums.get(name) and sums[name] != f.get("sha256"):
            F.add("critical", "portal", f"sum-mismatch:{name}", f"manifest.json and SHA256SUMS.txt disagree for {name}", "", None, escalate=True, kind="integrity")
    for link in links:
        name = link.rsplit("/", 1)[1]
        if name in ("SHA256SUMS.txt", "manifest.json"):
            continue
        if name not in files:
            sev = "high" if name.endswith(".exe") else "low"  # mac/linux may legitimately be "coming soon"
            F.add(sev, "portal", f"missing:{name}", f"Portal links {name} but it is not in the manifest", "", None)
            continue
        if quick:
            continue
        try:
            st, (digest, size) = get(link, limit=True)
        except (urllib.error.URLError, OSError) as e:
            F.add("critical", "portal", f"download:{name}", f"Download {name} fails: {scrub(str(e))[:200]}", "", None)
            continue
        if digest != files[name].get("sha256") or size != files[name].get("size"):
            F.add("critical", "portal", f"download-mismatch:{name}",
                  f"Downloaded {name} does NOT match its published SHA-256",
                  "Possible tampering or a broken upload. Take the portal back (rollback.sh portal) and escalate.",
                  {"expected": files[name].get("sha256"), "got": digest, "size": size}, escalate=True, kind="integrity")
        else:
            ev.setdefault("downloads_verified", []).append(name)

    # real rendezvous + relay test from the outside
    if pubkey:
        with tempfile.TemporaryDirectory() as td:
            kf = os.path.join(td, "key.pub")
            with open(kf, "w") as fh:
                fh.write(pubkey)
            state = os.path.join(STATE_DIR, "smoke-peer.json")
            p = subprocess.run([sys.executable, os.path.join(REPO, "server/ops/smoke_connect.py"), "--host", c.get("PANDA_OPS_RESOLVE") or host,
                                "--key-file", kf, "--state", state], capture_output=True, text=True, timeout=120)
            ev["smoke_outside"] = scrub(p.stdout + p.stderr)[-1500:]
            if p.returncode != 0:
                F.add("critical", "connect", "smoke-outside", "Connection test from the internet FAILS",
                      "Rendezvous/relay unreachable or misbehaving from outside (inside test may still pass: firewall?).",
                      ev["smoke_outside"][-600:])


def pending_client_release(F):
    p = os.path.join(REPO, "docs", "PENDING-CLIENT-RELEASE.md")
    if not os.path.exists(p):
        return
    with open(p) as fh:
        body = fh.read()
    body = re.sub(r"^```.*?^```", "", body, flags=re.M | re.S)  # the template's example heading is not an entry
    entries = re.findall(r"^## (?!Template)(.+)$", body, re.M)
    # marked "[released vX.Y.Z]" or "[rejected]" once Seth decides (see the top of the file)
    open_entries = [e for e in entries if not re.search(r"\[(released|rejected)\b", e, re.I)]
    if open_entries:
        F.add("medium", "release", "pending-client-release", f"{len(open_entries)} client change(s) waiting for Seth's approval",
              "See docs/PENDING-CLIENT-RELEASE.md.", open_entries, escalate=True, kind="info")


# ------------------------------------------------------------------ report
def write_report(F, ev, c, since, started, status, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    stamp = started.strftime("%Y-%m-%d-%H%MZ")
    md, js = os.path.join(out_dir, stamp + ".md"), os.path.join(out_dir, stamp + ".json")
    items = F.sorted()
    esc = [f for f in items if f["escalate"]]
    real = [f for f in items if f["severity"] != "info"]
    L = [f"# Panda Remote ops report {started.strftime('%Y-%m-%d %H:%M')} UTC", "",
         f"**Result: {status}**  ·  server `{c['PANDA_OPS_HOST']}`  ·  window {since}  ·  "
         f"version `{(ev.get('version') or {}).get('repo', '?')}`", ""]
    if esc:
        L += ["## Escalations (tell Seth)", ""]
        L += [f"- **{f['title']}**. {f['detail']}" for f in esc] + [""]
    L += ["## Findings", ""]
    if not real:
        L += ["No problems found.", ""]
    else:
        L += ["| Severity | Area | Finding | Count | Class |", "|---|---|---|---|---|"]
        for f in real:
            L.append(f"| {f['severity']} | {f['category']} | {f['title'].replace('|', '/')} | {f['count']} | {f['kind']} |")
        L.append("")
    L += ["## Conclusions", ""]
    if not real:
        L.append("- Stack healthy: containers up, connection test passes, audit chain verifies, backups current.")
    for f in real:
        if f["severity"] == "low" and f["kind"] == "ops":
            L.append(f"- **{f['title']}**: {f['detail'] or ''} → noted; no action unless it grows.")
            continue
        what = {"bug-server": "server-side bug: reproduce locally, failing test, fix/ branch, deploy after tests pass",
                "bug-client": "client-side bug: fix and test, then docs/PENDING-CLIENT-RELEASE.md (no release)",
                "security": "security: escalate, no automatic change", "integrity": "data integrity: escalate, no automatic change",
                "ops": "operational: fix with panda-ops (restart/up) or a config change, then re-check",
                "info": "information"}[f["kind"]]
        L.append(f"- **{f['title']}**: {f['detail'] or ''} → {what}.")
    noise = [f for f in items if f["severity"] == "info"]
    if noise:
        L += ["", f"Ignored as expected noise: {', '.join(f['title'] for f in noise)}."]
    L += ["", "## Evidence (sanitized: IPs and device IDs are keyed tags, no secrets or customer data)", "",
          "```json", json.dumps(ev, indent=1, default=str)[:60000], "```", ""]
    with open(md, "w") as fh:
        fh.write("\n".join(L))
    with open(js, "w") as fh:
        json.dump({"started": started.isoformat(), "status": status, "host": c["PANDA_OPS_HOST"], "since": since,
                   "findings": items, "evidence": ev}, fh, indent=1, default=str)
    return md


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default="24h")
    ap.add_argument("--quick", action="store_true", help="do not download client binaries")
    ap.add_argument("--no-report", action="store_true")
    ap.add_argument("--out", default=REPORTS)
    a = ap.parse_args()
    if not re.fullmatch(r"\d{1,4}[mhd]", a.since):
        ap.error("--since like 30m, 24h, 7d")
    c = load_conf()
    lab_overrides(c)
    started = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    os.makedirs(STATE_DIR, exist_ok=True)
    sp = os.path.join(STATE_DIR, "state.json")
    state = {}
    if os.path.exists(sp):
        with open(sp) as fh:
            state = json.load(fh)
    F, ev = Findings(), {}
    if not os.path.exists(c["PANDA_OPS_KEY"]):
        sys.exit(f"watch: no ops key at {c['PANDA_OPS_KEY']} (see docs/ops-watcher.md)")
    r = Remote(c)
    ok, err = check_remote(r, F, a.since, ev, state)
    if not ok:
        F.add("critical", "watcher", "ssh", "Cannot run panda-ops over SSH", "Server down, network, or key/from= restriction.",
              scrub(err)[-600:], escalate=False)
    rc, pk, _ = r.run("pubkey") if ok else (1, "", "")
    if r.dropped:
        F.add("high", "watcher", "ssh-drop", f"SSH connection failed during {len(r.dropped)} check(s)",
              "Results for those checks are missing (network, fail2ban/ufw rate limit, or server overload).", r.dropped)
    r.close()
    check_outside(c, F, ev, a.quick, pk.strip() if rc == 0 else "")
    pending_client_release(F)

    # repeated failures: same problem in 3+ consecutive runs -> escalate
    hist = state.get("history", {})
    keys = {f["key"] for f in F.sorted() if f["severity"] in ("critical", "high")}
    for k in keys:
        hist[k] = hist.get(k, 0) + 1
        if hist[k] >= 3:
            f = F.items[k]
            f["escalate"] = True
            f["detail"] = (f["detail"] + f" Seen in {hist[k]} consecutive checks.").strip()
    state["history"] = {k: v for k, v in hist.items() if k in keys}
    state["last_run"] = started.isoformat()
    with open(sp, "w") as fh:
        json.dump(state, fh)

    items = F.sorted()
    if not ok:
        status, code = "UNREACHABLE", 3
    elif any(f["escalate"] for f in items):
        status, code = "ESCALATE", 2
    elif any(f["severity"] in ("critical", "high", "medium") for f in items):
        status, code = "ATTENTION", 1
    else:
        status, code = "OK", 0
    for f in items:
        if f["severity"] != "info":
            print(f"{f['severity']:8} {'ESC ' if f['escalate'] else '    '}{f['category']:9} {f['title']}")
    if not a.no_report:
        print("report:", os.path.relpath(write_report(F, ev, c, a.since, started, status, a.out), os.getcwd()))
    print("result:", status)
    sys.exit(code)


if __name__ == "__main__":
    main()
