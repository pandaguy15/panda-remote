#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Tag a tested server-side fix on main with the next PATCH version:  ops/release-server-fix.sh "what was fixed"
#
# Server-only fixes get server-vX.Y.Z tags (not vX.Y.Z): the client build workflow runs
# on v* tags and would build and PUBLISH a new client to the portal. Numbers are shared
# with client releases (the next one after server-v0.7.2 is v0.7.3 or server-v0.7.3).
# Refuses unless: on main, clean tree, the change is server-side, and the full test
# suite passes for exactly this commit. Prints the new tag. Does not push.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
MSG="${1:?usage: release-server-fix.sh \"what was fixed\"}"
[[ "$(git branch --show-current)" == main ]] || { echo "not on main" >&2; exit 1; }
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "uncommitted changes to tracked files (commit docs/ops-log.md and reports first)" >&2; exit 1; }
last="$(git tag -l 'v*' 'server-v*' | sed 's/^server-//' | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -n1)"
[[ -n "$last" ]] || { echo "no version tag yet" >&2; exit 1; }
prev_tag="$(git describe --tags --abbrev=0 --match 'v*' --match 'server-v*')"
class="$(ops/classify-change.sh "$prev_tag..HEAD" | sed -n 1p)"
case "$class" in
  server) ;;
  docs) echo "only docs changed since $prev_tag: nothing to release" >&2; exit 1;;
  *) echo "change since $prev_tag is '$class'-side: client changes are never tagged by the watcher (docs/PENDING-CLIENT-RELEASE.md)" >&2; exit 1;;
esac
server/tests/run-all.sh
IFS=. read -r ma mi pa <<<"${last#v}"
tag="server-v$ma.$mi.$((pa + 1))"
git tag -a "$tag" -m "Panda Remote server $tag: $MSG"
echo "$tag"
