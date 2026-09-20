"""AI 爬虫监控埋点测试：检测函数 + AICrawlerMiddleware 集成。"""
import logging
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from thor.platform.infra.ai_crawler import AICrawlerMiddleware, detect_ai_crawler, ga_ai_crawler_gtag_snippet


def _make_app():
    app = FastAPI()
    app.add_middleware(AICrawlerMiddleware)

    @app.get("/echo")
    async def echo(request: Request):
        return JSONResponse({
            "is_ai_crawler": getattr(request.state, "is_ai_crawler", False),
            "ai_crawler_name": getattr(request.state, "ai_crawler_name", None),
        })

    return app


def test_detect_ai_crawler_variants():
    assert detect_ai_crawler("Mozilla/5.0 GPTBot/1.0") == "GPTBot"
    assert detect_ai_crawler("ClaudeBot/1.0") == "ClaudeBot"
    assert detect_ai_crawler("Mozilla/5.0 (compatible; Googlebot/2.1)") == "Googlebot"
    # 最长匹配优先：Google-Extended 优先于 Googlebot
    assert detect_ai_crawler("Google-Extended/1.0") == "Google-Extended"
    assert detect_ai_crawler("Mozilla/5.0 Chrome/120") is None
    assert detect_ai_crawler(None) is None
    assert detect_ai_crawler("") is None


def test_middleware_marks_ai_crawler_and_header(caplog):
    client = TestClient(_make_app())
    with caplog.at_level(logging.INFO, logger="ai_crawler"):
        r = client.get("/echo", headers={"User-Agent": "GPTBot/1.0"})
    assert r.status_code == 200
    body = r.json()
    assert body["is_ai_crawler"] is True
    assert body["ai_crawler_name"] == "GPTBot"
    # 响应头仅在识别为爬虫时添加
    assert r.headers.get("X-AI-Crawler-Detected") == "true"
    # 日志记录：路径/状态码/爬虫名
    assert any("ai_crawler hit" in rec.message and "GPTBot" in rec.message
               for rec in caplog.records)


def test_middleware_no_header_for_normal_browser(caplog):
    client = TestClient(_make_app())
    with caplog.at_level(logging.INFO, logger="ai_crawler"):
        r = client.get("/echo", headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    assert r.status_code == 200
    assert r.json()["is_ai_crawler"] is False
    assert "X-AI-Crawler-Detected" not in r.headers
    # 普通浏览器不应有爬虫日志
    assert not any("ai_crawler hit" in rec.message
                   for rec in caplog.records)


def test_ga_gtag_snippet_format():
    snippet = ga_ai_crawler_gtag_snippet("GPTBot")
    assert "AICrawler" in snippet and "PageView" in snippet and "GPTBot" in snippet
