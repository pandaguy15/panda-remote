#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# The full server-side test suite, as CI runs it (the fix loop requires this to pass):
#   lint (shell + python), unit tests, Caddyfile validation, integration stack tests.
#   server/tests/run-all.sh            everything (~5 min, needs docker)
#   QUICK=1 server/tests/run-all.sh    skip the integration stack
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit 1
fail=0
step() { printf '\n==> %s\n' "$1"; }
step "shellcheck"
docker run --rm -v "$PWD:/mnt:ro" -w /mnt koalaman/shellcheck:stable -S warning \
  server/*.sh server/scripts/*.sh server/tests/*.sh ops/*.sh client/scripts/*.sh || fail=1
step "python compile"
python3 - <<'PY' || fail=1
import glob, os, py_compile, sys, tempfile
out = tempfile.mkdtemp()
files = glob.glob("server/audit/*.py") + glob.glob("server/ops/*.py") + glob.glob("server/tests/*.py") + \
        glob.glob("server/brand/*.py") + glob.glob("client/scripts/*.py") + \
        glob.glob("ops/*.py") + glob.glob("portal/scripts/*.py") + glob.glob("client/installer/*.py") + \
        ["server/ops/panda-ops"]
for f in files:
    try:
        py_compile.compile(f, doraise=True, cfile=os.path.join(out, os.path.basename(f) + ".pyc"))
    except py_compile.PyCompileError as e:
        print(e); sys.exit(1)
print(f"{len(files)} files OK")
PY
step "unit tests"
python3 -m unittest discover -s server/tests -p 'test_*_unit.py' || fail=1
step "branding unit tests (in the panda-brand image)"
server/tests/run-brand-unit.sh || fail=1
step "Caddyfile"
docker run --rm -v "$PWD/server/Caddyfile:/etc/caddy/Caddyfile:ro" -e PANDA_DOMAIN=example.com -e ACME_EMAIL=a@example.com \
  caddy:2.10-alpine caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 && echo OK || { echo "caddy validate failed"; fail=1; }
if [[ -z "${QUICK:-}" ]]; then
  step "integration stack"
  server/tests/integration.sh || fail=1
fi
echo
[[ $fail -eq 0 ]] && echo "run-all: PASS" || echo "run-all: FAIL"
exit $fail
