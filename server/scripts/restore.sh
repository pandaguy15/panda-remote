#!/usr/bin/env bash
# Restore a Panda Remote server from an encrypted backup (scripts/backup.sh).
#
#   sudo server/scripts/restore.sh BACKUP.tar.age IDENTITY_FILE [--keys-only] [--with-env] [--yes]
#   sudo server/scripts/restore.sh --verify BACKUP.tar.age IDENTITY_FILE
#
#   BACKUP.tar.age   e.g. /var/backups/panda-remote/panda-remote-2027-01-31.tar.age
#   IDENTITY_FILE    the age private key you stored offline (panda-remote-backup-key.txt)
#   --verify         decrypt and check every file's checksum, change nothing
#   --keys-only      restore only data/keys (rebuilt VM, keep its fresh database)
#   --with-env       also restore server/.env (otherwise written as .env.restored to diff)
#
# What it does: decrypts into a private tmpfs dir, verifies SHA256SUMS, stops the stack,
# moves the current data/ aside to data.pre-restore-<time>/ (nothing is deleted), puts
# the backup in place with the right owners/permissions, starts the stack and runs the
# healthcheck. On a NEW VM: run install.sh first (same PANDA_DOMAIN), then this script.
set -euo pipefail
die() { echo "restore: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "run as root"
SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$SERVER_DIR"

VERIFY=0; KEYS_ONLY=0; WITH_ENV=0; YES=0; POS=()
for a in "$@"; do
  case "$a" in
    --verify) VERIFY=1;; --keys-only) KEYS_ONLY=1;; --with-env) WITH_ENV=1;; --yes) YES=1;;
    -*) die "unknown option $a";; *) POS+=("$a");;
  esac
done
[[ ${#POS[@]} -eq 2 ]] || die "usage: restore.sh [--verify] BACKUP.tar.age IDENTITY_FILE [--keys-only] [--with-env] [--yes]"
BK="${POS[0]}"; ID="${POS[1]}"
[[ -f "$BK" ]] || die "no such backup: $BK"
[[ -f "$ID" ]] || die "no such identity file: $ID"
command -v age >/dev/null || die "'age' not installed (apt install age)"

SHM=/dev/shm; [[ -d $SHM && -w $SHM ]] || SHM=/tmp
TMP="$(mktemp -d "$SHM/panda-restore.XXXXXX")"; chmod 700 "$TMP"
trap 'rm -rf "$TMP"' EXIT
umask 077
age -d -i "$ID" "$BK" | tar -C "$TMP" -xf - || die "decryption failed (wrong identity file?)"
( cd "$TMP" && sha256sum -c --quiet SHA256SUMS ) || die "checksum mismatch: backup is damaged"
echo "backup OK:"; sed 's/^/  /' "$TMP/MANIFEST"
[[ -s "$TMP/keys/id_ed25519" && -s "$TMP/keys/id_ed25519.pub" ]] || die "backup has no key pair"
if [[ $VERIFY -eq 1 ]]; then echo "verify only: nothing changed"; exit 0; fi

CUR="$(cat data/keys/id_ed25519.pub 2>/dev/null || true)"
NEW="$(cat "$TMP/keys/id_ed25519.pub")"
echo
echo "current server key: ${CUR:-<none>}"
echo "backup server key:  $NEW"
[[ -n "$CUR" && "$CUR" != "$NEW" ]] && echo "NOTE: keys differ. Clients in the field use the BACKUP key; restoring it is what reconnects them."
if [[ $YES -ne 1 ]]; then
  read -r -p "Stop the stack and restore $([[ $KEYS_ONLY -eq 1 ]] && echo 'the key pair' || echo 'keys + databases + certificates')? [y/N] " ans
  [[ "$ans" == [yY]* ]] || die "aborted"
fi

TS="$(date +%Y%m%d-%H%M%S)"
docker compose down
install -d -m 700 "data.pre-restore-$TS"
cp -a data/keys "data.pre-restore-$TS/keys" 2>/dev/null || true
rm -rf data/keys; install -d -m 700 data/keys
cp -a "$TMP/keys/." data/keys/; chmod 600 data/keys/id_ed25519; chmod 644 data/keys/id_ed25519.pub

if [[ $KEYS_ONLY -eq 0 ]]; then
  for d in api audit caddy branding; do [[ -d data/$d ]] && cp -a "data/$d" "data.pre-restore-$TS/$d"; done
  if [[ -f "$TMP/rustdeskapi.db" ]]; then
    install -d -m 750 -o root -g 65534 data/api
    rm -f data/api/rustdeskapi.db data/api/rustdeskapi.db-wal data/api/rustdeskapi.db-shm
    install -m 640 -o root -g 65534 "$TMP/rustdeskapi.db" data/api/rustdeskapi.db
  fi
  if [[ -d "$TMP/audit" ]]; then
    install -d -m 700 -o 65534 -g 65534 data/audit
    rm -f data/audit/audit.db data/audit/audit.db-wal data/audit/audit.db-shm data/audit/events-*.jsonl
    cp -a "$TMP/audit/." data/audit/; chown -R 65534:65534 data/audit
  fi
  [[ -f "$TMP/caddy.tar" ]] && { rm -rf data/caddy; tar -C data -xf "$TMP/caddy.tar"; install -d -m 755 data/caddy/logs; }
  [[ -f "$TMP/branding.tar" ]] && { rm -rf data/branding; tar -C data -xf "$TMP/branding.tar"; chown -R 65534:65534 data/branding; }
fi
if [[ -f "$TMP/env" ]]; then
  if [[ $WITH_ENV -eq 1 ]]; then
    [[ -f .env ]] && cp -a .env "data.pre-restore-$TS/env"
    install -m 600 "$TMP/env" .env
    echo ".env restored (previous copy in data.pre-restore-$TS/env)"
  else
    install -m 600 "$TMP/env" .env.restored
    echo "backup .env written to server/.env.restored; compare: diff server/.env server/.env.restored"
  fi
fi

scripts/admin-allow.sh || true
docker compose up -d --remove-orphans
sleep 10
./healthcheck.sh || echo "restore: healthcheck reported problems (TLS can take a minute)"
echo
echo "Restored from $(basename "$BK"). Previous data kept in $SERVER_DIR/data.pre-restore-$TS (delete when satisfied)."
echo "Server public key now: $(cat data/keys/id_ed25519.pub)"
