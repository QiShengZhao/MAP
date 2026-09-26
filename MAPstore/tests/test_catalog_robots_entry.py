"""Catalog must serve its own robots policy through the Commerce image."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[2]


def test_catalog_serves_commerce_robots_get_and_head():
    from MAPstore.services.shop_catalog.seo import router

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    response = client.get("/robots.txt")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "Sitemap: /sitemap.xml" in response.text
    assert "User-agent: GPTBot" in response.text

    head = client.head("/robots.txt")
    assert head.status_code == 200
    assert head.content == b""


def test_catalog_image_packages_commerce_robots_policy():
    assert (ROOT / "MAPstore/static/robots.txt").is_file()
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    catalog = dockerfile.split("FROM shop_runtime AS shop_catalog\n", 1)[1].split(
        "FROM shop_runtime AS shop_order\n", 1)[0]
    assert "COPY MAPstore/static/robots.txt /srv/backend/MAPstore/static/robots.txt" in catalog
