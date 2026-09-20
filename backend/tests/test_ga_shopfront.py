"""商城前台真人流量 GA 埋点测试：
client-config 注入 GA_MEASUREMENT_ID + ga_ai_crawler_gtag_snippet 输出、
CSP 条件放行 Google 统计域名。

旧版静态页 /shopfront/ 已下线；GA 引导块随旧页移除，CSP / client-config
注入（新版 React 前台共用）仍在测试范围内。"""
import pytest
from fastapi.testclient import TestClient

from thor_platform.config import settings
from thor.platform.main import app
from thor.security import hardening


def _client_config(monkeypatch, ga_id=""):
    monkeypatch.setattr(settings, "GA_MEASUREMENT_ID", ga_id)
    return TestClient(app).get("/client-config.js")


def test_client_config_injects_ga_snippet(monkeypatch):
    r = _client_config(monkeypatch, "G-TEST123")
    assert r.status_code == 200
    assert r.headers.get("Cache-Control") == "no-store"
    body = r.text
    assert 'window.GA_MEASUREMENT_ID = "G-TEST123";' in body
    # 注入 ga_ai_crawler_gtag_snippet("Human") 的输出（AICrawler 同构事件）
    assert "window.SF_PAGEVIEW_EVENT" in body
    assert "AICrawler" in body and "Human" in body
    # 原有 API_BASE 注入不受影响
    assert "window.API_BASE" in body


def test_client_config_no_ga_no_snippet(monkeypatch):
    r = _client_config(monkeypatch, "")
    assert r.status_code == 200
    body = r.text
    assert 'window.GA_MEASUREMENT_ID = "";' in body
    assert "SF_PAGEVIEW_EVENT" not in body


def test_store_entry_served_without_legacy_ga_bootstrap(monkeypatch):
    """新前台 /store/ 由 React SPA 承载：不挂载旧静态页的 GA 引导块
    （client-config 注入的 SF_PAGEVIEW_EVENT 由前台脚本自行调用）。"""
    monkeypatch.setattr(settings, "GA_MEASUREMENT_ID", "G-TEST123")
    from MAPstore.services.shop_catalog.main import app as catalog_app
    r = TestClient(catalog_app).get(
        "/store/", headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    assert r.status_code == 200
    assert 'id="root"' in r.text
    assert "application/ld+json" in r.text      # 原有 JSON-LD 注入不受影响


def test_csp_allows_ga_origins_only_when_configured(monkeypatch):
    monkeypatch.setattr(settings, "GA_MEASUREMENT_ID", "G-TEST123")
    csp = hardening._csp()
    assert "https://www.googletagmanager.com" in csp
    assert "https://www.google-analytics.com" in csp
    assert "https://stats.g.doubleclick.net" in csp
    # 原有限制不因 GA 配置而放宽
    assert "frame-ancestors 'none'" in csp
    monkeypatch.setattr(settings, "GA_MEASUREMENT_ID", "")
    csp_off = hardening._csp()
    assert "googletagmanager.com" not in csp_off
    assert "google-analytics.com" not in csp_off


def test_csp_directives_are_unique(monkeypatch):
    """CSP 同名 directive 只有首次出现生效，重复声明会被浏览器整条忽略——
    放行新源必须并入既有 directive，不能追加第二条。"""
    for ga in ("G-TEST123", ""):
        monkeypatch.setattr(settings, "GA_MEASUREMENT_ID", ga)
        names = [p.strip().split(" ")[0] for p in hardening._csp().split(";")]
        assert len(names) == len(set(names)), f"CSP 存在重复 directive: {names}"


def test_csp_allows_google_fonts():
    """/store/ React 前台的 Noto Serif SC 等字体来自 Google Fonts，
    未放行则 CSP 拦截样式表与字体文件，页面降级为系统字体。"""
    csp = hardening._csp()
    style = next(p for p in csp.split(";") if p.strip().startswith("style-src"))
    font = next(p for p in csp.split(";") if p.strip().startswith("font-src"))
    assert "https://fonts.googleapis.com" in style
    assert "https://fonts.gstatic.com" in font
