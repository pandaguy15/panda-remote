#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# End-to-end test of server/install.sh and the ops/deploy tooling on a throwaway
# "VM": a privileged Ubuntu 24.04 container running systemd + sshd, with its own
# Docker daemon inside (the installer installs docker.io itself). Nothing touches
# the host's firewall, SSH or containers.
#
#   server/tests/vm-install-test.sh            (needs docker; ~5-10 min; pulls images)
#   KEEP=1 server/tests/vm-install-test.sh     leave the VM container running
#
# Covers: preflight (DNS mismatch), fail-closed ADMIN_ALLOW_CIDRS (empty / too broad),
# full install -> PASS, secrets file + shown-once credentials, SSH hardening (password
# + root login refused, second-session confirmation, auto-revert), idempotent re-run
# (keys/.env unchanged, nothing re-printed), pandaops (forced command, no shell, no
# forwarding, from= restriction, sudo only for panda-ops, sanitizing), deploy via the
# watcher (protected-file refusal, success, automatic rollback of a broken change,
# deferral during an active session, --security override), rollback, --uninstall and
# --reset (typed confirmation, backup first, keys kept / moved aside).
# Not covered (needs a real VM with public DNS): Let's Encrypt issuance, the real
# DNS-match PASS, ufw on a real NIC, reboot persistence.
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VM="${VM_NAME:-panda-vm-test}"
IMG="panda-vm-test:24.04"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/panda-vmt.XXXXXX")"
PASS=0; FAIL=0
ok()  { PASS=$((PASS + 1)); printf '  \033[32mPASS\033[0m %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf '  \033[31mFAIL\033[0m %s\n' "$1"; [[ -n "${2:-}" ]] && sed 's/^/       /' <<<"$2" | tail -n 15; }
check() { local name="$1"; shift; local out; if out="$("$@" 2>&1)"; then ok "$name"; else bad "$name" "$out"; fi; }
vm() { docker exec -i "$VM" bash -c "$1"; }
seth() { docker exec -i "$VM" su - seth -c "$1"; }
ops() { docker exec -i "$VM" ssh -i /root/ops_key -o BatchMode=yes -o StrictHostKeyChecking=no pandaops@localhost "$@"; }
plain() { sed 's/\x1b\[[0-9;]*m//g'; }

cleanup() {
  [[ -n "${KEEP:-}" ]] && { echo "VM kept: docker exec -it $VM bash   (remove: docker rm -f $VM; docker volume rm $VM-docker $VM-containerd)"; return; }
  docker rm -f "$VM" >/dev/null 2>&1
  docker volume rm -f "$VM-docker" "$VM-containerd" >/dev/null 2>&1
  [[ "$TMP" == *panda-vmt.* ]] && rm -rf -- "$TMP"
}
trap cleanup EXIT

echo "==> building the test VM image"
cat >"$TMP/Dockerfile" <<'EOF'
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq && apt-get install -y -qq systemd systemd-sysv openssh-server sudo iproute2 curl ca-certificates iptables kmod git python3 sqlite3 sshpass >/dev/null
RUN systemctl enable ssh \
 && useradd -m -s /bin/bash -G sudo seth && echo 'seth:InitialPassw0rd' | chpasswd \
 && echo 'seth ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/seth \
 && sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication yes/' /etc/ssh/sshd_config
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
EOF
# (fallback without the credential helper: Docker Desktop's helper fails under WSL background jobs)
docker build -q -t "$IMG" "$TMP" >/dev/null 2>&1 ||
  { mkdir -p "$TMP/dockercfg"; echo '{}' >"$TMP/dockercfg/config.json"
    DOCKER_CONFIG="$TMP/dockercfg" DOCKER_BUILDKIT=0 docker build -q -t "$IMG" "$TMP" >/dev/null; } ||
  { echo "image build failed"; exit 1; }

echo "==> starting the VM"
docker rm -f "$VM" >/dev/null 2>&1
docker volume rm -f "$VM-docker" "$VM-containerd" >/dev/null 2>&1
docker run -d --name "$VM" --hostname panda-vm --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw \
  -v "$VM-docker:/var/lib/docker" -v "$VM-containerd:/var/lib/containerd" --tmpfs /run --tmpfs /run/lock "$IMG" >/dev/null
for _ in $(seq 1 30); do vm 'systemctl is-active ssh' >/dev/null 2>&1 && break; sleep 1; done
git -C "$REPO" bundle create "$TMP/repo.bundle" HEAD >/dev/null 2>&1
docker cp "$TMP/repo.bundle" "$VM:/tmp/repo.bundle"
vm 'git clone -q /tmp/repo.bundle /opt/panda-remote && git -C /opt/panda-remote checkout -q -B main && git -C /opt/panda-remote config user.email t@t && git -C /opt/panda-remote config user.name t'
# uncommitted changes in the work tree are tested too
git -C "$REPO" diff HEAD -- server portal | vm 'cd /opt/panda-remote && git apply --allow-empty && { git diff --quiet || git commit -qam "work tree"; }'
seth 'ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519 && cp ~/.ssh/id_ed25519.pub ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && ssh -o StrictHostKeyChecking=accept-new -o BatchMode=yes localhost true'
vm 'cat > /home/seth/run-install.sh; chmod +x /home/seth/run-install.sh; chown seth /home/seth/run-install.sh' <<'R'
#!/bin/bash
sudo NONINTERACTIVE=1 PANDA_DOMAIN=remote.example.test ACME_EMAIL=it@example.test TLS_MODE="tls internal" ADMIN_ALLOW_CIDRS="$1" /opt/panda-remote/server/install.sh "${@:2}"
R
install_as_seth() { seth "ssh -o BatchMode=yes localhost ./run-install.sh '$1'" 2>&1 | plain; }

echo "==> preflight and fail-closed configuration"
out="$(vm 'PANDA_DOMAIN=example.com /opt/panda-remote/server/install.sh --preflight' 2>&1 | plain)"
grep -q "FAIL  DNS: example.com" <<<"$out" && ok "preflight: DNS A record not pointing here is a FAIL" || bad "preflight DNS mismatch" "$out"
out="$(install_as_seth "")"
grep -q "ADMIN_ALLOW_CIDRS is empty" <<<"$out" && ok "empty ADMIN_ALLOW_CIDRS refused" || bad "empty ADMIN_ALLOW_CIDRS" "$out"
out="$(install_as_seth "0.0.0.0/0")"
grep -q "is invalid" <<<"$out" && ok "0.0.0.0/0 refused" || bad "too-broad CIDR" "$out"
[[ "$(vm 'docker ps -q 2>/dev/null | wc -l')" == 0 ]] && ok "nothing started after refusals" || bad "containers started after refusal"

echo "==> full install (this pulls images)"
out="$(install_as_seth "203.0.113.10/32")"
grep -q "RESULT: PASS" <<<"$out" && ok "install: RESULT PASS" || bad "install" "$(grep -E 'FAIL|error' <<<"$out")"
grep -q "Admin login:        admin / " <<<"$out" && ok "credentials shown once" || bad "credentials not shown"
grep -q "connection smoke test (7/7 passed)" <<<"$out" && ok "connection smoke test 7/7" || bad "smoke test" "$out"
check "secrets file root-only 600" vm '[[ "$(stat -c %a:%U /root/panda-remote-secrets.txt)" == 600:root ]] && grep -q "^ADMIN_PASSWORD=." /root/panda-remote-secrets.txt'
check "fail2ban sshd jail active" vm 'fail2ban-client status sshd >/dev/null'
check "unattended security upgrades enabled" vm 'grep -q "Unattended-Upgrade \"1\"" /etc/apt/apt.conf.d/20auto-upgrades'
check "chrony running" vm 'systemctl is-active chrony >/dev/null'
check "ufw: only the expected ports" vm '[[ "$(ufw status | awk "NR>4 && NF && !/\(v6\)/ {print \$1}" | sort | tr "\n" " ")" == "21115:21119/tcp 21116/udp 22/tcp 443/tcp 443/udp 80/tcp " ]]'
check "timers installed" vm 'systemctl is-enabled panda-remote-backup.timer panda-remote-healthcheck.timer >/dev/null'

echo "==> SSH hardening"
check "password login refused" vm '! sshpass -p InitialPassw0rd ssh -o StrictHostKeyChecking=no -o PubkeyAuthentication=no seth@localhost true'
check "sshd: no root login, publickey only" vm 'sshd -T | grep -qx "permitrootlogin no" && sshd -T | grep -qx "authenticationmethods publickey"'
check "auto-revert armed" vm 'systemctl list-units --all "panda-ssh-revert*" --no-legend | grep -q .'
check "confirm from a NEW session" seth 'ssh -o BatchMode=yes localhost sudo /opt/panda-remote/server/install.sh --confirm-ssh'
check "auto-revert cancelled" vm '! systemctl list-units --all "panda-ssh-revert*" --no-legend | grep -q active'

echo "==> idempotent re-run"
before="$(vm 'cd /opt/panda-remote/server && sha256sum data/keys/* .env /root/panda-remote-secrets.txt | grep -v secrets | awk "{print \$1}"')"
out="$(install_as_seth "203.0.113.10/32")"
after="$(vm 'cd /opt/panda-remote/server && sha256sum data/keys/* .env /root/panda-remote-secrets.txt | grep -v secrets | awk "{print \$1}"')"
grep -q "RESULT: PASS" <<<"$out" && ok "re-run: RESULT PASS" || bad "re-run" "$(grep -E 'FAIL|error' <<<"$out")"
[[ "$before" == "$after" ]] && ok "re-run: keys and .env unchanged" || bad "re-run changed keys/.env"
! grep -q "Admin login:" <<<"$out" && ok "re-run: credentials not printed again" || bad "credentials printed again"
grep -q "confirmed earlier" <<<"$out" && ok "re-run: SSH hardening kept" || bad "SSH hardening on re-run" "$out"

echo "==> pandaops"
vm 'ssh-keygen -q -t ed25519 -N "" -f /root/ops_key -C ops-test && /opt/panda-remote/server/scripts/add-ops-key.sh "$(cat /root/ops_key.pub)" --from "127.0.0.1,::1"' >/dev/null
check "ops: status" ops status
check "ops: smoke" ops smoke
check "ops: audit-verify" ops audit-verify
out="$(ops cat /etc/shadow 2>&1)"; grep -q "unknown command" <<<"$out" && ok "ops: arbitrary command refused" || bad "ops arbitrary command" "$out"
out="$(ops "PANDA_OPS_TEST=1 status" 2>&1)"; grep -q "unknown command" <<<"$out" && ok "ops: env injection refused" || bad "ops env injection" "$out"
out="$(ops journal ssh.service 2>&1)"; grep -q "panda-remote-" <<<"$out" && ok "ops: journal limited to panda units" || bad "ops journal" "$out"
check "ops: sudo only for panda-ops" vm 'su -s /bin/sh pandaops -c "! sudo -n /bin/true" 2>/dev/null'
check "ops: key refused from other addresses" vm '! ssh -i /root/ops_key -o BatchMode=yes -o StrictHostKeyChecking=no pandaops@$(hostname -I | awk "{print \$1}") version'
check "ops: port forwarding refused" vm 'timeout 20 ssh -i /root/ops_key -o BatchMode=yes -o ExitOnForwardFailure=yes -N -L 9999:127.0.0.1:8081 pandaops@localhost & sleep 3; ! curl -fsS -m 3 http://127.0.0.1:9999/ >/dev/null 2>&1; r=$?; kill %1 2>/dev/null; exit $r'
out="$(ops logs api --lines 50)"; ! grep -qE '\b(203\.0\.113|10\.|192\.168\.)[0-9.]*\b' <<<"$out" && ok "ops: logs sanitized (no raw public IPs)" || bad "ops logs sanitizing" "$out"

echo "==> portal branding (set before deploys; must survive deploy, auto-rollback, rollback)"
vm 'python3 - <<"PY2"
import struct, zlib
def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
w, h = 240, 80
row = b"\0" + bytes((10, 90, 200, 255)) * w
open("/root/vm-logo.png", "wb").write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(row * h)) + chunk(b"IEND", b""))
PY2' >/dev/null
check "branding: CLI set-logo" vm 'cd /opt/panda-remote/server && SUDO_USER=seth scripts/panda-admin.sh branding set-logo /root/vm-logo.png | grep -q "is live"'
BV="$(vm 'cat /opt/panda-remote/server/data/branding/current/v')"
brand_live() { vm "[[ \"\$(cat /opt/panda-remote/server/data/branding/current/v)\" == $BV ]] && curl -sk --resolve remote.example.test:443:127.0.0.1 https://remote.example.test/ | grep -q 'favicon.ico?v=$BV'"; }
check "branding: portal shows the new version" brand_live
check "branding: change in the audit log (who, what, no file contents)" vm 'cat /opt/panda-remote/server/data/audit/events-*.jsonl | python3 -c "
import json, sys
ev = [json.loads(l)[\"event\"] for l in sys.stdin if l.strip()]
b = [e for e in ev if e.get(\"kind\") == \"branding\"]
d = b[-1][\"data\"]
assert d[\"by\"] == \"seth\" and d[\"action\"] == \"set-logo\" and d[\"logo\"][\"source\"] == \"upload\", d
assert \"base64\" not in json.dumps(d) and len(json.dumps(d)) < 4000
"'

echo "==> deploy / rollback through the watcher"
vm 'cd /opt/panda-remote && B=$(git rev-parse HEAD)
  git checkout -q -b s1; echo "# t" >> server/install.sh; git commit -qam prot; git tag t-prot; git checkout -q --detach $B
  git checkout -q -b s2; sed -i "s|</body>|<!-- t-ok --></body>|" portal/index.html; git commit -qam ok; git tag t-ok
  git checkout -q -b s3; sed -i "s|command: hbbr -k _|command: hbbr -k _ --no-such-flag|" server/docker-compose.yml; git commit -qam bad; git tag t-bad
  git checkout -q --detach t-ok; git checkout -q -b s4; sed -i "s|t-ok -->|t-ok4 -->|" portal/index.html; git commit -qam ok4; git tag t-ok4
  git checkout -q --detach $B; git branch -q -D s1 s2 s3 s4'
out="$(ops deploy t-prot </dev/null 2>&1)"; rc=$?
[[ $rc -eq 2 ]] && grep -q "protected files" <<<"$out" && ok "watcher may not deploy protected files" || bad "protected deploy (rc=$rc)" "$out"
out="$(ops deploy t-ok </dev/null 2>&1)"; rc=$?
[[ $rc -eq 0 ]] && ok "watcher deploy of a good change" || bad "good deploy (rc=$rc)" "$out"
check "new portal is live" vm 'curl -sk --resolve remote.example.test:443:127.0.0.1 https://remote.example.test/ | grep -q t-ok'
check "branding kept across a deploy" brand_live
out="$(ops deploy t-bad </dev/null 2>&1)"; rc=$?
[[ $rc -eq 1 ]] && grep -q "rolled back" <<<"$out" && ok "broken change rolled back automatically" || bad "auto-rollback (rc=$rc)" "$out"
check "after rollback: previous version healthy" ops smoke
check "branding kept across an automatic rollback" brand_live
check "after rollback: hbbr has the old command" vm '[[ "$(docker inspect -f "{{.Config.Cmd}}" panda-hbbr)" == "[hbbr -k _]" ]]'
vm "sqlite3 /opt/panda-remote/server/data/audit/audit.db \"INSERT INTO sessions(device_id,conn_id,mode,opened_at,authorized_at) VALUES('vmtest',1,'attended',strftime('%Y-%m-%dT%H:%M:%S+00:00','now'),strftime('%Y-%m-%dT%H:%M:%S+00:00','now'))\""
out="$(ops deploy t-ok4 </dev/null 2>&1)"; rc=$?
[[ $rc -eq 75 ]] && ok "deploy deferred while a technician session is active" || bad "deferral (rc=$rc)" "$out"
out="$(ops deploy t-ok4 --security </dev/null 2>&1)"; rc=$?
[[ $rc -eq 0 ]] && ok "--security deploys during a session" || bad "security deploy (rc=$rc)" "$out"
vm "sqlite3 /opt/panda-remote/server/data/audit/audit.db \"DELETE FROM sessions WHERE device_id='vmtest'\""
out="$(ops rollback --reason test </dev/null 2>&1)"; rc=$?
[[ $rc -eq 0 ]] && vm 'cd /opt/panda-remote && [[ "$(git rev-parse HEAD)" == "$(git rev-parse t-ok)" ]]' && ok "watcher rollback to the previous version" || bad "rollback (rc=$rc)" "$out"
check "branding kept across a manual rollback" brand_live
check "deploy log records every outcome" vm 'cd /opt/panda-remote/server/data/deploy && for r in refused deployed rolled-back deferred; do grep -q "\"result\": \"$r\"" deploy-log.jsonl || exit 1; done'
check "snapshots capped at 3" vm '[[ $(find /opt/panda-remote/server/data/deploy/releases -mindepth 1 -maxdepth 1 -type d | wc -l) -le 3 ]]'

echo "==> a release that adds a service (the deployer reads the new compose file)"
vm 'cd /opt/panda-remote && H=$(git rev-parse HEAD) && git checkout -q --detach t-ok4 && git checkout -q -b s5 &&
  sed -i "/^services:/a\  canary:\n    image: busybox:1.36\n    container_name: panda-canary\n    command: [sleep, infinity]\n    restart: unless-stopped" server/docker-compose.yml &&
  git commit -qam svc && git tag t-svc && git checkout -q --detach $H && git branch -q -D s5'
out="$(ops deploy t-svc </dev/null 2>&1)"; rc=$?
[[ $rc -eq 0 ]] && ok "deploy of a release with a new service" || bad "new-service deploy (rc=$rc)" "$out"
check "the new service was started" vm '[[ "$(docker inspect -f "{{.State.Status}}" panda-canary 2>/dev/null)" == running ]]'
out="$(ops rollback --reason test </dev/null 2>&1)"; rc=$?
[[ $rc -eq 0 ]] && ok "rollback from it" || bad "rollback from new-service release (rc=$rc)" "$out"
check "rollback removed the service the old version lacks" vm '! docker inspect panda-canary >/dev/null 2>&1'
check "after that rollback: stack healthy" ops smoke

echo "==> uninstall / reset"
key="$(vm 'sha256sum /opt/panda-remote/server/data/keys/id_ed25519 | cut -c1-64')"
out="$(vm 'cd /opt/panda-remote/server && CONFIRM=nope NONINTERACTIVE=1 ./install.sh --uninstall' 2>&1)"
[[ "$(vm 'docker ps -q | wc -l')" != 0 ]] && ok "uninstall needs the exact typed confirmation" || bad "uninstall ran without confirmation" "$out"
out="$(vm 'cd /opt/panda-remote/server && CONFIRM="UNINSTALL remote.example.test" NONINTERACTIVE=1 ./install.sh --uninstall' 2>&1 | plain)"
grep -q "^Uninstalled" <<<"$out" && ok "uninstall" || bad "uninstall" "$out"
check "uninstall: backup taken first" vm 'ls /var/backups/panda-remote | grep -q pre-uninstall'
check "uninstall backup contains the branding set" vm 'f=$(ls -t /var/backups/panda-remote/*pre-uninstall*.tar.age | head -1); age -d -i /root/panda-remote-backup-key.txt "$f" | tar -tf - | grep -q branding.tar'
check "uninstall: stack, ops user, sudoers, units removed" vm '[[ $(docker ps -q | wc -l) == 0 ]] && ! id pandaops 2>/dev/null && [[ ! -e /etc/sudoers.d/panda-remote-ops && ! -e /usr/local/sbin/panda-ops ]] && ! ls /etc/systemd/system/panda-remote-* 2>/dev/null'
[[ "$(vm 'sha256sum /opt/panda-remote/server/data/keys/id_ed25519 | cut -c1-64')" == "$key" ]] && ok "uninstall: server key kept" || bad "uninstall touched the key"
out="$(install_as_seth "203.0.113.10/32")"
grep -q "RESULT: PASS" <<<"$out" && [[ "$(vm 'sha256sum /opt/panda-remote/server/data/keys/id_ed25519 | cut -c1-64')" == "$key" ]] && ok "reinstall after uninstall: PASS, same key" || bad "reinstall" "$(grep -E 'FAIL|error' <<<"$out")"
out="$(vm 'cd /opt/panda-remote/server && CONFIRM="RESET remote.example.test" NONINTERACTIVE=1 ./install.sh --reset' 2>&1 | plain)"
grep -q "^Reset done" <<<"$out" && ok "reset" || bad "reset" "$out"
check "reset: old data moved aside, not deleted" vm 'cd /opt/panda-remote/server && ls -d data.reset-*/keys >/dev/null && [[ ! -e data && ! -e .env ]] && ls /var/backups/panda-remote | grep -q pre-reset'

echo
echo "vm-install-test: $PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
