"""#35：静态资源指纹 — 构建后 hashed_files>0，HTML 引用带 hash。"""
import hashlib
import re
import shutil
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


def _hash8(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()[:8]


def test_fingerprint_script_produces_hashed_copies(tmp_path, monkeypatch):
    """模拟 fingerprint：为 js/css 生成 .<hash>. 副本并写 manifest。"""
    root = tmp_path / "static"
    (root / "js").mkdir(parents=True)
    (root / "css").mkdir(parents=True)
    (root / "admin").mkdir()
    js = root / "js" / "api.js"
    css = root / "css" / "console.css"
    js.write_text("console.log(1)", encoding="utf-8")
    css.write_text("body{}", encoding="utf-8")
    html = root / "admin" / "index.html"
    html.write_text(
        '<script src="/js/api.js"></script>'
        '<link href="/css/console.css">', encoding="utf-8")

    from thor.platform.platform_services.static_fingerprint import fingerprint_static
    manifest = fingerprint_static(root)
    assert manifest["hashed_files"] >= 2
    assert any(p.endswith(".js") and re.search(r"\.[0-9a-f]{8}\.js$", p)
               for p in manifest["files"])
    out = html.read_text(encoding="utf-8")
    assert re.search(r"/js/api\.[0-9a-f]{8}\.js", out)
    assert re.search(r"/css/console\.[0-9a-f]{8}\.css", out)
    assert (root / "asset-manifest.json").is_file()


def test_cache_control_immutable_for_hashed_assets():
    """中间件规则：带内容哈希的静态 URL 应走长缓存 immutable。"""
    from thor.platform.platform_services.static_fingerprint import cache_control_for_path
    assert "immutable" in cache_control_for_path("/js/api.abcdef12.js")
    assert "no-cache" in cache_control_for_path("/admin/index.html")
    assert "no-cache" in cache_control_for_path("/js/api.js")
