#!/bin/bash
# shop 子域白屏修复：rewrite -> redir 307
sed -i "s|rewrite / /store/|redir / /store/ 307|" /etc/caddy/Caddyfile
echo "=== 修改后 ==="
grep -n "store/" /etc/caddy/Caddyfile
echo "=== validate ==="
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile > /tmp/caddy_val2.txt 2>&1
tail -1 /tmp/caddy_val2.txt
echo "=== reload ==="
systemctl reload caddy
sleep 2
systemctl is-active caddy
echo "=== 验证 307 ==="
curl -s -o /dev/null -w "shop-root: %{http_code} -> %{redirect_url}\n" -m 15 https://shop.metaflowing.com/
curl -s -o /dev/null -w "shop-store: %{http_code}\n" -L -m 20 https://shop.metaflowing.com/
curl -s -o /dev/null -w "shop-asset: %{http_code}\n" -m 15 "https://shop.metaflowing.com/store/assets/index.html" 2>/dev/null || true
