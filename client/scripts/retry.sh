#!/usr/bin/env bash
# retry.sh TRIES SLEEP_SECONDS COMMAND...  — re-run a network step (cargo fetch, flutter
# pub get) that failed on a transient GitHub/crates.io error (TLS timeouts happen).
set -uo pipefail
tries="$1"; pause="$2"; shift 2
for ((i = 1; i <= tries; i++)); do
  "$@" && exit 0
  rc=$?
  ((i < tries)) && { echo "retry.sh: '$*' failed (exit $rc), attempt $i/$tries; retrying in ${pause}s" >&2; sleep "$pause"; }
done
echo "retry.sh: '$*' failed $tries times" >&2
exit "$rc"
