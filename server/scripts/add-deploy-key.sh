#!/usr/bin/env bash
# Authorize the GitHub Actions publishing key for the restricted deploy user.
# The key may ONLY rsync into portal/downloads (rrsync), no shell, no forwarding.
#
#   sudo ./scripts/add-deploy-key.sh "ssh-ed25519 AAAA... panda-remote-ci"
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
[[ $# -eq 1 && "$1" == ssh-* ]] || { echo "usage: $0 \"ssh-ed25519 AAAA... comment\"" >&2; exit 1; }

DEPLOY_USER="${DEPLOY_USER:-pandadeploy}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TARGET="$REPO_DIR/portal/downloads"
RRSYNC="$(command -v rrsync || echo /usr/share/doc/rsync/scripts/rrsync)"
[[ -x "$RRSYNC" ]] || { echo "rrsync not found (apt install rsync)" >&2; exit 1; }

AK="/home/$DEPLOY_USER/.ssh/authorized_keys"
LINE="command=\"$RRSYNC -wo $TARGET\",restrict $1"
if grep -qF "$1" "$AK" 2>/dev/null; then
  echo "key already present"
else
  echo "$LINE" >>"$AK"
  echo "added: $DEPLOY_USER may rsync (write-only) into $TARGET"
fi
