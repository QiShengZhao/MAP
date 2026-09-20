#!/usr/bin/env bash
# 静态资源指纹化：为平台与 MAPstore 静态目录下的 js/css 生成内容哈希副本
# （auth.abc123.js），并把入口 HTML 的引用改写为哈希文件名。
# CDN（Cloudflare）按 URL 缓存且会覆盖源站 Cache-Control，只有新 URL
# 才能保证用户永远拿到最新文件；HTML 入口由源站 no-cache 保证新鲜。
# 幂等：仓库中 HTML 始终引用原始文件名（api.js），哈希副本与引用改写
# 仅在 Docker 构建期生成；已带哈希后缀的文件/引用一律跳过。
# 用法：bash scripts/fingerprint_static.sh   （CI 构建镜像时自动执行）
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHONPATH="${PYTHONPATH:-.}" python3 - <<'PY'
from pathlib import Path
from app.platform_services.static_fingerprint import fingerprint_static
repo_root = Path("..").resolve()
for root in (repo_root / "thor/platform/static", repo_root / "MAPstore/static"):
    m = fingerprint_static(root)
    print(f"fingerprint done: root={root} hashed_files={m['hashed_files']}")
    for p in m["files"][:20]:
        print(" ", p)
PY
