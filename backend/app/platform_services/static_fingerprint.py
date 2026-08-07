"""静态资源内容哈希指纹：构建期生成副本 + 改写 HTML 引用。

与 scripts/fingerprint_static.sh 同源逻辑，便于测试与 Windows 本地复现。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

_HASHED_RE = re.compile(r"\.[0-9a-f]{8}\.(js|css)$", re.I)
_REF_RE = re.compile(r'"(/(?:js|css)/[A-Za-z0-9_-]+\.(?:js|css))(\?[^"]*)?"')


def _hash8(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()[:8]


def is_hashed_name(name: str) -> bool:
    return bool(_HASHED_RE.search(name))


def cache_control_for_path(path: str) -> str:
    """哈希资源可长缓存；HTML / 未哈希源文件必须 revalidate。"""
    base = (path or "").split("?", 1)[0]
    if is_hashed_name(base):
        return "public, max-age=31536000, immutable"
    if base.endswith((".html", "/")) or base.endswith((".js", ".css")):
        return "no-cache, must-revalidate"
    return "no-cache, must-revalidate"


def fingerprint_static(static_root: Path | str) -> dict:
    """为 js/css 生成哈希副本，改写入口 HTML，写出 asset-manifest.json。"""
    root = Path(static_root)
    mapping: dict[str, str] = {}
    hashed_files = 0

    for sub in ("js", "css"):
        d = root / sub
        if not d.is_dir():
            continue
        for f in list(d.iterdir()):
            if not f.is_file() or f.suffix not in (".js", ".css"):
                continue
            if is_hashed_name(f.name):
                continue
            h = _hash8(f.read_bytes())
            dest = f.with_name(f"{f.stem}.{h}{f.suffix}")
            if not dest.exists():
                dest.write_bytes(f.read_bytes())
            plain = f"/{sub}/{f.name}"
            hashed = f"/{sub}/{dest.name}"
            mapping[plain] = hashed
            hashed_files += 1

    html_dirs = ("admin", "desktop", "site", "shopfront")
    for folder in html_dirs:
        html = root / folder / "index.html"
        if not html.is_file():
            continue
        src = html.read_text(encoding="utf-8")

        def repl(m: re.Match) -> str:
            plain = m.group(1)
            return f'"{mapping.get(plain, plain)}"'

        html.write_text(_REF_RE.sub(repl, src), encoding="utf-8")

    manifest = {
        "hashed_files": hashed_files,
        "files": sorted(mapping.values()),
        "mapping": mapping,
    }
    (root / "asset-manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return manifest
