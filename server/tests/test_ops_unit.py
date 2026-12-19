# SPDX-License-Identifier: AGPL-3.0-only
"""Unit tests for the ops tooling (no server needed):
server/ops/panda-ops sanitizing + argument validation, ops/watch.py findings logic.

    python3 -m unittest discover -s server/tests -p 'test_*_unit.py'
"""
import importlib.machinery
import importlib.util
import os
import re
import tempfile
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


OPS = load("panda_ops", os.path.join(REPO, "server/ops/panda-ops"))
OPS.salt = lambda: b"unit-test-salt" * 3
WATCH = load("watch", os.path.join(REPO, "ops/watch.py"))
WATCH.STATE_DIR = tempfile.mkdtemp(prefix="panda-watch-test.")  # never the real ~/.local/state


class Sanitize(unittest.TestCase):
    s = staticmethod(OPS.sanitize)

    def test_public_ipv4_tagged_stably(self):
        a, b = self.s("from 203.0.113.77"), self.s("again 203.0.113.77")
        self.assertNotIn("203.0.113.77", a)
        self.assertEqual(re.search(r"ip#\w+", a).group(0), re.search(r"ip#\w+", b).group(0))

    def test_internal_addresses_kept(self):
        self.assertEqual(self.s("127.0.0.1 172.31.250.10"), "127.0.0.1 172.31.250.10")

    def test_ipv6_tagged_but_not_times(self):
        out = self.s("peer 2001:db8::1 at 00:19:56.231 [::]:21114 ::1")
        self.assertNotIn("2001:db8::1", out)
        self.assertIn("00:19:56.231", out)
        self.assertIn("::1", out)

    def test_secrets_removed(self):
        for line, secret in (("password=hunter2", "hunter2"), ('"token": "abc123"', "abc123"),
                             ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.e30.sig", "eyJhbGci"),
                             ("cookie=sessid", "sessid"), ("otp: 123456", "123456"),
                             ("x AAAAC3NzaC1lZDI1NTE5AAAAIGxyz0123456789abcd y", "AAAAC3Nza")):
            self.assertNotIn(secret, self.s(line), line)

    def test_customer_identifiers_removed(self):
        out = self.s("device 123456789 code 987 654 321 by teacher@school.org")
        for raw in ("123456789", "987 654 321", "teacher@school.org"):
            self.assertNotIn(raw, out)

    def test_versions_and_ports_kept(self):
        self.assertEqual(self.s("rustdesk-server 1.1.16 port 21116"), "rustdesk-server 1.1.16 port 21116")


class OpsArgs(unittest.TestCase):
    def test_ref_validation(self):
        ok = ["v0.7.1", "server-v0.7.1", "main", "fix/hbbs-crash", "0123abcd"]
        bad = ["-rf", "--upload-pack=x", "a;b", "$(id)", "a b", "../x"]
        for r in ok:
            self.assertTrue(OPS.REF_RE.match(r) and ".." not in r, r)
        for r in bad:
            self.assertFalse(OPS.REF_RE.match(r) and ".." not in r, r)

    def test_unit_names_limited(self):
        self.assertTrue(OPS.UNIT_RE.match("panda-remote-backup.service"))
        for u in ("ssh.service", "panda-remote-x.service;id", "../etc", "sshd"):
            self.assertFalse(OPS.UNIT_RE.match(u), u)

    def test_since_validation(self):
        self.assertTrue(OPS.SINCE_RE.match("24h"))
        self.assertFalse(OPS.SINCE_RE.match("24h;id"))

    def test_no_dangerous_commands(self):
        for name in OPS.COMMANDS:
            self.assertNotRegex(name, r"shell|exec|sh$|cat|read|keys|env|delete|rm|ufw-|ssh")

    def test_env_value_allowlist(self):
        OPS.SERVER = tempfile.mkdtemp()
        with open(os.path.join(OPS.SERVER, ".env"), "w") as f:
            f.write("PANDA_DOMAIN=x.example\nPANDA_SVC_ADMIN_PASSWORD=secret\n")
        self.assertEqual(OPS.env_value("PANDA_DOMAIN"), "x.example")
        with self.assertRaises(AssertionError):
            OPS.env_value("PANDA_SVC_ADMIN_PASSWORD")


class Watcher(unittest.TestCase):
    def test_dedupe_keeps_worst_severity_and_counts(self):
        F = WATCH.Findings()
        F.add("medium", "logs", "k", "t", count=2)
        F.add("high", "logs", "k", "t", count=3)
        F.add("low", "logs", "k2", "t2")
        items = F.sorted()
        self.assertEqual(len(items), 2)
        self.assertEqual((items[0]["severity"], items[0]["count"]), ("high", 5))

    def test_escalations_sort_first_within_severity(self):
        F = WATCH.Findings()
        F.add("high", "a", "x", "x")
        F.add("high", "a", "y", "y", escalate=True)
        self.assertEqual(F.sorted()[0]["key"], "y")

    def test_noise_patterns(self):
        self.assertTrue(any(n.search("http: TLS handshake error from x: EOF") for n in WATCH.NOISE))
        self.assertFalse(any(n.search("Traceback (most recent call last)") for n in WATCH.NOISE))

    def test_log_levels(self):
        self.assertEqual(WATCH.log_level('{"level":"warn","msg":"x"}'), "warn")
        self.assertEqual(WATCH.log_level('{"level":"info","msg":"warning: certutil"}'), "info")
        self.assertEqual(WATCH.log_level("[2026-12-19 00:42:09 +00:00] ERROR [src/x.rs:1] boom"), "error")
        self.assertEqual(WATCH.log_level("Traceback (most recent call last):"), "")

    def test_outside_scrub(self):
        out = WATCH.scrub("from 198.51.100.7 to admin@example.org via 127.0.0.1")
        self.assertNotIn("198.51.100.7", out)
        self.assertNotIn("admin@example.org", out)
        self.assertIn("127.0.0.1", out)

    def test_shipped_pending_file_open_entries_escalate(self):
        # Open entries in the shipped file must be reported (and escalated) one by one
        import re
        with open(os.path.join(REPO, "docs", "PENDING-CLIENT-RELEASE.md")) as f:
            body = re.sub(r"^```.*?^```", "", f.read(), flags=re.M | re.S)
        open_entries = [l for l in body.splitlines() if l.startswith("## ") and l != "## Template"
                        and "[released" not in l and "[rejected" not in l]
        F = WATCH.Findings()
        WATCH.pending_client_release(F)
        if open_entries:
            item = F.items["pending-client-release"]
            self.assertTrue(item["escalate"])
            self.assertEqual(len(item["evidence"]), len(open_entries))
        else:
            self.assertNotIn("pending-client-release", F.items)

    def test_released_and_rejected_entries_are_closed(self):
        import re, tempfile
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "docs"))
        with open(os.path.join(d, "docs", "PENDING-CLIENT-RELEASE.md"), "w") as f:
            f.write("## Template\n```\n## YYYY-MM-DD x\n```\n## 2027-01-02 a [released v1.0.1]\n"
                    "## 2027-01-03 b [Rejected]\n## 2027-01-04 c\n")
        old = WATCH.REPO
        WATCH.REPO = d
        try:
            F = WATCH.Findings()
            WATCH.pending_client_release(F)
        finally:
            WATCH.REPO = old
        self.assertEqual(F.items["pending-client-release"]["evidence"], ["2027-01-04 c"])

    def test_key_inside_repo_refused(self):
        os.environ["PANDA_OPS_KEY"] = os.path.join(REPO, "ops", "id_ed25519")
        try:
            with self.assertRaises(SystemExit):
                WATCH.load_conf()
        finally:
            del os.environ["PANDA_OPS_KEY"]

    def test_pending_client_release_detection(self):
        F = WATCH.Findings()
        real = WATCH.REPO
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "docs"))
            with open(os.path.join(d, "docs", "PENDING-CLIENT-RELEASE.md"), "w") as f:
                f.write("# Pending\n\n## Template\n\n```\n## YYYY-MM-DD short title\n```\n\n"
                        "## 2026-12-18 fix copy button [released]\n\n## 2026-12-19 fix consent prompt\n")
            WATCH.REPO = d
            try:
                WATCH.pending_client_release(F)
            finally:
                WATCH.REPO = real
        f = F.items["pending-client-release"]
        self.assertTrue(f["escalate"])
        self.assertEqual(f["evidence"], ["2026-12-19 fix consent prompt"])


if __name__ == "__main__":
    unittest.main()
