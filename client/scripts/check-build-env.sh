#!/usr/bin/env bash
# Fail the build early unless the Panda build-time values are present.
# Values come from GitHub secrets in CI, or from client/panda.env locally.
set -euo pipefail
fail=0
for v in PANDA_EDITION PANDA_RENDEZVOUS_SERVER PANDA_RS_PUB_KEY PANDA_API_SERVER; do
  if [[ -z "${!v:-}" ]]; then echo "missing $v" >&2; fail=1; fi
done
case "${PANDA_EDITION:-}" in support|service|technician) ;; *) echo "PANDA_EDITION must be support|service|technician" >&2; fail=1;; esac
if [[ -n "${PANDA_RS_PUB_KEY:-}" ]] && ! [[ "$PANDA_RS_PUB_KEY" =~ ^[A-Za-z0-9+/]{43}=$ ]]; then
  echo "PANDA_RS_PUB_KEY does not look like an ed25519 public key (44 base64 chars)" >&2; fail=1
fi
[[ "${PANDA_API_SERVER:-}" == https://* ]] || { echo "PANDA_API_SERVER must be https://..." >&2; fail=1; }
exit $fail
