#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "usage: $0 DATABASE_URL OUTPUT_DIR" >&2
  exit 2
fi

database_url="$1"
output_dir="$2"
mkdir -p "$output_dir"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
dump="$output_dir/shop-$stamp.dump"
manifest="$dump.sha256"

pg_dump --format=custom --no-owner --no-acl --file="$dump" "$database_url"
sha256sum "$dump" > "$manifest"
chmod 600 "$dump" "$manifest"
echo "$dump"
