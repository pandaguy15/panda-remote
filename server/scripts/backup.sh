#!/usr/bin/env bash
# Daily ENCRYPTED backup of everything needed to rebuild the server:
#   data/keys            server key pair (losing it orphans every deployed client)
#   rustdeskapi.db       technicians, address books (device passwords), groups
#   audit.db + events    session log, unattended enrollment state, hash chain
#   .env                 configuration and service-account password
#   caddy                TLS certificates + ACME account
#   branding             portal logo/favicon set + change history (panda-brand)
#
# Output: $BACKUP_DIR/panda-remote-YYYY-MM-DD[THHMMSS-tag].tar.age (age-encrypted, 0600)
# Encrypted to BACKUP_AGE_RECIPIENTS (public keys, set in .env by install.sh). Once the
# identity (private key) file has been moved off the server, the server cannot decrypt
# its own backups: a stolen backup or a stolen VM does not expose the keys. Plaintext
# only exists in a private tmpfs directory while the archive is built.
#
# Optional off-box copy (recommended): BACKUP_RSYNC_TARGET=user@nas:/backups/panda-remote/
# (ssh key BACKUP_SSH_KEY, default /root/.ssh/panda-backup). Restore: scripts/restore.sh.
#
#   sudo server/scripts/backup.sh [--tag pre-update]
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ -f .env ]]; then set -a; . ./.env; set +a; fi
DEST="${BACKUP_DIR:-/var/backups/panda-remote}"; KEEP="${BACKUP_KEEP:-30}"
TAG=""; [[ "${1:-}" == "--tag" && -n "${2:-}" ]] && TAG="-$2"

command -v age >/dev/null || { echo "backup: 'age' not installed (apt install age)" >&2; exit 1; }
read -r -a RCPT <<<"${BACKUP_AGE_RECIPIENTS:-}"
[[ ${#RCPT[@]} -gt 0 ]] || { echo "backup: BACKUP_AGE_RECIPIENTS is empty in .env; refusing to write an unencrypted backup (re-run install.sh)" >&2; exit 1; }
ARGS=()
for r in "${RCPT[@]}"; do
  [[ "$r" == age1* || "$r" == ssh-* ]] || { echo "backup: bad recipient '$r'" >&2; exit 1; }
  ARGS+=(-r "$r")
done

install -d -m 700 "$DEST"
SHM=/dev/shm; [[ -d $SHM && -w $SHM ]] || SHM="${TMPDIR:-/tmp}"
TMP="$(mktemp -d "$SHM/panda-backup.XXXXXX")"; chmod 700 "$TMP"
trap 'rm -rf "$TMP"' EXIT
umask 077

mkdir -p "$TMP/b"
cp -a data/keys "$TMP/b/keys"
[[ -f data/api/rustdeskapi.db ]] && sqlite3 data/api/rustdeskapi.db ".backup '$TMP/b/rustdeskapi.db'"
if [[ -f data/audit/audit.db ]]; then
  mkdir -p "$TMP/b/audit"
  sqlite3 data/audit/audit.db ".backup '$TMP/b/audit/audit.db'"
  cp -a data/audit/events-*.jsonl "$TMP/b/audit/" 2>/dev/null || true
fi
[[ -f .env ]] && cp .env "$TMP/b/env"
[[ -d data/caddy ]] && tar -C data --exclude='caddy/logs' -cf "$TMP/b/caddy.tar" caddy
# portal branding (live logo/favicon + history); staging = unsaved previews, not needed
[[ -d data/branding ]] && tar -C data --exclude='branding/staging' -cf "$TMP/b/branding.tar" branding
{
  echo "created=$(date -Is)"
  echo "host=$(hostname -f 2>/dev/null || hostname)"
  echo "repo_commit=$(git -C .. rev-parse --short HEAD 2>/dev/null || echo unknown)"
  echo "server_pubkey=$(cat data/keys/id_ed25519.pub 2>/dev/null)"
} >"$TMP/b/MANIFEST"
( cd "$TMP/b" && find . -type f ! -name SHA256SUMS -exec sha256sum {} + >SHA256SUMS )

STAMP="$(date +%F)"; [[ -n "$TAG" ]] && STAMP="$(date +%FT%H%M%S)$TAG"
OUT="$DEST/panda-remote-$STAMP.tar.age"
tar -C "$TMP/b" -cf - . | age "${ARGS[@]}" -o "$OUT.partial"
mv -f "$OUT.partial" "$OUT"
chmod 600 "$OUT"
echo "backup written: $OUT ($(du -h "$OUT" | cut -f1), encrypted to ${#RCPT[@]} recipient(s))"

if [[ -n "${BACKUP_RSYNC_TARGET:-}" ]]; then
  KEY="${BACKUP_SSH_KEY:-/root/.ssh/panda-backup}"
  if rsync -t -e "ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" "$OUT" "$BACKUP_RSYNC_TARGET"; then
    echo "copied off-box: $BACKUP_RSYNC_TARGET"
  else
    echo "backup: OFF-BOX COPY FAILED ($BACKUP_RSYNC_TARGET)" >&2; exit 2
  fi
fi

# Daily backups rotate (BACKUP_KEEP); tagged ones (pre-update, manual) are kept 90 days.
find "$DEST" -maxdepth 1 -name 'panda-remote-????-??-??.tar.age' -printf '%T@ %p\n' 2>/dev/null | sort -rn |
  tail -n +"$((KEEP + 1))" | cut -d' ' -f2- | xargs -r rm -f || true
find "$DEST" -maxdepth 1 -name 'panda-remote-*T*.tar.age' -mtime +90 -delete 2>/dev/null || true
if compgen -G "$DEST/panda-remote-*.tar.gz" >/dev/null; then
  echo "backup: WARNING unencrypted pre-v0.6.0 archives (*.tar.gz, contain the private key) are still in $DEST; delete them once the encrypted backups are verified" >&2
fi
