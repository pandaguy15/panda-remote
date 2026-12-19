#!/usr/bin/env python3
"""Stand-in Panda Remote API for the Windows MSI smoke test (CI only).

    python fake_api.py --cert cert.pem --key key.pem --log calls.jsonl [--port 443]

Answers /api/panda/enroll with a device token and a policy, /api/panda/unenroll with ok,
anything else with {}. Every call is appended to --log as one JSON line
{path, body} (device passwords are replaced by their length), which smoke-test.ps1
reads to check that the service enrolled exactly once, kept its enrollment across the
upgrade, and unenrolled on uninstall.
"""
import argparse
import json
import secrets
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCK = threading.Lock()


class H(BaseHTTPRequestHandler):
    def _reply(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _log(self, body):
        if isinstance(body, dict) and "password" in body:
            body = {**body, "password": f"<{len(str(body['password']))} chars>"}
        with LOCK, open(self.server.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"method": self.command, "path": self.path, "body": body}) + "\n")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {"_raw": raw[:200].decode("utf-8", "replace")}
        self._log(body)
        if self.path.startswith("/api/panda/enroll"):
            return self._reply(200, {"device_token": "dt_smoke_" + secrets.token_urlsafe(16), "policy": {
                "site": body.get("site", ""), "consent": True, "banner": True, "notify": False}})
        if self.path.startswith("/api/panda/unenroll"):
            return self._reply(200, {"ok": True})
        if self.path.startswith("/api/panda/authorize"):
            return self._reply(200, {"allow": False, "reason": "smoke test"})
        return self._reply(200, {})

    def do_GET(self):
        self._log(None)
        self._reply(200, {})

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cert", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--port", type=int, default=443)
    a = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    srv.log_path = a.log
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(a.cert, a.key)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    open(a.log, "a").close()
    print(f"fake Panda API on https://127.0.0.1:{a.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
