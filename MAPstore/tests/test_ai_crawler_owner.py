"""Catalog crawler classification/analytics belongs to Commerce, not Thor."""

import ast
import importlib
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse


ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "MAPstore/services/shop_catalog"


def _module():
    return importlib.import_module("MAPstore.services.shop_catalog.ai_crawler")


def test_catalog_crawler_source_and_image_are_commerce_owned():
    module = _module()
    tree = ast.parse(Path(module.__file__).read_text())
    names = [node.module or "" for node in ast.walk(tree)
             if isinstance(node, ast.ImportFrom)]
    names += [alias.name for node in ast.walk(tree)
              if isinstance(node, ast.Import) for alias in node.names]
    assert not any(name == "thor" or name.startswith(("thor.", "thor.core"))
                   for name in names)
    for name in ("main.py", "seo.py"):
        assert "from MAPstore.services.shop_catalog.ai_crawler import" in (
            CATALOG / name).read_text()
        assert "from thor.platform.infra.ai_crawler import" not in (
            CATALOG / name).read_text()
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "COPY thor/platform/infra/ai_crawler.py" not in dockerfile
    assert "COPY MAPstore/services/shop_catalog MAPstore/services/shop_catalog" in dockerfile


def test_commerce_crawler_ua_and_middleware_contract(monkeypatch):
    crawler = _module()
    monkeypatch.delenv("GA_MEASUREMENT_ID", raising=False)
    monkeypatch.delenv("GA_API_SECRET", raising=False)
    assert crawler.detect_ai_crawler("GPTBot/1.0") == "GPTBot"
    assert crawler.detect_ai_crawler("Google-Extended Googlebot") == "Google-Extended"
    assert crawler.detect_ai_crawler("Chrome/120") is None
    app = FastAPI()
    app.add_middleware(crawler.AICrawlerMiddleware)

    @app.get("/echo")
    async def echo(request: Request):
        return JSONResponse({"crawler": getattr(request.state, "ai_crawler_name", None)})

    client = TestClient(app)
    bot = client.get("/echo", headers={"User-Agent": "GPTBot/1.0"})
    assert bot.status_code == 200
    assert bot.json()["crawler"] == "GPTBot"
    assert bot.headers["X-AI-Crawler-Detected"] == "true"
    browser = client.get("/echo", headers={"User-Agent": "Chrome/120"})
    assert browser.status_code == 200
    assert browser.json()["crawler"] is None
    assert "X-AI-Crawler-Detected" not in browser.headers


def test_commerce_ga_credentials_ignore_generic_thor_environment(monkeypatch):
    crawler = _module()
    monkeypatch.setenv("GA_MEASUREMENT_ID", "G-thor")
    monkeypatch.setenv("GA_API_SECRET", "thor-secret")
    monkeypatch.setattr(crawler.settings, "COMMERCE_GA_MEASUREMENT_ID", "G-commerce")
    monkeypatch.setattr(crawler.settings, "COMMERCE_GA_API_SECRET", "commerce-secret")

    assert crawler._ga_credentials() == ("G-commerce", "commerce-secret")


async def test_commerce_crawler_ga_no_credentials_is_noop(monkeypatch):
    crawler = _module()
    monkeypatch.setattr(crawler.settings, "COMMERCE_GA_MEASUREMENT_ID", "")
    monkeypatch.setattr(crawler.settings, "COMMERCE_GA_API_SECRET", "")
    await crawler.send_ga_crawler_event("GPTBot", "/store/", "GET", 200, 3.0)


async def test_commerce_crawler_ga_failure_never_logs_secret(monkeypatch, caplog):
    crawler = _module()
    monkeypatch.setattr(crawler.settings, "COMMERCE_GA_MEASUREMENT_ID", "G-test")
    monkeypatch.setattr(crawler.settings, "COMMERCE_GA_API_SECRET", "secret-marker-not-for-log")

    class FailingClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            raise RuntimeError("request with secret-marker-not-for-log failed")

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", FailingClient)
    with caplog.at_level(logging.DEBUG, logger="ai_crawler"):
        await crawler.send_ga_crawler_event("GPTBot", "/store/", "GET", 200, 3.0)
    assert "secret-marker-not-for-log" not in caplog.text
