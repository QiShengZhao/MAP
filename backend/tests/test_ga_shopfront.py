"""shopfront 真人流量 GA 埋点测试：
client-config 注入 GA_MEASUREMENT_ID + ga_ai_crawler_gtag_snippet 输出、
/ shopfront 静态首页挂载 gtag 引导块、CSP 条件放行 Google 统计域名。
"""
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.security import hardening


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


def test_shopfront_browser_includes_ga_bootstrap(monkeypatch):
    monkeypatch.setattr(settings, "GA_MEASUREMENT_ID", "G-TEST123")
    r = TestClient(app).get("/shopfront/",
                            headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    assert r.status_code == 200
    html = r.text
    assert "/client-config.js" in html        # 配置注入脚本已挂载
    assert "SFTrackPageView" in html          # gtag 初始化引导块存在
    assert "googletagmanager.com" in html     # gtag.js 异步加载
    assert "application/ld+json" in html      # 原有 JSON-LD 注入不受影响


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
