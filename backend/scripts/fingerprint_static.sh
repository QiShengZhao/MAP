#!/usr/bin/env bash
# 静态资源指纹化：为 app/static 下的 js/css 生成内容哈希副本
# （auth.abc123.js），并把三个入口 HTML 的引用改写为哈希文件名。
# CDN（Cloudflare）按 URL 缓存且会覆盖源站 Cache-Control，只有新 URL
# 才能保证用户永远拿到最新文件；HTML 入口由源站 no-cache 保证新鲜。
# 幂等：仓库中 HTML 始终引用原始文件名（api.js），哈希副本与引用改写
# 仅在 Docker 构建期生成；已带哈希后缀的文件/引用一律跳过。
# 用法：bash scripts/fingerprint_static.sh   （CI 构建镜像时自动执行）
set -euo pipefail
cd "$(dirname "$0")/../app/static"

is_hashed() {  # 文件名主干以 .<8位hex> 结尾即视为已哈希
  [[ "$(basename "$1")" =~ \.[0-9a-f]{8}\.[a-z]+$ ]]
}

# 1. 为原始文件生成哈希副本（跳过已哈希文件，保证幂等）
for f in js/*.js css/*.css; do
  is_hashed "$f" && continue
  h=$(md5sum "$f" | cut -c1-8)
  base="${f%.*}"
  ext="${f##*.}"
  cp "$f" "${base}.${h}.${ext}"
done

# 2. 改写入口 HTML 中的原始引用（/js/api.js → /js/api.<hash>.js）
#    只匹配主干不含点的文件名，已哈希引用自动跳过
for html in admin/index.html desktop/index.html site/index.html; do
  [ -f "$html" ] || continue
  while read -r ref; do
    [ -n "$ref" ] || continue
    plain="${ref%%\?*}"                 # /js/auth.js
    file=".${plain}"                    # ./js/auth.js
    [ -f "$file" ] || continue
    h=$(md5sum "$file" | cut -c1-8)
    base="${plain%.*}"
    ext="${plain##*.}"
    hashed="${base}.${h}.${ext}"        # /js/auth.abc123.js
    python3 - "$html" "$ref" "$hashed" <<'EOF'
import re, sys
path, old, new = sys.argv[1], sys.argv[2], sys.argv[3]
src = open(path).read()
open(path, "w").write(re.sub(re.escape(old) + r'(\?[^"\']*)?', new, src))
EOF
  done < <(grep -oE '"/(js|css)/[A-Za-z0-9_-]+\.(js|css)(\?[^"]*)?"' "$html" | tr -d '"')
done

echo "fingerprint done:"
grep -ohE '/(js|css)/[^"]+\.(js|css)' admin/index.html desktop/index.html site/index.html 2>/dev/null | sort -u | head -20
