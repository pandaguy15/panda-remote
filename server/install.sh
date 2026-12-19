#!/usr/bin/env bash
# Panda Remote server installer: fresh Ubuntu 24.04 VM -> working server, one command.
#
#   sudo PANDA_DOMAIN=remote.pandatechs.com ACME_EMAIL=it@pandatechs.com \
#        ADMIN_ALLOW_CIDRS="203.0.113.10/32" /opt/panda-remote/server/install.sh
#
# Missing values are prompted for (interactive) or the run stops (non-interactive).
# Safe to re-run at any time (repair / upgrade): secrets, keys and data are never
# regenerated or overwritten. server/data/keys is NEVER touched by this script.
#
# Modes
#   (none)          install / repair / upgrade
#   --preflight     checks only (root, OS, RAM, disk, ports, DNS); changes nothing
#   --confirm-ssh   run from a SECOND, NEW ssh session to keep the SSH hardening
#   --converge      host files only (dirs, admin allowlist, timers, ops user/wrapper):
#                   used by scripts/deploy.sh; no packages, no prompts, no stack start
#   --uninstall     typed confirmation + encrypted backup, then stop and remove the stack,
#                   timers, ops/deploy users; KEEPS data/, keys, .env and backups
#   --reset         --uninstall, then moves data/ and .env aside (data.reset-<time>/) so
#                   the next install starts fresh with a NEW server key (clients rebuilt!)
#
# Environment
#   PANDA_DOMAIN, ACME_EMAIL      required on first install
#   ADMIN_ALLOW_CIDRS             office/VPN public IPs for the admin UI, or "none"
#                                 (SSH tunnel only). Fail-closed: refused when empty.
#   OPS_ALLOW_CIDRS               where the pandaops key may log in from (default: the
#                                 admin CIDRs; "any" to allow everywhere)
#   HARDEN_SSH=auto|yes|no        key-only SSH, no root login (default auto, see below)
#   TLS_MODE="tls internal"       lab only: self-signed certificate, skips the DNS check
#   SKIP_DNS_CHECK=1, FORCE=1     override the DNS / OS-RAM-disk checks
#   NONINTERACTIVE=1              never prompt
#
# What a full run does
#   1. preflight     root, Ubuntu 24.04, >= 1.5 GB RAM, >= 10 GB free disk, ports free,
#                    DNS A record == this VM's public IP (before asking Let's Encrypt)
#   2. packages      Docker + Compose, ufw, fail2ban, unattended-upgrades (security),
#                    chrony, age, sqlite3, rsync, git, python3
#   3. host          ufw: only 22 (rate-limited), 80, 443, 443/udp, 21115-21119, 21116/udp;
#                    fail2ban for sshd; automatic security updates; time sync; sysctl
#   4. SSH           key-only, no root login, no passwords. Only if the sudo user who runs
#                    this logs in with a key; applied with a 10-minute automatic revert
#                    that you cancel from a second session (--confirm-ssh): never locks you out
#   5. config        server/.env; random secrets (admin password, service account, backup
#                    key) -> /root/panda-remote-secrets.txt (root-only); printed once
#   6. stack         hbbs + hbbr (-k _), rustdesk-api, panda-audit, Caddy (TLS)
#   7. users         pandadeploy (CI publishing, rsync-only), pandaops (ops watcher,
#                    /usr/local/sbin/panda-ops only; see docs/ops-watcher.md)
#   8. timers        healthcheck (5 min), encrypted backup (02:45), audit + release prune
#   9. verify        healthcheck + connection smoke test -> PASS/FAIL summary
set -euo pipefail

log()  { printf '\033[1;31m[panda-remote]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
SERVER_DIR="$REPO_DIR/server"
DEPLOY_USER="${DEPLOY_USER:-pandadeploy}"
OPS_USER="${OPS_USER:-pandaops}"
SECRETS_FILE=/root/panda-remote-secrets.txt
LEGACY_ADMIN_FILE=/root/panda-remote-admin.txt
BACKUP_KEY_FILE=/root/panda-remote-backup-key.txt
SSH_DROPIN=/etc/ssh/sshd_config.d/01-panda-remote.conf
SSH_PENDING=/run/panda-remote-ssh-pending
ETC=/etc/panda-remote
MODE=install
case "${1:-}" in
  "") ;;
  --preflight) MODE=preflight;; --converge) MODE=converge;; --confirm-ssh) MODE=confirm-ssh;;
  --uninstall) MODE=uninstall;; --reset) MODE=reset;;
  -h|--help) sed -n '2,56p' "$0"; exit 0;;
  *) die "unknown option $1 (see --help)";;
esac
INTERACTIVE=0; [[ -t 0 && -z "${NONINTERACTIVE:-}" ]] && INTERACTIVE=1
[[ $EUID -eq 0 ]] || die "run as root: sudo $0 ${1:-}"
[[ -f "$SERVER_DIR/docker-compose.yml" ]] || die "run from a full checkout of the panda-remote repo (expected $SERVER_DIR/docker-compose.yml)"
cd "$SERVER_DIR"

# --- summary bookkeeping --------------------------------------------------------------
RESULTS=()
step_ok()   { RESULTS+=("PASS|$1"); }
step_warn() { RESULTS+=("WARN|$1"); warn "$1"; }
step_fail() { RESULTS+=("FAIL|$1"); printf '\033[1;31m[fail]\033[0m %s\n' "$1" >&2; }

set_env() { # key value  (value written verbatim)
  local tmp; tmp="$(mktemp .env.XXXXXX)"
  if grep -q "^$1=" .env; then
    awk -v k="$1" -v v="$2" 'BEGIN{FS=OFS="="} $1==k{print k "=" v; next} {print}' .env >"$tmp"
  else
    cat .env >"$tmp"; printf '%s=%s\n' "$1" "$2" >>"$tmp"
  fi
  chmod 600 "$tmp"; mv -f "$tmp" .env
}
env_get() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -n1 | sed 's/^"\(.*\)"$/\1/'; }
rand() { openssl rand -base64 48 | tr -d '/+=\n' | cut -c1-"$1"; }
have_systemd() { [[ -d /run/systemd/system ]]; }

# ======================================================================================
# 1. preflight
# ======================================================================================
public_ip() {
  local ip
  for u in https://api.ipify.org https://ifconfig.me/ip https://icanhazip.com; do
    ip="$(curl -fsS4 --max-time 5 "$u" 2>/dev/null | tr -d '[:space:]' || true)"
    [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] && { echo "$ip"; return; }
  done
}
resolve_a() {
  local d="$1" r
  if command -v dig >/dev/null; then
    r="$(dig +short A "$d" @1.1.1.1 2>/dev/null | grep -E '^[0-9.]+$' || true)"
    [[ -n "$r" ]] || r="$(dig +short A "$d" 2>/dev/null | grep -E '^[0-9.]+$' || true)"
  else
    r="$(getent ahostsv4 "$d" 2>/dev/null | awk '{print $1}' | sort -u || true)"
  fi
  echo "$r"
}

port_owner() { # program listening on TCP port $1 (empty if none)
  ss -Hltnp "sport = :$1" 2>/dev/null | sed -n 's/.*users:(("\([^"]*\)".*/\1/p' | head -n1
}

preflight() {
  local fails=0 force="${FORCE:-}"
  . /etc/os-release
  if [[ "${ID:-}" == ubuntu && "${VERSION_ID:-}" == 24.04 ]]; then step_ok "OS: ${PRETTY_NAME}"
  elif [[ -n "$force" ]]; then step_warn "OS is ${PRETTY_NAME:-unknown}, not Ubuntu 24.04 (FORCE=1)"
  else step_fail "OS is ${PRETTY_NAME:-unknown}; Panda Remote supports Ubuntu 24.04 (FORCE=1 to try anyway)"; fails=1; fi
  case "$(uname -m)" in x86_64|aarch64) step_ok "architecture $(uname -m)";; *) step_warn "untested architecture $(uname -m)";; esac
  local mem_mb; mem_mb=$(( $(awk '/MemTotal/{print $2}' /proc/meminfo) / 1024 ))
  if (( mem_mb >= 3500 )); then step_ok "RAM ${mem_mb} MB"
  elif (( mem_mb >= 1500 )); then step_warn "RAM ${mem_mb} MB (4 GB recommended)"
  elif [[ -n "$force" ]]; then step_warn "RAM ${mem_mb} MB is below the 1.5 GB minimum (FORCE=1)"
  else step_fail "RAM ${mem_mb} MB is below the 1.5 GB minimum"; fails=1; fi
  local free_gb; free_gb=$(( $(df -Pk "$SERVER_DIR" | awk 'NR==2{print $4}') / 1048576 ))
  if (( free_gb >= 20 )); then step_ok "disk ${free_gb} GB free"
  elif (( free_gb >= 10 )); then step_warn "disk ${free_gb} GB free (40 GB recommended)"
  elif [[ -n "$force" ]]; then step_warn "only ${free_gb} GB free (FORCE=1)"
  else step_fail "only ${free_gb} GB free disk; need >= 10 GB"; fails=1; fi
  # ports: free, or already ours
  local busy=""
  for p in 80 443 21115 21116 21117 21118 21119; do
    local who; who="$(port_owner "$p")"
    [[ -n "$who" && "$who" != docker-proxy && "$who" != dockerd ]] && busy+=" $p($who)"
  done
  if [[ -z "$busy" ]]; then step_ok "ports 80, 443, 21115-21119 free (or already Panda Remote)"
  else step_fail "ports in use by other programs:$busy"; fails=1; fi
  # DNS before TLS
  local dom="${PANDA_DOMAIN:-$(env_get PANDA_DOMAIN)}" tls="${TLS_MODE:-$(env_get TLS_MODE)}"
  if [[ -n "$tls" ]]; then step_warn "TLS_MODE='$tls' (lab): DNS check skipped, browsers will not trust the certificate"
  elif [[ -n "${SKIP_DNS_CHECK:-}" ]]; then step_warn "DNS check skipped (SKIP_DNS_CHECK=1)"
  elif [[ -z "$dom" ]]; then step_warn "PANDA_DOMAIN not set yet: DNS checked after configuration"
  else
    local pub a locals
    pub="$(public_ip)"; a="$(resolve_a "$dom" | xargs)"; locals="$(hostname -I 2>/dev/null || true)"
    if [[ -z "$a" ]]; then step_fail "DNS: $dom has no A record yet. Create it pointing at ${pub:-the public IPv4 of this VM} and re-run"; fails=1
    elif [[ -n "$pub" && " $a " == *" $pub "* ]] || grep -qwF -- "${a%% *}" <<<"$locals"; then step_ok "DNS: $dom -> $a (this VM)"
    elif [[ -z "$pub" ]]; then step_warn "DNS: $dom -> $a; could not determine this VM's public IP to compare"
    else step_fail "DNS: $dom -> $a but this VM's public IP is $pub. Fix the A record (Let's Encrypt would fail) or SKIP_DNS_CHECK=1"; fails=1; fi
    local aaaa; aaaa="$(dig +short AAAA "$dom" @1.1.1.1 2>/dev/null | head -n1 || true)"
    [[ -z "$aaaa" ]] || step_warn "DNS: $dom has an AAAA record ($aaaa). Remove it: the admin allowlist and lockouts need IPv4 client addresses"
  fi
  return $fails
}

# ======================================================================================
# 2-3. packages + host hardening
# ======================================================================================
install_packages() {
  log "Installing packages"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  local pk=(ufw fail2ban unattended-upgrades chrony sqlite3 rsync curl jq openssl ca-certificates dnsutils age python3 git sudo)
  if docker compose version >/dev/null 2>&1; then
    step_ok "Docker + Compose already installed ($(docker --version | cut -d, -f1))"
  else
    pk+=(docker.io docker-compose-v2)
  fi
  apt-get install -y -qq "${pk[@]}" >/dev/null
  if have_systemd && ! docker info >/dev/null 2>&1; then systemctl enable --now docker >/dev/null; fi
  docker info >/dev/null 2>&1 || die "Docker is not running"
  step_ok "packages installed (docker, ufw, fail2ban, unattended-upgrades, chrony, age, …)"
}

host_hardening() {
  log "Host hardening (updates, time, fail2ban, sysctl)"
  cat >/etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
// Panda Remote (install.sh): daily package lists + automatic SECURITY updates.
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
  cat >/etc/apt/apt.conf.d/52panda-remote-unattended <<'EOF'
// Panda Remote: security origins only (Ubuntu default list), never reboot by itself.
Unattended-Upgrade::Automatic-Reboot "false";
Unattended-Upgrade::Remove-Unused-Dependencies "true";
EOF
  local ignore="127.0.0.1/8 ::1" c
  for c in $(env_get ADMIN_ALLOW_CIDRS | tr ',' ' ') $(env_get OPS_ALLOW_CIDRS | tr ',' ' '); do
    [[ "$c" == none || "$c" == any ]] || ignore+=" $c"
  done
  install -d /etc/fail2ban/jail.d
  cat >/etc/fail2ban/jail.d/panda-remote.local <<EOF
# Panda Remote (install.sh). Office/admin and ops-watcher networks are never banned.
[DEFAULT]
ignoreip = $ignore
[sshd]
enabled  = true
backend  = systemd
maxretry = 5
findtime = 10m
bantime  = 1h
EOF
  cat >/etc/sysctl.d/90-panda-remote.conf <<'EOF'
# Larger UDP buffers help hbbs under load (upstream recommendation).
net.core.rmem_max=52428800
net.core.wmem_max=52428800
EOF
  sysctl -q --system >/dev/null 2>&1 || true
  if have_systemd; then
    systemctl enable --now chrony >/dev/null 2>&1 || systemctl enable --now chronyd >/dev/null 2>&1 || true
    systemctl enable --now unattended-upgrades >/dev/null 2>&1 || true
    systemctl enable fail2ban >/dev/null 2>&1 && systemctl restart fail2ban >/dev/null 2>&1 || step_warn "fail2ban did not start (journalctl -u fail2ban)"
  fi
  local tz; tz="$(env_get TZ)"; [[ -n "$tz" ]] && timedatectl set-timezone "$tz" 2>/dev/null || true
  step_ok "automatic security updates, chrony, fail2ban (sshd), sysctl"
}

firewall() {
  log "Configuring ufw"
  ufw --force default deny incoming >/dev/null
  ufw --force default allow outgoing >/dev/null
  ufw limit 22/tcp comment 'SSH (rate-limited)' >/dev/null
  ufw allow 80/tcp comment 'Panda Remote http->https + ACME' >/dev/null
  ufw allow 443/tcp comment 'Panda Remote portal/api' >/dev/null
  ufw allow 443/udp comment 'Panda Remote http3' >/dev/null
  ufw allow 21115:21119/tcp comment 'Panda Remote hbbs/hbbr' >/dev/null
  ufw allow 21116/udp comment 'Panda Remote hbbs' >/dev/null
  ufw --force enable >/dev/null
  # Anything else someone opened by hand is reported, not deleted (could be your access).
  local extra; extra="$(ufw status | awk 'NR>4 && NF' | grep -vE '^(22/tcp|80/tcp|443/tcp|443/udp|21115:21119/tcp|21116/udp)( \(v6\))? ' || true)"
  if [[ -n "$extra" ]]; then step_warn "ufw has extra rules not opened by Panda Remote: $(tr '\n' ';' <<<"$extra")"; else step_ok "firewall: only 22, 80, 443, 443/udp, 21115-21119/tcp, 21116/udp"; fi
  # Docker publishes ports through its own iptables chains; only the ports in
  # docker-compose.yml are published (the API, 21114, and the admin listener are not).
}

# ======================================================================================
# 4. SSH hardening, never locking you out
# ======================================================================================
# The SSH connection ("client-ip client-port server-ip server-port") of the session that
# ran us. sudo strips SSH_CONNECTION, so walk up the process tree to the login shell.
ssh_session() {
  [[ -n "${SSH_CONNECTION:-}" ]] && { echo "$SSH_CONNECTION"; return; }
  local pid=$$ v
  while [[ "$pid" -gt 1 ]]; do
    v="$(tr '\0' '\n' <"/proc/$pid/environ" 2>/dev/null | sed -n 's/^SSH_CONNECTION=//p' | head -n1)"
    [[ -n "$v" ]] && { echo "$v"; return; }
    pid="$(awk '{print $4}' "/proc/$pid/stat" 2>/dev/null || echo 1)"
  done
}

ssh_reload() { systemctl reload ssh 2>/dev/null || systemctl restart ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true; }

harden_ssh() {
  local mode="${HARDEN_SSH:-auto}"
  [[ "$mode" == no ]] && { step_warn "SSH hardening skipped (HARDEN_SSH=no)"; return; }
  command -v sshd >/dev/null || { step_warn "sshd not installed: SSH hardening skipped"; return; }
  if [[ -f "$SSH_DROPIN" && -f "$ETC/ssh-hardening-confirmed" ]]; then step_ok "SSH: key-only, no root login (confirmed earlier)"; return; fi
  local admin="${SUDO_USER:-}"
  if [[ -z "$admin" || "$admin" == root ]]; then
    step_warn "SSH hardening skipped: run install.sh with sudo as YOUR user (who logs in with an SSH key), not as root"; return
  fi
  local home ak; home="$(getent passwd "$admin" | cut -d: -f6)"; ak="$home/.ssh/authorized_keys"
  if ! grep -qE '^(ssh-(ed25519|rsa)|ecdsa-sha2|sk-)' "$ak" 2>/dev/null; then
    step_warn "SSH hardening skipped: $admin has no key in $ak (add one, then re-run)"; return
  fi
  grep -qwE 'sudo|admin' <<<"$(id -nG "$admin")" || { step_warn "SSH hardening skipped: $admin is not in the sudo group"; return; }
  if have_systemd && command -v journalctl >/dev/null && \
     ! grep -q "Accepted publickey for $admin " <<<"$(journalctl -u ssh -u sshd --since "-30d" 2>/dev/null)"; then
    if [[ "$mode" != yes ]]; then
      step_warn "SSH hardening skipped: no key-based login by $admin seen yet. Log in with your key once, then re-run (or HARDEN_SSH=yes)"; return
    fi
  fi
  log "Hardening SSH (key-only, no root login, no passwords) with a 10-minute safety revert"
  cat >"$SSH_DROPIN" <<'EOF'
# Panda Remote (install.sh). First match wins in sshd, so this file sorts first.
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
AuthenticationMethods publickey
MaxAuthTries 4
X11Forwarding no
EOF
  chmod 644 "$SSH_DROPIN"
  if ! sshd -t 2>/tmp/panda-sshd-t; then
    rm -f "$SSH_DROPIN"; step_fail "SSH hardening NOT applied: sshd -t rejected it ($(head -n1 /tmp/panda-sshd-t))"; return
  fi
  ssh_reload
  install -d -m 755 "$ETC"
  printf '%s\n' "$(ssh_session || true)" >"$SSH_PENDING"
  if have_systemd; then
    systemctl stop panda-ssh-revert.timer panda-ssh-revert.service >/dev/null 2>&1 || true
    systemd-run --quiet --unit=panda-ssh-revert --on-active=10min \
      /bin/sh -c "rm -f '$SSH_DROPIN' '$SSH_PENDING'; systemctl reload ssh || systemctl restart ssh" >/dev/null
  fi
  local host="${PANDA_DOMAIN:-$(hostname -f)}"
  cat <<EOF

  $(printf '\033[1;33m')SSH is now key-only. PROVE IT before the 10-minute automatic revert:$(printf '\033[0m')
    In a NEW terminal (keep this one open):
      ssh -t $admin@$host sudo $SERVER_DIR/install.sh --confirm-ssh
    If that login fails, do nothing: the change undoes itself in 10 minutes.

EOF
  if [[ $INTERACTIVE -eq 1 ]]; then
    local waited=0
    while [[ -f "$SSH_PENDING" && $waited -lt 600 ]]; do sleep 5; waited=$((waited + 5)); printf '.'; done; echo
    if [[ -f "$ETC/ssh-hardening-confirmed" ]]; then step_ok "SSH: key-only, no root login (confirmed from a second session)"
    else step_warn "SSH hardening was NOT confirmed and has been reverted (password login unchanged). Re-run to try again"; fi
  else
    step_warn "SSH hardening applied but NOT yet confirmed: run the --confirm-ssh line above within 10 minutes or it reverts"
  fi
}

confirm_ssh() {
  [[ -f "$SSH_PENDING" ]] || { [[ -f "$ETC/ssh-hardening-confirmed" ]] && { echo "SSH hardening already confirmed."; exit 0; }; die "no SSH change is waiting for confirmation (or it already reverted: re-run install.sh)"; }
  local me; me="$(ssh_session || true)"
  [[ -n "$me" ]] || die "run this from a NEW ssh session (that is the point: it proves key login works), not the console"
  [[ "$me" != "$(cat "$SSH_PENDING")" ]] || die "this is the same session that ran install.sh: open a NEW one"
  have_systemd && systemctl stop panda-ssh-revert.timer panda-ssh-revert.service >/dev/null 2>&1 || true
  install -d -m 755 "$ETC"; date -Is >"$ETC/ssh-hardening-confirmed"; rm -f "$SSH_PENDING"
  echo "SSH hardening confirmed and kept: key-only logins, no root login. You can close this session."
}

# ======================================================================================
# 5. configuration + secrets
# ======================================================================================
ask() { # var prompt
  local v=""
  [[ $INTERACTIVE -eq 1 ]] || return 1
  read -r -p "$2: " v </dev/tty
  printf -v "$1" '%s' "$v"
}

configure() {
  log "Configuration (server/.env)"
  [[ -f .env ]] || { cp .env.example .env; chmod 600 .env; }
  chmod 600 .env
  local d="${PANDA_DOMAIN:-$(env_get PANDA_DOMAIN)}" e="${ACME_EMAIL:-$(env_get ACME_EMAIL)}"
  # .env.example ships placeholders; ask unless given explicitly
  if [[ -z "${PANDA_DOMAIN:-}" && ! -f "$ETC/installed" ]]; then ask d "Public name of this server [${d:-remote.pandatechs.com}]" && d="${d:-remote.pandatechs.com}" || true; fi
  [[ -n "$d" ]] || die "PANDA_DOMAIN is required"
  [[ "$d" =~ ^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]] || die "PANDA_DOMAIN '$d' is not a host name"
  if [[ -z "${ACME_EMAIL:-}" && ! -f "$ETC/installed" ]]; then ask e "E-mail for Let's Encrypt notices [${e:-}]" || true; e="${e:-$(env_get ACME_EMAIL)}"; fi
  [[ "$e" == *@*.* ]] || die "ACME_EMAIL is required (Let's Encrypt account e-mail)"
  set_env PANDA_DOMAIN "$d"; set_env ACME_EMAIL "$e"
  [[ -n "${TLS_MODE:-}" ]] && set_env TLS_MODE "\"$TLS_MODE\""

  # Admin UI allowlist: required; "none" = SSH tunnel only. Fail closed.
  local cidrs="${ADMIN_ALLOW_CIDRS:-$(env_get ADMIN_ALLOW_CIDRS)}"
  if [[ -z "$cidrs" ]]; then
    ask cidrs "Office/VPN public IP(s) allowed to open the admin UI (e.g. 203.0.113.10), or 'none' for SSH-tunnel only" || true
  fi
  [[ -n "$cidrs" ]] || die "ADMIN_ALLOW_CIDRS is empty. Set your office public IP(s), e.g. ADMIN_ALLOW_CIDRS=\"203.0.113.10/32\", or ADMIN_ALLOW_CIDRS=none for SSH-tunnel-only admin access. Nothing was opened."
  ADMIN_ALLOW_CIDRS_CANDIDATE="$cidrs" bash scripts/admin-allow.sh --check >/dev/null || die "ADMIN_ALLOW_CIDRS='$cidrs' is invalid (see above). Nothing was changed."
  set_env ADMIN_ALLOW_CIDRS "\"$cidrs\""
  [[ -n "${OPS_ALLOW_CIDRS:-}" ]] && set_env OPS_ALLOW_CIDRS "\"$OPS_ALLOW_CIDRS\""

  # Secrets: generated once, never regenerated.
  NEW_SECRETS=0
  [[ -n "$(env_get PANDA_SVC_ADMIN_PASSWORD)" ]] || { set_env PANDA_SVC_ADMIN_PASSWORD "$(rand 32)"; NEW_SECRETS=1; }
  if [[ -z "$(env_get BACKUP_AGE_RECIPIENTS)" ]]; then
    log "Creating the backup encryption key pair"
    [[ -f "$BACKUP_KEY_FILE" ]] || ( umask 077; age-keygen -o "$BACKUP_KEY_FILE" 2>/dev/null )
    set_env BACKUP_AGE_RECIPIENTS "\"$(age-keygen -y "$BACKUP_KEY_FILE")\""
    NEW_SECRETS=1
  fi
  set -a; . ./.env; set +a
  step_ok "configuration: $PANDA_DOMAIN, admin UI: $(ADMIN_ALLOW_CIDRS_CANDIDATE="$cidrs" bash scripts/admin-allow.sh --check 2>&1 | head -n1 | sed 's/^ADMIN_ALLOW_CIDRS //')"
}

# ======================================================================================
# host files (shared with --converge): dirs, allowlist, units, ops + deploy users
# ======================================================================================
prepare_dirs() {
  install -d -m 700 data data/keys     # data/keys: created if missing, contents never touched
  install -d -m 750 -o root -g 65534 data/api
  install -d -m 700 -o 65534 -g 65534 data/audit
  install -d -m 755 data/caddy data/caddy/logs data/caddy-config data/caddy-allow.d
  install -d -m 700 data/deploy data/deploy/releases
  install -d -m 755 -o 65534 -g 65534 data/branding   # portal logo/favicon (panda-brand), never reset by re-runs
  install -d -m 755 "$REPO_DIR/portal/downloads" "$REPO_DIR/portal/downloads/releases"
  bash scripts/admin-allow.sh >/dev/null 2>&1 || step_warn "ADMIN_ALLOW_CIDRS invalid: admin UI CLOSED until fixed (scripts/admin-allow.sh)"
}

ensure_user() { # name
  id "$1" >/dev/null 2>&1 && return
  command -v useradd >/dev/null || return 1
  useradd --system --create-home --shell /bin/sh "$1"
}

deploy_user() {
  ensure_user "$DEPLOY_USER" || { step_warn "cannot create $DEPLOY_USER"; return; }
  local h; h="$(getent passwd "$DEPLOY_USER" | cut -d: -f6)"
  install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$h/.ssh"
  [[ -f "$h/.ssh/authorized_keys" ]] || install -m 600 -o "$DEPLOY_USER" -g "$DEPLOY_USER" /dev/null "$h/.ssh/authorized_keys"
  chown -R "$DEPLOY_USER:$DEPLOY_USER" "$REPO_DIR/portal/downloads"
}

ops_user() {
  install -d -m 755 "$ETC"
  printf '# written by install.sh\nSERVER_DIR=%s\n' "$SERVER_DIR" >"$ETC/ops.conf"
  install -m 755 -o root -g root ops/panda-ops /usr/local/sbin/panda-ops
  ensure_user "$OPS_USER" || { step_warn "cannot create $OPS_USER"; return; }
  local h; h="$(getent passwd "$OPS_USER" | cut -d: -f6)"
  install -d -m 700 -o "$OPS_USER" -g "$OPS_USER" "$h/.ssh"
  [[ -f "$h/.ssh/authorized_keys" ]] || install -m 600 -o "$OPS_USER" -g "$OPS_USER" /dev/null "$h/.ssh/authorized_keys"
  passwd -l "$OPS_USER" >/dev/null 2>&1 || true
  local sud; sud="$(mktemp)"
  cat >"$sud" <<EOF
# Panda Remote ops watcher (install.sh). pandaops may run ONE program as root:
# /usr/local/sbin/panda-ops, which only offers fixed, sanitized subcommands.
Defaults:$OPS_USER !requiretty, env_reset, secure_path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
$OPS_USER ALL=(root) NOPASSWD: /usr/local/sbin/panda-ops, /usr/local/sbin/panda-ops *
EOF
  if visudo -cf "$sud" >/dev/null 2>&1; then install -m 440 "$sud" /etc/sudoers.d/panda-remote-ops; else step_fail "sudoers for $OPS_USER did not validate"; fi
  rm -f "$sud"
}

install_units() {
  have_systemd || { step_warn "no systemd: timers not installed"; return; }
  local unit
  for unit in "$SERVER_DIR"/systemd/*.service "$SERVER_DIR"/systemd/*.timer; do
    sed "s|@SERVER_DIR@|$SERVER_DIR|g" "$unit" >"/etc/systemd/system/$(basename "$unit")"
  done
  systemctl daemon-reload
  systemctl enable --now panda-remote-healthcheck.timer panda-remote-audit-prune.timer panda-remote-backup.timer \
    panda-remote-release-prune.timer >/dev/null
}

host_files() { prepare_dirs; deploy_user; ops_user; install_units; }

# ======================================================================================
# 6. stack + accounts
# ======================================================================================
start_stack() {
  log "Starting containers"
  docker compose pull -q
  docker compose up -d --remove-orphans
  for _ in $(seq 1 60); do [[ -s data/keys/id_ed25519.pub ]] && break; sleep 1; done
  [[ -s data/keys/id_ed25519.pub ]] || die "hbbs did not create data/keys/id_ed25519.pub (docker compose logs hbbs)"
  chmod 600 data/keys/id_ed25519
  PUBKEY="$(cat data/keys/id_ed25519.pub)"
  # rustdesk-api reads the public key at start
  if [[ ! -f "$ETC/installed" ]]; then docker compose restart api >/dev/null; fi
  step_ok "containers running; server key present"
}

accounts() {
  ADMIN_PW=""; NEW_ADMIN=0
  if [[ -f "$SECRETS_FILE" ]]; then ADMIN_PW="$(sed -n 's/^ADMIN_PASSWORD=//p' "$SECRETS_FILE")"; fi
  if [[ -z "$ADMIN_PW" && -f "$LEGACY_ADMIN_FILE" ]]; then ADMIN_PW="$(sed -n 's/^Password: //p' "$LEGACY_ADMIN_FILE")"; fi
  for _ in $(seq 1 30); do docker compose exec -T api true 2>/dev/null && break; sleep 1; done
  if [[ -z "$ADMIN_PW" ]]; then
    log "Setting the rustdesk-api admin password"
    sleep 3
    ADMIN_PW="$(rand 24)"
    docker compose exec -T api ./apimain reset-admin-pwd "$ADMIN_PW" >/dev/null
    NEW_ADMIN=1
  fi
  docker compose up -d audit >/dev/null
  for _ in $(seq 1 20); do docker compose exec -T audit true 2>/dev/null && break; sleep 1; done
  local out="" tries=0
  # rustdesk-api creates its admin on first start; on a slow first boot a reset can land
  # before that and be lost, so a NEW install repeats reset + bootstrap a few times.
  while :; do
    if out="$(docker compose exec -T -e PANDA_SVC_ADMIN_USER=admin -e PANDA_SVC_ADMIN_PASSWORD="$ADMIN_PW" \
        -e PANDA_SVC_TARGET_PASSWORD="$(env_get PANDA_SVC_ADMIN_PASSWORD)" -e PANDA_OPERATOR=install.sh \
        audit python3 /app/panda_admin.py bootstrap 2>&1)"; then
      step_ok "service account panda-svc ready"; break
    fi
    tries=$((tries + 1))
    if [[ $NEW_ADMIN -eq 1 && $tries -lt 6 ]]; then
      sleep 5; docker compose exec -T api ./apimain reset-admin-pwd "$ADMIN_PW" >/dev/null 2>&1 || true; continue
    fi
    step_fail "panda-svc bootstrap failed: $(tail -n1 <<<"$out" | cut -c1-160) (admin password changed in the UI? update ADMIN_PASSWORD in $SECRETS_FILE and re-run)"
    break
  done
  docker compose up -d audit >/dev/null
  write_secrets
}

write_secrets() {
  local tmp; tmp="$(mktemp)"; chmod 600 "$tmp"
  {
    echo "# Panda Remote secrets: root only (install.sh). Store a copy in your password manager."
    echo "# Re-running install.sh keeps these values. If you change the admin password in the"
    echo "# admin UI, update ADMIN_PASSWORD here so repairs can re-check the service account."
    echo "UPDATED=$(date -Is)"
    echo "ADMIN_URL=https://$PANDA_DOMAIN/_admin/"
    echo "ADMIN_USER=admin"
    echo "ADMIN_PASSWORD=$ADMIN_PW"
    echo "SERVICE_ACCOUNT=panda-svc (password: PANDA_SVC_ADMIN_PASSWORD in $SERVER_DIR/.env)"
    echo "SERVER_PUBLIC_KEY=$PUBKEY"
    echo "BACKUP_PUBLIC_KEY=$(env_get BACKUP_AGE_RECIPIENTS)"
    echo "BACKUP_PRIVATE_KEY_FILE=$BACKUP_KEY_FILE (move OFF this server, see docs/server-deploy.md)"
    echo "DATABASES=SQLite files under $SERVER_DIR/data (no database passwords exist)"
  } >"$tmp"
  mv -f "$tmp" "$SECRETS_FILE"
  rm -f "$LEGACY_ADMIN_FILE"
}

verify() {
  log "Verifying"
  local out
  sleep 5
  if out="$(./healthcheck.sh 2>&1)"; then step_ok "healthcheck"
  else
    sleep 20
    if out="$(./healthcheck.sh 2>&1)"; then step_ok "healthcheck"
    else step_fail "healthcheck: $(sed 's/\x1b\[[0-9;]*m//g' <<<"$out" | grep FAIL | sed 's/^ *FAIL *//' | head -n 5 | tr '\n' ';')"; fi
  fi
  if out="$(python3 ops/smoke_connect.py --host 127.0.0.1 --key-file data/keys/id_ed25519.pub --state data/deploy/smoke-peer.json 2>&1)"; then
    step_ok "connection smoke test ($(tail -n1 <<<"$out" | sed 's/^smoke_connect: //'))"
  else
    step_fail "connection smoke test: $(grep FAIL <<<"$out" | head -n 3 | tr '\n' ';')"
  fi
}

summary() {
  local r fails=0
  echo
  printf '\033[1m%s\033[0m\n' "Panda Remote install summary ($(date -Is))"
  for r in "${RESULTS[@]}"; do
    case "${r%%|*}" in
      PASS) printf '  \033[32mPASS\033[0m  %s\n' "${r#*|}";;
      WARN) printf '  \033[33mWARN\033[0m  %s\n' "${r#*|}";;
      FAIL) printf '  \033[31mFAIL\033[0m  %s\n' "${r#*|}"; fails=$((fails + 1));;
    esac
  done
  echo
  if [[ $fails -gt 0 ]]; then
    printf '\033[1;31mRESULT: FAIL (%d)\033[0m  Fix the items above and re-run this script (it is safe to re-run).\n' "$fails"
  else
    printf '\033[1;32mRESULT: PASS\033[0m\n'
  fi
  cat <<EOF

  Portal:        https://$PANDA_DOMAIN/
  Admin UI:      https://$PANDA_DOMAIN/_admin/  ($(bash scripts/admin-allow.sh --check 2>&1 | head -n1 | sed 's/^ADMIN_ALLOW_CIDRS //'))
                 or SSH tunnel: ssh -L 8081:127.0.0.1:8081 <you>@$PANDA_DOMAIN -> http://localhost:8081/_admin/
  Secrets:       $SECRETS_FILE (root only)
EOF
  if [[ $NEW_ADMIN -eq 1 || ${NEW_SECRETS:-0} -eq 1 ]]; then
    cat <<EOF

  $(printf '\033[1;33m')SHOWN ONCE (also in $SECRETS_FILE):$(printf '\033[0m')
    Admin login:        admin / $ADMIN_PW
    Server public key:  $PUBKEY      -> GitHub secret PANDA_RS_PUB_KEY
EOF
  else
    echo "  Server public key: $PUBKEY"
  fi
  if [[ -f "$BACKUP_KEY_FILE" ]]; then
    cat <<EOF

  $(printf '\033[1;33m')BACKUP KEY: move it off this server$(printf '\033[0m')
    sudo cat $BACKUP_KEY_FILE      # into your password manager + an offline USB stick
    sudo $SERVER_DIR/scripts/backup.sh && sudo $SERVER_DIR/scripts/restore.sh --verify \\
         "\$(ls -1t /var/backups/panda-remote/*.tar.age | head -n1)" $BACKUP_KEY_FILE
    sudo shred -u $BACKUP_KEY_FILE
EOF
  fi
  cat <<EOF

  Next steps (docs/SETH-CHECKLIST.md):
    - Admin UI: change the admin password, create group 'technicians' + your technicians
    - CI publishing key:  sudo $SERVER_DIR/scripts/add-deploy-key.sh "ssh-ed25519 AAAA... panda-remote-ci"
    - Ops watcher key:    sudo $SERVER_DIR/scripts/add-ops-key.sh "ssh-ed25519 AAAA... panda-ops"
EOF
  [[ $fails -eq 0 ]]
}

# ======================================================================================
# uninstall / reset
# ======================================================================================
uninstall() {
  local reset=$1 dom phrase typed
  dom="$(env_get PANDA_DOMAIN)"; dom="${dom:-panda-remote}"
  phrase="$([[ $reset -eq 1 ]] && echo "RESET $dom" || echo "UNINSTALL $dom")"
  cat <<EOF
$(printf '\033[1;31m')This will $([[ $reset -eq 1 ]] && echo "RESET" || echo "UNINSTALL") Panda Remote on this server.$(printf '\033[0m')
  - an encrypted backup is taken first (/var/backups/panda-remote)
  - the stack is stopped and removed; timers, the pandaops/pandadeploy users and panda-ops are removed
  - Panda Remote firewall rules (80, 443, 21115-21119) are removed; SSH hardening and fail2ban stay
EOF
  if [[ $reset -eq 1 ]]; then
    echo "  - data/ (KEY PAIR, address books, audit log) and .env are MOVED to *.reset-<time> (not deleted)"
    echo "  - the next install creates a NEW server key: every client must be rebuilt, every unattended PC reinstalled"
  else
    echo "  - data/ (key pair, address books, audit log), .env and backups are KEPT"
  fi
  if [[ "${CONFIRM:-}" == "$phrase" ]]; then typed="$phrase"
  elif [[ $INTERACTIVE -eq 1 ]]; then read -r -p "Type '$phrase' to continue: " typed </dev/tty
  else die "non-interactive: set CONFIRM='$phrase'"; fi
  [[ "$typed" == "$phrase" ]] || die "confirmation did not match; nothing changed"
  if [[ -f .env ]] && [[ -n "$(env_get BACKUP_AGE_RECIPIENTS)" ]] && [[ -d data/keys ]]; then
    bash scripts/backup.sh --tag "pre-$([[ $reset -eq 1 ]] && echo reset || echo uninstall)" || { [[ -n "${FORCE:-}" ]] || die "backup failed; nothing changed (FORCE=1 to continue without)"; }
  else
    [[ -n "${FORCE:-}" ]] || die "cannot take a backup (no .env / backup key); nothing changed (FORCE=1 to continue)"
  fi
  docker compose down --remove-orphans || true
  if have_systemd; then
    systemctl disable --now panda-remote-healthcheck.timer panda-remote-audit-prune.timer panda-remote-backup.timer \
      panda-remote-release-prune.timer >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/panda-remote-*.service /etc/systemd/system/panda-remote-*.timer
    systemctl daemon-reload
  fi
  rm -f /usr/local/sbin/panda-ops /etc/sudoers.d/panda-remote-ops "$ETC/ops.conf" "$ETC/installed"
  for u in "$OPS_USER" "$DEPLOY_USER"; do id "$u" >/dev/null 2>&1 && userdel -r "$u" >/dev/null 2>&1 || true; done
  if command -v ufw >/dev/null; then
    for rule in 80/tcp 443/tcp 443/udp 21115:21119/tcp 21116/udp; do ufw --force delete allow "$rule" >/dev/null 2>&1 || true; done
  fi
  if [[ $reset -eq 1 ]]; then
    local ts; ts="$(date +%Y%m%d-%H%M%S)"
    [[ -d data ]] && mv data "data.reset-$ts"
    [[ -f .env ]] && mv .env ".env.reset-$ts"
    [[ -f "$SECRETS_FILE" ]] && mv "$SECRETS_FILE" "$SECRETS_FILE.reset-$ts"
    echo "Reset done. Old state: $SERVER_DIR/data.reset-$ts, .env.reset-$ts. Run install.sh to start fresh."
  else
    echo "Uninstalled. Kept: $SERVER_DIR/data (keys!), .env, $SECRETS_FILE, /var/backups/panda-remote. Re-run install.sh to restore service."
  fi
}

# ======================================================================================
case "$MODE" in
  preflight)
    if preflight; then echo "preflight: PASS"; else echo "preflight: FAIL"; fi
    for r in "${RESULTS[@]}"; do printf '  %s  %s\n' "${r%%|*}" "${r#*|}"; done
    exit 0;;
  confirm-ssh) confirm_ssh; exit 0;;
  converge)
    [[ -f .env ]] || die "--converge needs an existing server/.env (run a full install first)"
    host_files; exit 0;;
  uninstall) uninstall 0; exit 0;;
  reset) uninstall 1; exit 0;;
esac

log "Preflight"
command -v ss >/dev/null || true
if ! preflight; then
  for r in "${RESULTS[@]}"; do printf '  %s  %s\n' "${r%%|*}" "${r#*|}"; done
  die "preflight failed: nothing was installed. Fix the FAIL items above and re-run."
fi
install_packages
configure
# DNS could not be checked before the domain was known
if [[ -z "${PANDA_DOMAIN_CHECKED:-}" ]] && ! grep -q "^PASS|DNS:" <<<"$(printf '%s\n' "${RESULTS[@]}")" \
   && [[ -z "${TLS_MODE:-}" && -z "${SKIP_DNS_CHECK:-}" ]]; then
  saved=("${RESULTS[@]}"); RESULTS=()
  preflight >/dev/null 2>&1 || { for r in "${RESULTS[@]}"; do printf '  %s  %s\n' "${r%%|*}" "${r#*|}"; done; die "preflight failed for $PANDA_DOMAIN (see above). Nothing started."; }
  dns="$(printf '%s\n' "${RESULTS[@]}" | grep '|DNS' || true)"; RESULTS=("${saved[@]}"); [[ -n "$dns" ]] && RESULTS+=("$dns")
fi
host_hardening
firewall
host_files
start_stack
accounts
install -d -m 755 "$ETC"; date -Is >"$ETC/installed"
harden_ssh
verify
summary
