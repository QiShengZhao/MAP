import pytest
import yaml
from fastapi import HTTPException
from pathlib import Path

from MAPstore.core.config import settings
from MAPstore.runtime.catalog_client import CommerceCatalogClient

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.asyncio
async def test_product_snapshot_and_variants_are_dto_only(monkeypatch):
    client = CommerceCatalogClient()
    monkeypatch.setattr(settings, "COMMERCE_CATALOG_SERVICE_URL", "http://shop-catalog")
    calls = []

    async def call(method, path, **kwargs):
        calls.append((method, path, kwargs))
        if path.endswith("products-brief"):
            return {"products": [{"id": "p-1", "tenant_id": "t-1"}]}
        return {"variants": [{"id": "v-1", "product_id": "p-1"}]}

    monkeypatch.setattr(client, "_call", call)
    products = await client.products_brief(["p-1"])
    variants = await client.variants_brief(["p-1"])
    assert products["p-1"].tenant_id == "t-1"
    assert variants["p-1"][0].id == "v-1"
    assert calls == [
        ("POST", "/internal/catalog/products-brief", {"json": {"product_ids": ["p-1"]}}),
        ("POST", "/internal/catalog/variants-brief", {"json": {"product_ids": ["p-1"]}}),
    ]


@pytest.mark.asyncio
async def test_inventory_mutations_keep_owner_idempotency_payload(monkeypatch):
    client = CommerceCatalogClient()
    monkeypatch.setattr(settings, "COMMERCE_CATALOG_SERVICE_URL", "http://shop-catalog")
    calls = []

    async def call(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {"ok": True, "deduplicated": False}

    monkeypatch.setattr(client, "_call", call)
    result = await client.adjust_stock(
        [{"product_id": "p-1", "qty": 2}], tenant_id="t-1",
        idempotency_key="order-1")
    assert result["ok"] is True
    assert calls == [(
        "POST", "/internal/catalog/stock/adjust",
        {"json": {"tenant_id": "t-1", "lines": [{"product_id": "p-1", "qty": 2}],
                  "release": False, "idempotency_key": "order-1"}})]


@pytest.mark.asyncio
async def test_catalog_rpc_fails_closed_without_owner_url(monkeypatch):
    monkeypatch.setattr(settings, "COMMERCE_CATALOG_SERVICE_URL", "")
    with pytest.raises(HTTPException) as error:
        await CommerceCatalogClient().categories("tenant-1")
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_bundle_snapshot_fails_closed_without_owner_url(monkeypatch):
    monkeypatch.setattr(settings, "COMMERCE_CATALOG_SERVICE_URL", "")
    with pytest.raises(HTTPException) as error:
        await CommerceCatalogClient().bundle_snapshot(
            "bundle-1", 1, tenant_id="tenant-1")
    assert error.value.status_code == 503


def test_commerce_catalog_rpc_url_is_injected_to_consuming_services():
    expected = {
        "shop-order", "shop-support", "shop-erp",
    }
    for compose_name in ("docker-compose.yml", "docker-compose.shop.yml"):
        compose = yaml.safe_load((ROOT / compose_name).read_text())
        for service_name in expected:
            environment = compose["services"][service_name].get("environment", {})
            assert environment.get("COMMERCE_CATALOG_SERVICE_URL") == (
                "http://shop-catalog:8000")

    deployments = {
        doc.get("metadata", {}).get("name"): doc
        for doc in yaml.safe_load_all(
            (ROOT / "MAPstore/deploy/k8s-shop.yaml").read_text())
        if isinstance(doc, dict) and doc.get("kind") == "Deployment"
    }
    for service_name in expected:
        env = deployments[service_name]["spec"]["template"]["spec"][
            "containers"][0]["env"]
        values = {item["name"]: item.get("value") for item in env}
        assert values.get("COMMERCE_CATALOG_SERVICE_URL") == (
            "http://shop-catalog:8000")
