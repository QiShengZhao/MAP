#!/usr/bin/env bash
# 静态资源指纹化：为 app/static 下的 js/css 生成内容哈希副本
# （auth.abc123.js），并把三个入口 HTML 的引用改写为哈希文件名。
# CDN（Cloudflare）按 URL 缓存且会覆盖源站 Cache-Control，只有新 URL
# 才能保证用户永远拿到最新文件；HTML 入口由源站 no-cache 保证新鲜。
# 用法：bash scripts/fingerprint_static.sh   （CI 构建镜像时自动执行）
set -euo pipefail
cd "$(dirname "$0")/../app/static"

# 1. 生成哈希副本（保留原文件：哈希文件名在构建期才确定，HTML 引用需改写）
for f in js/*.js css/*.css; do
  h=$(md5sum "$f" | cut -c1-8)
  base="${f%.*}"
  ext="${f##*.}"
  cp "$f" "${base}.${h}.${ext}"
done

# 2. 改写入口 HTML 中的 /js/*.js 与 /css/*.css 引用（去掉旧 ?v= 参数）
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
    # sed 安全替换：整段引用（含可能的 ?v= 查询串）→ 哈希文件名
    python3 - "$html" "$ref" "$hashed" <<'EOF'
import re, sys
path, old, new = sys.argv[1], sys.argv[2], sys.argv[3]
src = open(path).read()
old_esc = re.escape(old)
open(path, "w").write(re.sub(old_esc + r'(\?[^"\']*)?', new, src))
EOF
  done < <(grep -oE '"/(js|css)/[^"?]+\.(js|css)(\?[^"]*)?"' "$html" | tr -d '"')
done

# 3. 清理无引用的旧哈希副本（避免镜像无限膨胀）
for f in js/*.*.*.js css/*.*.*.css; do
  [ -f "$f" ] || continue
  name=$(basename "$f")
  grep -qr "$name" admin/index.html desktop/index.html site/index.html || rm "$f"
done

echo "fingerprint done:"
ls js/*.min.* 2>/dev/null || true
grep -ohE '/(js|css)/[^"]+\.(js|css)' admin/index.html desktop/index.html site/index.html | sort -u | head -20
