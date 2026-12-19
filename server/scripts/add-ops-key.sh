#!/usr/bin/env bash
# Authorize the ops watcher's SSH key for the 'pandaops' user.
#
#   sudo server/scripts/add-ops-key.sh "ssh-ed25519 AAAA... panda-ops@seth-laptop" [--from "203.0.113.10/32"]
#   sudo server/scripts/add-ops-key.sh --list
#   sudo server/scripts/add-ops-key.sh --remove <fingerprint-or-comment>
#
# The key gets a forced command: whatever the client asks for is handed to
# /usr/local/sbin/panda-ops (fixed, sanitized subcommands; see docs/ops-watcher.md).
# No shell, no port/agent/X11 forwarding, no pty. --from (default OPS_ALLOW_CIDRS in
# server/.env, else ADMIN_ALLOW_CIDRS) limits where the key may log in from.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
cd "$(dirname "${BASH_SOURCE[0]}")/.."
OPS_USER="${OPS_USER:-pandaops}"
id "$OPS_USER" >/dev/null 2>&1 || { echo "user $OPS_USER missing: run server/install.sh first" >&2; exit 1; }
AK="$(getent passwd "$OPS_USER" | cut -d: -f6)/.ssh/authorized_keys"
envv() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -n1 | tr -d '"'; }

case "${1:-}" in
  --list)
    [[ -s "$AK" ]] || { echo "no ops keys"; exit 0; }
    while read -r line; do [[ -n "$line" ]] && ssh-keygen -lf <(sed 's/^.*\(ssh-\|ecdsa-\|sk-\)/\1/' <<<"$line") 2>/dev/null; done <"$AK"
    exit 0;;
  --remove)
    [[ -n "${2:-}" ]] || { echo "--remove needs a fingerprint or comment" >&2; exit 1; }
    tmp="$(mktemp)"
    while read -r line; do
      fp="$(ssh-keygen -lf <(sed 's/^.*\(ssh-\|ecdsa-\|sk-\)/\1/' <<<"$line") 2>/dev/null || true)"
      [[ "$fp" == *"$2"* || "$line" == *" $2" ]] && { echo "removed: $fp"; continue; }
      printf '%s\n' "$line"
    done <"$AK" >"$tmp"
    install -m 600 -o "$OPS_USER" -g "$OPS_USER" "$tmp" "$AK"; rm -f "$tmp"
    exit 0;;
  ""|-*) sed -n '2,13p' "$0"; exit 1;;
esac

KEY="$1"; shift
FROM=""
[[ "${1:-}" == "--from" ]] && FROM="${2:-}"
[[ -n "$FROM" ]] || FROM="$(envv OPS_ALLOW_CIDRS)"
[[ -n "$FROM" ]] || { FROM="$(envv ADMIN_ALLOW_CIDRS)"; [[ "${FROM,,}" == none ]] && FROM=""; }
[[ "${FROM,,}" == any ]] && FROM=""
[[ "$KEY" =~ ^(ssh-ed25519|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh.com|ssh-rsa)\ [A-Za-z0-9+/=]+(\ .*)?$ ]] ||
  { echo "that does not look like an SSH public key (one line, e.g. ssh-ed25519 AAAA... comment)" >&2; exit 1; }
ssh-keygen -lf <(echo "$KEY") >/dev/null 2>&1 || { echo "invalid public key" >&2; exit 1; }
opts='restrict,command="/usr/local/sbin/panda-ops"'
if [[ -n "$FROM" ]]; then
  from="$(tr ' ' ',' <<<"$FROM" | tr -s ',')"
  [[ "$from" =~ ^[0-9A-Fa-f.:/,]+$ ]] || { echo "--from must be IPs/CIDRs" >&2; exit 1; }
  opts+=",from=\"$from\""
fi
body="$(awk '{print $1" "$2}' <<<"$KEY")"
if grep -qF "$body" "$AK" 2>/dev/null; then
  grep -vF "$body" "$AK" >"$AK.tmp" || true; mv "$AK.tmp" "$AK"
fi
echo "$opts $KEY" >>"$AK"
chown "$OPS_USER:$OPS_USER" "$AK"; chmod 600 "$AK"
echo "authorized for $OPS_USER: $(ssh-keygen -lf <(echo "$KEY"))"
[[ -n "$FROM" ]] && echo "  only from: $FROM" || echo "  WARNING: from anywhere (set --from or OPS_ALLOW_CIDRS to restrict)"
echo "  test from your machine:  ssh -i ~/.ssh/panda-ops pandaops@$(envv PANDA_DOMAIN) status"
