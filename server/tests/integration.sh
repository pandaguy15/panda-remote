#!/usr/bin/env bash
# Server integration test: bring up the REAL stack (official images, our Caddyfile,
# panda-audit) as an isolated compose project with no published ports, then attack it
# from probe containers with fixed source IPs. Used by CI (server-ci.yml) and locally:
#
#   server/tests/integration.sh            run, then tear everything down
#   KEEP=1 server/tests/integration.sh     leave the stack running for debugging
#
# Needs: docker (compose v2.24+), python3. Never touches a real deployment: it refuses
# to run if containers named panda-hbbs/-hbbr/-api/-audit/-caddy already exist.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export P=panda-remote-test
export NET="${P}_panda"
export WORK="${WORK:-$(mktemp -d "${TMPDIR:-/tmp}/panda-it.XXXXXX")}"
export DOMAIN=panda.test
die() { echo "integration: $*" >&2; exit 1; }

for c in panda-hbbs panda-hbbr panda-api panda-audit panda-caddy; do
  if grep -qx "$c" <<<"$(docker ps -a --format '{{.Names}}')"; then die "container $c already exists (a real stack?). Refusing."; fi
done

dc() { docker compose -p "$P" --project-directory "$WORK/server" -f "$WORK/server/docker-compose.yml" -f "$WORK/server/compose.test.yml" "$@"; }
cleanup() {
  local rc=$?
  if [[ "${KEEP:-0}" == "1" ]]; then echo "KEEP=1: stack left running (project $P, work dir $WORK)"; exit $rc; fi
  docker ps -aq --filter "name=^${P}-probe-" | xargs -r docker rm -f >/dev/null 2>&1 || true
  dc down -v --remove-orphans >/dev/null 2>&1 || true
  # container-created files are root-owned: hand them back, then delete the temp dir
  docker run --rm -v "$WORK:/w" alpine:3.20 chown -R "$(id -u):$(id -g)" /w >/dev/null 2>&1 || true
  [[ -n "$WORK" && "$WORK" == *panda-it* ]] && rm -rf -- "$WORK"
  exit $rc
}
trap cleanup EXIT

mkdir -p "$WORK"
echo "==> work dir $WORK"
cp -a "$REPO/server" "$REPO/portal" "$WORK/"
cd "$WORK/server"
rm -rf data .env
SVC_PW="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
cat >.env <<ENV
PANDA_DOMAIN=$DOMAIN
ACME_EMAIL=ci@example.com
TLS_MODE="tls internal"
ADMIN_ALLOW_CIDRS=
PANDA_SVC_ADMIN_PASSWORD=$SVC_PW
PANDA_INTENT_TTL=120
PANDA_RMM_TOKEN=rmm-test-token-0123456789
GUARD_LOGIN_USER_FAILS=3
GUARD_LOGIN_USER_WINDOW=60
GUARD_LOGIN_USER_LOCK=6
GUARD_LOGIN_IP_FAILS=8
GUARD_LOGIN_IP_WINDOW=60
GUARD_LOGIN_IP_LOCK=6
GUARD_LOGIN_RATE=200
GUARD_ENROLL_IP_FAILS=3
GUARD_ENROLL_IP_WINDOW=60
GUARD_ENROLL_IP_LOCK=6
GUARD_ENROLL_RATE=500
GUARD_PANDA_RATE=1000
ENV
cat >compose.test.yml <<'YML'
# test-only: nothing published on the host; Caddy at a fixed address for the probes
services:
  hbbs:
    ports: !reset []
  hbbr:
    ports: !reset []
  caddy:
    ports: !reset []
    networks:
      panda:
        ipv4_address: 172.31.250.10
YML
mkdir -p data/keys data/api data/audit data/caddy/logs data/caddy-config data/caddy-allow.d data/deploy data/branding ../portal/downloads/releases
docker run --rm -v "$WORK/server/data:/d" alpine:3.20 sh -c \
  'chmod 700 /d/keys; chown root:65534 /d/api; chmod 750 /d/api; chown 65534:65534 /d/audit; chmod 700 /d/audit; chown 65534:65534 /d/branding'

echo "==> starting stack (project $P)"
dc up -d --quiet-pull >/dev/null
for _ in $(seq 1 60); do [[ -s data/keys/id_ed25519.pub ]] && break; sleep 1; done
[[ -s data/keys/id_ed25519.pub ]] || die "hbbs created no key"
dc restart api >/dev/null
sleep 4
ADMIN_PW="$(python3 -c 'import secrets; print("Ad-" + secrets.token_urlsafe(12))')"; export ADMIN_PW
# rustdesk-api creates its admin on first start; a reset that lands before that is lost,
# so repeat reset + bootstrap until the sign-in works.
boot_ok=0
for _ in $(seq 1 10); do
  for _ in $(seq 1 20); do dc exec -T api ./apimain reset-admin-pwd "$ADMIN_PW" >/dev/null 2>&1 && break; sleep 1; done
  if dc exec -T -e PANDA_SVC_ADMIN_USER=admin -e PANDA_SVC_ADMIN_PASSWORD="$ADMIN_PW" \
      -e PANDA_SVC_TARGET_PASSWORD="$SVC_PW" -e PANDA_OPERATOR=integration audit python3 /app/panda_admin.py bootstrap >/dev/null 2>&1; then
    boot_ok=1; break
  fi
  sleep 3
done
[[ $boot_ok -eq 1 ]] || die "bootstrap (panda-svc account) failed"
dc up -d audit >/dev/null

echo "==> probes"
for ip in 200 201 202 203 204 205; do
  docker run -d --name "${P}-probe-$ip" --network "$NET" --ip "172.31.250.$ip" \
    --add-host "$DOMAIN:172.31.250.10" -v "$REPO/server/tests:/t:ro" python:3.12-alpine sleep infinity >/dev/null
done
for _ in $(seq 1 30); do
  code="$(docker exec -i "${P}-probe-201" python3 /t/req.py <<<"{\"url\":\"https://$DOMAIN/\"}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])')"
  [[ "$code" == "200" ]] && break; sleep 1
done
[[ "$code" == "200" ]] || { dc logs caddy | tail -20; die "portal not reachable"; }

echo "==> tests"
python3 "$REPO/server/tests/test_server.py"
