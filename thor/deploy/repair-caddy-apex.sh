#!/bin/sh
# Restore the documented apex redirect without replacing other virtual hosts.
set -eu

config=${1:-/etc/caddy/Caddyfile}
old='respond "domain retired - use www.metaflowing.com" 404'
count=$(grep -F -c "$old" "$config" || true)
if [ "$count" != 2 ]; then
    printf 'Expected exactly two retired-apex rules, found %s; no changes made.\n' "$count" >&2
    exit 1
fi

backup=$(mktemp "${config}.before-apex-redirect.XXXXXX")
candidate=$(mktemp "${config}.apex-redirect.XXXXXX")
cp -p "$config" "$backup"
sed 's/respond "domain retired - use www.metaflowing.com" 404/redir https:\/\/www.metaflowing.com{uri} 308/' "$config" > "$candidate"
caddy validate --config "$candidate" --adapter caddyfile
diff -u "$config" "$candidate" || [ "$?" -eq 1 ]

# Refuse to overwrite a concurrent operator's configuration change.
cmp -s "$config" "$backup" || {
    printf 'Configuration changed during validation; no changes made.\n' >&2
    exit 1
}
cp "$candidate" "$config"
if ! caddy reload --config "$config" --adapter caddyfile; then
    cp -p "$backup" "$config"
    caddy reload --config "$config" --adapter caddyfile
    printf 'Reload failed; restored %s\n' "$backup" >&2
    exit 1
fi
printf 'Apex redirect reloaded. Backup: %s\n' "$backup"
