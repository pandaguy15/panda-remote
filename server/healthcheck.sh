#!/usr/bin/env bash
# Panda Remote server healthcheck. Exit 0 = healthy, 1 = at least one check failed.
#
#   ./healthcheck.sh            human-readable
#   ./healthcheck.sh --quiet    only print failures (used by the systemd timer)
#
# Checks: containers up, rendezvous/relay ports listening, key pair present and
# matching what hbbs serves, portal + API reachable over HTTPS, certificate
# lifetime, admin allowlist, encrypted backups, kept releases, disk space.
set -uo pipefail

SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SERVER_DIR" || exit 1
QUIET=0; [[ "${1:-}" == "--quiet" ]] && QUIET=1
if [[ -f .env ]]; then set -a; . ./.env; set +a; fi
DOMAIN="${PANDA_DOMAIN:-remote.pandatechs.com}"
FAIL=0

ok()   { [[ $QUIET -eq 1 ]] || printf '  \033[32mOK\033[0m    %s\n' "$*"; }
bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$*"; FAIL=1; }
note() { [[ $QUIET -eq 1 ]] || printf '  \033[33mWARN\033[0m  %s\n' "$*"; }

[[ $QUIET -eq 1 ]] || echo "Panda Remote healthcheck — $DOMAIN — $(date -Is)"

# 1. containers
for svc in hbbs hbbr api audit brand caddy; do
  state="$(docker compose ps --format '{{.State}}' "$svc" 2>/dev/null | head -n1)"
  if [[ "$state" == "running" ]]; then ok "container $svc running"; else bad "container $svc is '${state:-missing}'"; fi
done

# 2. listening ports (host namespace)
tcp_listening() { [[ -n "$(ss -Hltn "sport = :$1")" ]]; }
udp_listening() { [[ -n "$(ss -Hlun "sport = :$1")" ]]; }
for p in 21115 21116 21117 21118 21119 443; do
  if tcp_listening "$p"; then ok "tcp/$p listening"; else bad "tcp/$p not listening"; fi
done
if udp_listening 21116; then ok "udp/21116 listening"; else bad "udp/21116 not listening"; fi

# 3. rendezvous answers TCP
if timeout 3 bash -c "</dev/tcp/127.0.0.1/21116" 2>/dev/null; then ok "hbbs accepts TCP on 21116"; else bad "hbbs not accepting TCP on 21116"; fi
if timeout 3 bash -c "</dev/tcp/127.0.0.1/21117" 2>/dev/null; then ok "hbbr accepts TCP on 21117"; else bad "hbbr not accepting TCP on 21117"; fi

# 4. key pair + enforcement
if [[ -s data/keys/id_ed25519.pub && -s data/keys/id_ed25519 ]]; then
  PUB="$(cat data/keys/id_ed25519.pub)"
  ok "key pair present (pub: ${PUB:0:12}…)"
  if grep -qF "Key: $PUB" <<<"$(docker compose logs hbbs 2>/dev/null)"; then ok "hbbs enforcing key (-k _)"; else note "hbbs log does not show 'Key: <pub>' (logs may have rotated)"; fi
  perms="$(stat -c %a data/keys/id_ed25519)"
  [[ "$perms" == "600" ]] && ok "private key mode 600" || bad "private key mode is $perms (should be 600)"
else
  bad "data/keys/id_ed25519{,.pub} missing"
fi

# 5. HTTPS portal + API (resolve to localhost to avoid NAT hairpin issues)
CURL=(curl -fsS -o /dev/null -w '%{http_code}' --max-time 10 --resolve "$DOMAIN:443:127.0.0.1")
[[ -n "${TLS_MODE:-}" ]] && CURL+=(-k)
code="$("${CURL[@]}" "https://$DOMAIN/" 2>/dev/null)"; [[ "$code" == "200" ]] && ok "portal https 200" || bad "portal https returned '${code:-error}'"
code="$("${CURL[@]}" "https://$DOMAIN/api/version" 2>/dev/null)"; [[ "$code" == "200" ]] && ok "api /api/version 200" || bad "api /api/version returned '${code:-error}'"
code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 --resolve "$DOMAIN:443:127.0.0.1" -k "https://$DOMAIN/webclient/" 2>/dev/null)"
[[ "$code" == "404" ]] && ok "web client disabled" || bad "/webclient/ returned $code (should be 404)"
# portal branding: page rendered by Caddy's templates (no raw {{ }}), live set served
page="$(curl -s --max-time 10 --resolve "$DOMAIN:443:127.0.0.1" -k "https://$DOMAIN/" 2>/dev/null)"
bv="$(cat data/branding/current/v 2>/dev/null || true)"
if [[ "$page" == *"{{"* ]]; then bad "portal page shows raw template code (Caddy templates not active)"
elif [[ -n "$bv" && "$page" == *"/brand/favicon.ico?v=$bv"* ]]; then ok "portal branding live (version $bv)"
else note "portal branding set not live yet (panda-brand starting?)"; fi
code="$("${CURL[@]}" "https://$DOMAIN/brand/favicon.ico?v=$bv" 2>/dev/null)"; [[ "$code" == "200" ]] && ok "favicon served" || bad "/brand/favicon.ico returned '${code:-error}'"

# 6. certificate lifetime
if [[ -z "${TLS_MODE:-}" ]]; then
  end="$(echo | openssl s_client -connect 127.0.0.1:443 -servername "$DOMAIN" 2>/dev/null | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2)"
  if [[ -n "$end" ]]; then
    days=$(( ( $(date -d "$end" +%s) - $(date +%s) ) / 86400 ))
    (( days > 14 )) && ok "TLS certificate valid $days more days" || bad "TLS certificate expires in $days days"
  else
    bad "could not read TLS certificate"
  fi
fi

# 7. admin allowlist (fail-closed) in sync with .env
if chk="$(scripts/admin-allow.sh --check 2>&1)"; then
  have=0; [[ -f data/caddy-allow.d/admin-allow.caddy ]] && have=1
  want=0; [[ "$chk" == *" ok: "* ]] && want=1
  if [[ $have -eq $want ]] && { [[ $want -eq 0 ]] || grep -qF "remote_ip ${chk#*ok: }" data/caddy-allow.d/admin-allow.caddy; }; then
    ok "admin UI allowlist: ${chk#ADMIN_ALLOW_CIDRS }"
  else
    bad "admin allowlist out of sync with .env: run sudo scripts/admin-allow.sh"
  fi
else
  bad "ADMIN_ALLOW_CIDRS invalid (admin UI closed): $(tail -n1 <<<"$chk")"
fi

# 8. encrypted backups
BDIR="${BACKUP_DIR:-/var/backups/panda-remote}"
newest="$(ls -1t "$BDIR"/panda-remote-*.tar.age 2>/dev/null | head -n1)"
if [[ -z "${BACKUP_AGE_RECIPIENTS:-}" ]]; then
  bad "BACKUP_AGE_RECIPIENTS empty: backups are NOT running (re-run install.sh)"
elif [[ -z "$newest" ]]; then
  note "no encrypted backup yet (first one runs at 02:45, or: sudo scripts/backup.sh)"
else
  age_h=$(( ( $(date +%s) - $(stat -c %Y "$newest") ) / 3600 ))
  (( age_h < 30 )) && ok "latest backup ${age_h}h old: $(basename "$newest")" || bad "latest backup is ${age_h}h old ($newest)"
fi
[[ -f /root/panda-remote-backup-key.txt ]] && note "backup private key still on this server: store it offline, then: sudo shred -u /root/panda-remote-backup-key.txt"

# 9. download portal releases (rollback needs >= 2)
rels="$(find ../portal/downloads/releases -mindepth 2 -maxdepth 2 -name manifest.json 2>/dev/null | wc -l)"
if (( rels >= 2 )); then ok "$rels client releases kept for rollback"; else note "$rels client release(s) on the portal: no rollback target yet"; fi

# 10. disk
use="$(df --output=pcent "$SERVER_DIR" | tail -1 | tr -dc '0-9')"
(( use < 85 )) && ok "disk ${use}% used" || bad "disk ${use}% used"

[[ $FAIL -eq 0 ]] && { [[ $QUIET -eq 1 ]] || echo "HEALTHY"; exit 0; }
echo "UNHEALTHY"; exit 1
