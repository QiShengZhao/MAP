#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "usage: $0 BACKUP.dump SCRATCH_DATABASE_URL" >&2
  exit 2
fi

dump="$1"
scratch_url="$2"
test -f "$dump"
test -f "$dump.sha256"
sha256sum --check "$dump.sha256"

# This URL must identify a disposable drill database.  Production-like names
# are rejected so the script cannot accidentally overwrite the live store.
case "$scratch_url" in
  *drill*|*restore_test*|*scratch*) ;;
  *) echo "scratch database URL must contain drill, restore_test, or scratch" >&2; exit 2 ;;
esac

pg_restore --clean --if-exists --no-owner --no-acl --dbname="$scratch_url" "$dump"
psql "$scratch_url" -v ON_ERROR_STOP=1 -c 'select 1' >/dev/null
echo "restore drill passed: $dump"
