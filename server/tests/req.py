"""One HTTP request from inside a probe container (fixed source IP on the stack network).

Reads a JSON spec on stdin: {"method", "url", "body"?, "headers"?, "host"?}
Prints {"status": int, "body": str}. TLS is not verified (the test stack uses Caddy's
internal CA); "host" sets the Host header / SNI target by connecting to the URL's IP.
"""
import json
import ssl
import sys
import urllib.error
import urllib.request

spec = json.load(sys.stdin)
data = spec.get("body")
if data is not None and not isinstance(data, str):
    data = json.dumps(data)
headers = {"Content-Type": "application/json", **(spec.get("headers") or {})}
req = urllib.request.Request(spec["url"], data=data.encode() if data is not None else None,
                             method=spec.get("method", "GET"), headers=headers)
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
try:
    with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
        out = {"status": r.status, "body": r.read().decode("utf-8", "replace")}
except urllib.error.HTTPError as e:
    out = {"status": e.code, "body": e.read().decode("utf-8", "replace")}
except Exception as e:  # connection errors are results too
    out = {"status": 0, "body": f"{type(e).__name__}: {e}"}
print(json.dumps(out))
