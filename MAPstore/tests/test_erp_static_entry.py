"""The desktop ERP bundle must be served by its Commerce-owned service."""

import re
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient


@pytest.mark.asyncio
async def test_erp_service_serves_entry_deep_links_and_assets():
    from MAPstore.services.shop_erp.main import app

    async with AsyncClient(transport=ASGITransport(app=app),
                           base_url="http://testserver") as client:
        redirect = await client.get("/erp", follow_redirects=False)
        assert redirect.status_code == 307
        assert redirect.headers["location"] == "/erp/"

        entry = await client.get("/erp/")
        deep_link = await client.get("/erp/orders")
        assert entry.status_code == deep_link.status_code == 200
        assert 'id="root"' in entry.text
        assert deep_link.text == entry.text

        head = await client.head("/erp/orders")
        assert head.status_code == 200
        assert head.content == b""
        for response in (entry, deep_link, head):
            assert response.headers["cache-control"] == "no-cache"

        match = re.search(r'(/erp/assets/index-[^"\']+\.js)', entry.text)
        assert match, "ERP entry bundle not referenced"
        asset = await client.get(match.group(1))
        assert asset.status_code == 200
        assert "no-cache" not in asset.headers.get("cache-control", "")
        assert "javascript" in asset.headers["content-type"]
        assert asset.content != entry.content


@pytest.mark.asyncio
async def test_erp_service_does_not_fallback_for_missing_assets_or_traversal():
    from MAPstore.services.shop_erp.main import app

    async with AsyncClient(transport=ASGITransport(app=app),
                           base_url="http://testserver") as client:
        missing = await client.get("/erp/assets/missing.js")
        assert missing.status_code == 404
        traversal = await client.get("/erp/%2e%2e/README.md")
        assert traversal.status_code == 404


def test_erp_image_packages_its_own_static_bundle():
    root = Path(__file__).resolve().parents[2]
    dockerfile = (root / "MAPstore/services/Dockerfile.microservice").read_text()
    erp_stage = dockerfile.split("FROM shop_runtime AS shop_erp\n", 1)[1].split(
        "FROM ${SERVICE} AS final", 1,
    )[0]
    assert "COPY MAPstore/static/erp /srv/backend/MAPstore/static/erp" in erp_stage.splitlines()
    assert "RUN test -s /srv/backend/MAPstore/static/erp/index.html" in erp_stage.splitlines()
