#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Classify a change for the fix loop:  ops/classify-change.sh [RANGE]   (default: last deployed tag..HEAD)
#
#   server  only server-side files (server/, portal/, ops/, server CI): may auto-deploy
#   client  anything that changes the program on customer machines (client/, installer,
#           the client build workflow): build + test + merge, NEVER tag/publish;
#           record it in docs/PENDING-CLIENT-RELEASE.md and alert Seth
#   both    client and server files: deploy only after splitting, or treat as client
#   docs    nothing that runs (docs/, README): commit, no deploy needed
# Prints the class on the first line, then the files per class.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
RANGE="${1:-$(git describe --tags --abbrev=0 --match 'v*' --match 'server-v*' 2>/dev/null || git rev-list --max-parents=0 HEAD | tail -n1)..HEAD}"
files="$(git diff --name-only "$RANGE")"
client="$(grep -E '^(client/|\.github/workflows/client-build\.yml$)' <<<"$files" || true)"
server="$(grep -E '^(server/|portal/|ops/|\.github/workflows/(server-ci|secret-scan)\.yml$)' <<<"$files" || true)"
other="$(grep -vE '^(client/|server/|portal/|ops/|docs/|README\.md$|NOTICE$|LICENSE$|\.github/)' <<<"$files" | grep . || true)"
if [[ -n "$client" && -n "$server" ]]; then echo both
elif [[ -n "$client" ]]; then echo client
elif [[ -n "$server" || -n "$other" ]]; then echo server
else echo docs; fi
[[ -n "$client" ]] && { echo "# client-side:"; sed 's/^/  /' <<<"$client"; }
[[ -n "$server" ]] && { echo "# server-side:"; sed 's/^/  /' <<<"$server"; }
[[ -n "$other" ]] && { echo "# other (treated as server-side):"; sed 's/^/  /' <<<"$other"; }
exit 0
