"""One HTTP request from inside a probe container (fixed source IP on the stack network).

Reads a JSON spec on stdin: {"method", "url", "body"?, "body_b64"?, "headers"?, "noredirect"?}
Prints {"status": int, "body": str, "headers": {lower-case name: value}}. TLS is not verified (the test stack uses Caddy's
internal CA); "host" sets the Host header / SNI target by connecting to the URL's IP.
"""
import json
import ssl
import sys
import urllib.error
import urllib.request

import base64  # noqa: E402

spec = json.load(sys.stdin)
data = spec.get("body")
if data is not None and not isinstance(data, str):
    data = json.dumps(data)
raw = base64.b64decode(spec["body_b64"]) if spec.get("body_b64") is not None else (data.encode() if data is not None else None)
headers = {"Content-Type": "application/json", **(spec.get("headers") or {})}
req = urllib.request.Request(spec["url"], data=raw, method=spec.get("method", "GET"), headers=headers)
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


handlers = [urllib.request.HTTPSHandler(context=ctx)] + ([NoRedirect()] if spec.get("noredirect") else [])
opener = urllib.request.build_opener(*handlers)
try:
    with opener.open(req, timeout=20) as r:
        out = {"status": r.status, "body": r.read().decode("utf-8", "replace"),
               "headers": {k.lower(): v for k, v in r.headers.items()}}
except urllib.error.HTTPError as e:
    out = {"status": e.code, "body": e.read().decode("utf-8", "replace"),
           "headers": {k.lower(): v for k, v in e.headers.items()}}
except Exception as e:  # connection errors are results too
    out = {"status": 0, "body": f"{type(e).__name__}: {e}"}
print(json.dumps(out))
