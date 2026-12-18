#!/usr/bin/env bash
# Panda Remote server installer — fresh Ubuntu 24.04 VM.
#
#   sudo PANDA_DOMAIN=remote.pandatechs.com ACME_EMAIL=it@pandatechs.com ./server/install.sh
#
# Idempotent: safe to re-run after editing .env or pulling a new repo version.
# What it does:
#   1. installs Docker (Ubuntu archive packages), ufw, sqlite3, rsync
#   2. creates server/.env from .env.example (honouring PANDA_DOMAIN / ACME_EMAIL)
#   3. opens the firewall (22, 80, 443, 21115-21119/tcp, 21116/udp)
#   4. starts hbbs + hbbr (-k _), rustdesk-api, Caddy
#   5. prints the server PUBLIC key (goes into the GitHub secret PANDA_RS_PUB_KEY)
#   6. sets a random rustdesk-api admin password -> /root/panda-remote-admin.txt
#   7. creates the restricted 'pandadeploy' user CI uses to publish downloads
#   8. installs systemd timers: healthcheck (5 min), audit prune, encrypted backup and
#      release prune (daily)
# Also: validates ADMIN_ALLOW_CIDRS (fail-closed, scripts/admin-allow.sh) and, on the
# first run, creates the backup encryption key pair (/root/panda-remote-backup-key.txt;
# move it OFF the server, see the final message).
set -euo pipefail

log()  { printf '\033[1;31m[panda-remote]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root (sudo $0)"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
SERVER_DIR="$REPO_DIR/server"
DEPLOY_USER="${DEPLOY_USER:-pandadeploy}"
[[ -f "$SERVER_DIR/docker-compose.yml" ]] || die "run from a full checkout of the panda-remote repo (expected $SERVER_DIR/docker-compose.yml)"

# --- 0. OS check ---------------------------------------------------------------
. /etc/os-release
if [[ "${ID:-}" != "ubuntu" || "${VERSION_ID:-}" != "24.04" ]]; then
  warn "tested on Ubuntu 24.04; this is ${PRETTY_NAME:-unknown}. Continuing."
fi

# --- 1. packages -----------------------------------------------------------------
log "Installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq docker.io docker-compose-v2 ufw sqlite3 rsync curl jq openssl ca-certificates dnsutils age python3 git >/dev/null
systemctl enable --now docker >/dev/null

# Larger UDP buffers help hbbs under load (upstream recommendation).
cat >/etc/sysctl.d/90-panda-remote.conf <<'EOF'
net.core.rmem_max=52428800
net.core.wmem_max=52428800
EOF
sysctl -q --system || true

# --- 2. .env ----------------------------------------------------------------------
cd "$SERVER_DIR"
if [[ ! -f .env ]]; then
  log "Creating server/.env from .env.example"
  cp .env.example .env
  chmod 600 .env
fi
set_env() { # key value
  if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >>.env; fi
}
[[ -n "${PANDA_DOMAIN:-}" ]] && set_env PANDA_DOMAIN "$PANDA_DOMAIN"
[[ -n "${ACME_EMAIL:-}" ]] && set_env ACME_EMAIL "$ACME_EMAIL"
[[ -n "${ADMIN_ALLOW_CIDRS:-}" ]] && set_env ADMIN_ALLOW_CIDRS "\"$ADMIN_ALLOW_CIDRS\""
set -a; . ./.env; set +a
[[ -n "${PANDA_DOMAIN:-}" ]] || die "PANDA_DOMAIN is empty in server/.env"
# Backup encryption: age key pair. Only the PUBLIC recipient stays in .env.
BACKUP_KEY_FILE=/root/panda-remote-backup-key.txt
if ! grep -q '^BACKUP_AGE_RECIPIENTS=..' .env; then
  log "Creating the backup encryption key pair"
  ( umask 077; age-keygen -o "$BACKUP_KEY_FILE" 2>/dev/null )
  set_env BACKUP_AGE_RECIPIENTS "\"$(age-keygen -y "$BACKUP_KEY_FILE")\""
  set -a; . ./.env; set +a
fi
# Host time zone = audit/report time zone.
[[ -n "${TZ:-}" ]] && timedatectl set-timezone "$TZ" 2>/dev/null || true

# --- DNS sanity (warning only) ---------------------------------------------------
PUBLIC_IP="$(curl -fsS4 --max-time 5 https://api.ipify.org || true)"
DNS_IP="$(dig +short A "$PANDA_DOMAIN" | tail -n1 || true)"
if [[ -z "${TLS_MODE:-}" && -n "$PUBLIC_IP" && "$DNS_IP" != "$PUBLIC_IP" ]]; then
  warn "DNS A record for $PANDA_DOMAIN is '${DNS_IP:-<none>}' but this VM's public IP is $PUBLIC_IP."
  warn "Let's Encrypt will fail until the A record points here. Fix DNS, then re-run."
fi

# --- 3. firewall -------------------------------------------------------------------
log "Configuring ufw"
ufw --force default deny incoming >/dev/null
ufw --force default allow outgoing >/dev/null
ufw limit OpenSSH >/dev/null
ufw allow 80/tcp comment 'Panda Remote http->https + ACME' >/dev/null
ufw allow 443/tcp comment 'Panda Remote portal/api' >/dev/null
ufw allow 443/udp comment 'Panda Remote http3' >/dev/null
ufw allow 21115:21119/tcp comment 'Panda Remote hbbs/hbbr' >/dev/null
ufw allow 21116/udp comment 'Panda Remote hbbs' >/dev/null
ufw --force enable >/dev/null
# NOTE: Docker publishes ports via its own iptables chains, which bypass ufw.
# Only the ports listed in docker-compose.yml are published; the API (21114) is not.

# --- 4. data dirs + stack ----------------------------------------------------------
log "Preparing data directories"
install -d -m 700 data data/keys
# api data: readable (not writable) by panda-audit (uid/gid 65534) for unattended lookups
install -d -m 750 -o root -g 65534 data/api
install -d -m 700 -o 65534 -g 65534 data/audit
install -d -m 755 data/caddy data/caddy/logs data/caddy-config data/caddy-allow.d
install -d -m 700 data/deploy
install -d -m 755 "$REPO_DIR/portal/downloads" "$REPO_DIR/portal/downloads/releases"

# Admin UI allowlist: validated, fail-closed (invalid or empty = closed to the internet).
scripts/admin-allow.sh || warn "ADMIN_ALLOW_CIDRS is invalid: the admin UI is CLOSED until you fix it in server/.env and run scripts/admin-allow.sh"

log "Starting containers"
docker compose pull -q
docker compose up -d --remove-orphans

# --- 5. public key ------------------------------------------------------------------
log "Waiting for hbbs to create the server key pair"
for _ in $(seq 1 60); do [[ -s data/keys/id_ed25519.pub ]] && break; sleep 1; done
[[ -s data/keys/id_ed25519.pub ]] || die "hbbs did not create data/keys/id_ed25519.pub — check: docker compose logs hbbs"
chmod 600 data/keys/id_ed25519
PUBKEY="$(cat data/keys/id_ed25519.pub)"
# The API container reads the pub key at start; restart once the key exists.
docker compose restart api >/dev/null

# --- 6. admin password --------------------------------------------------------------
ADMIN_FILE=/root/panda-remote-admin.txt
if [[ ! -s "$ADMIN_FILE" ]]; then
  log "Setting rustdesk-api admin password"
  for _ in $(seq 1 30); do docker compose exec -T api true 2>/dev/null && break; sleep 1; done
  sleep 3   # let the API finish its first-run database migration
  ADMIN_PW="$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-20)"
  docker compose exec -T api ./apimain reset-admin-pwd "$ADMIN_PW" >/dev/null
  umask 077
  printf 'Panda Remote admin (rustdesk-api)\nURL:      https://%s/_admin/\nUser:     admin\nPassword: %s\n' \
    "$PANDA_DOMAIN" "$ADMIN_PW" >"$ADMIN_FILE"
fi

# --- 6b. service account for unattended enrollment (Phase 7) -----------------------
# panda-audit writes device passwords into the site address books through the
# rustdesk-api admin API as 'panda-svc' (its own admin account, so changing the human
# admin password never breaks enrollment).
if ! grep -q '^PANDA_SVC_ADMIN_PASSWORD=..' .env; then
  set_env PANDA_SVC_ADMIN_PASSWORD "$(openssl rand -base64 36 | tr -d '/+=' | cut -c1-32)"
fi
SVC_PW="$(sed -n 's/^PANDA_SVC_ADMIN_PASSWORD=//p' .env)"
ADMIN_PW="${ADMIN_PW:-$(sed -n 's/^Password: //p' "$ADMIN_FILE")}"
docker compose up -d audit >/dev/null
for _ in $(seq 1 20); do docker compose exec -T audit true 2>/dev/null && break; sleep 1; done
log "Ensuring rustdesk-api service account 'panda-svc'"
docker compose exec -T -e PANDA_SVC_ADMIN_USER=admin -e PANDA_SVC_ADMIN_PASSWORD="$ADMIN_PW" \
  -e PANDA_SVC_TARGET_PASSWORD="$SVC_PW" -e PANDA_OPERATOR=install.sh \
  audit python3 /app/panda_admin.py bootstrap || warn "panda-svc bootstrap failed — rerun install.sh"
docker compose up -d audit >/dev/null   # pick up PANDA_SVC_ADMIN_PASSWORD

# --- 7. restricted deploy user for CI ---------------------------------------------
if ! id "$DEPLOY_USER" >/dev/null 2>&1; then
  log "Creating restricted deploy user '$DEPLOY_USER'"
  useradd --system --create-home --shell /bin/bash "$DEPLOY_USER"
fi
install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "/home/$DEPLOY_USER/.ssh"
touch "/home/$DEPLOY_USER/.ssh/authorized_keys"
chown "$DEPLOY_USER:$DEPLOY_USER" "/home/$DEPLOY_USER/.ssh/authorized_keys"
chmod 600 "/home/$DEPLOY_USER/.ssh/authorized_keys"
chown -R "$DEPLOY_USER:$DEPLOY_USER" "$REPO_DIR/portal/downloads"
command -v rrsync >/dev/null || [[ -x /usr/share/doc/rsync/scripts/rrsync ]] || warn "rrsync not found; scripts/add-deploy-key.sh needs it"

# --- 8. systemd timers ----------------------------------------------------------------
log "Installing systemd timers"
for unit in "$SERVER_DIR"/systemd/*.service "$SERVER_DIR"/systemd/*.timer; do
  sed "s|@SERVER_DIR@|$SERVER_DIR|g" "$unit" >"/etc/systemd/system/$(basename "$unit")"
done
systemctl daemon-reload
systemctl enable --now panda-remote-healthcheck.timer panda-remote-audit-prune.timer panda-remote-backup.timer \
  panda-remote-release-prune.timer >/dev/null

# --- done ---------------------------------------------------------------------------
"$SERVER_DIR/healthcheck.sh" || warn "healthcheck reported problems (TLS can take a minute on first start)"

cat <<EOF

$(printf '\033[1;31m')Panda Remote server is up.$(printf '\033[0m')

  Portal:        https://$PANDA_DOMAIN/
  Admin UI:      $(scripts/admin-allow.sh --check 2>&1 | head -n1)
                 https://$PANDA_DOMAIN/_admin/ from those networks, or via SSH tunnel to this VM:
                 ssh -L 8081:127.0.0.1:8081 <you>@$PANDA_DOMAIN  ->  http://localhost:8081/_admin/
  Admin login:   see $ADMIN_FILE  (root-only)

  SERVER PUBLIC KEY — put this in GitHub secret PANDA_RS_PUB_KEY:

      $PUBKEY

  Back up $SERVER_DIR/data/keys/ somewhere safe. If the key pair is lost,
  every Panda Remote build must be rebuilt with the new public key.

  Next: authorize the CI publishing key:
      sudo $SERVER_DIR/scripts/add-deploy-key.sh "ssh-ed25519 AAAA... github-actions"

  Encrypted backups run nightly into /var/backups/panda-remote (scripts/backup.sh).
EOF
if [[ -f "$BACKUP_KEY_FILE" ]]; then
  cat <<EOF

$(printf '\033[1;33m')BACKUP KEY: DO THIS NOW$(printf '\033[0m')
  $BACKUP_KEY_FILE is the ONLY key that can decrypt the backups.
  1. Store its contents offline (password manager + USB stick):  sudo cat $BACKUP_KEY_FILE
  2. Prove a restore works:
       sudo $SERVER_DIR/scripts/backup.sh
       sudo $SERVER_DIR/scripts/restore.sh --verify "\$(ls -1t /var/backups/panda-remote/*.tar.age | head -n1)" $BACKUP_KEY_FILE
  3. Remove it from the server:  sudo shred -u $BACKUP_KEY_FILE
EOF
fi
