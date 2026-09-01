"""批次 D · D6 数据迁入迁出与店铺站点绑定。"""
import pytest
import json
from fastapi import HTTPException
from sqlalchemy import select

from MAPstore.backend.domain.d6_data_transfer import (
    DataExportJob, ShopSiteBinding)
from MAPstore.backend.domain.erp_models import ErpWebsiteSite
from MAPstore.runtime.auth import AuthContext
from MAPstore.services.shop_erp import data_transfer_api
from MAPstore.services.shop_erp.data_transfer import (
    _serialize_export, bind_site, default_site_for_shop, export_entities,
    import_products)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-d6"


class FakeCatalog:
    def __init__(self, products=None):
        self.products = list(products or [])
        self.refs = {}
        self.page_offsets = []

    async def import_products(self, *, tenant_id, source, rows, db=None):
        imported = []
        for row in rows:
            key = (tenant_id, source, row["external_id"])
            product = self.refs.get(key)
            if product is None:
                product = {**row, "id": f"product-{len(self.refs) + 1}",
                           "tenant_id": tenant_id, "active": True,
                           "currency": row.get("currency", "USD")}
                self.refs[key] = product
                self.products.append(product)
            else:
                product.update(row)
            imported.append(product)
        return {"products": imported}

    async def tenant_products_page(self, tenant_id, *, limit=200, offset=0,
                                   include_inactive=True, db=None):
        self.page_offsets.append(offset)
        rows = [row for row in self.products
                if row.get("tenant_id") == tenant_id]
        batch = rows[offset:offset + limit]
        return {"products": batch, "total": len(rows),
                "has_more": offset + len(batch) < len(rows)}


class FakeOrders:
    def __init__(self, rows):
        self.rows = list(rows)
        self.page_offsets = []

    async def tenant_orders_page(self, tenant_id, *, limit=100, offset=0,
                                 db=None):
        self.page_offsets.append(offset)
        rows = [row for row in self.rows
                if row.get("seller_tenant_id") == tenant_id]
        batch = rows[offset:offset + limit]
        return {"orders": batch, "total": len(rows),
                "has_more": offset + len(batch) < len(rows)}


class FakeStorage:
    def __init__(self, *, fail=False):
        self.fail = fail
        self.objects = {}

    async def put(self, key, data, mime="application/octet-stream"):
        if self.fail:
            raise OSError("storage unavailable")
        self.objects[key] = (data, mime)

    async def presigned_url(self, key, expires=3600):
        return f"https://download.invalid/{key}?expires={expires}"


async def test_import_is_idempotent_by_external_id(db_session):
    catalog = FakeCatalog()
    rows = [{"external_id": "shopify-1", "name": "Mug",
             "price_cents": 1200}]
    first = await import_products(
        db_session, tenant_id=TENANT, shop_id=TENANT, source="shopify",
        rows=rows, catalog=catalog)
    second = await import_products(
        db_session, tenant_id=TENANT, shop_id=TENANT, source="shopify",
        rows=rows, catalog=catalog)
    assert first.succeeded_rows == 1
    assert second.succeeded_rows == 1
    assert len(catalog.products) == 1
    assert len(catalog.refs) == 1


async def test_import_reports_missing_name(db_session):
    batch = await import_products(
        db_session, tenant_id=TENANT, shop_id=TENANT, source="csv",
        rows=[{"external_id": "x"}])
    assert batch.status == "failed"
    assert batch.failed_rows == 1
    assert batch.error_report[0]["error"] == "name is required"


async def test_export_products_is_versioned(db_session):
    catalog = FakeCatalog([{
        "id": "p1", "tenant_id": TENANT, "name": "Tea",
        "price_cents": 800, "currency": "USD", "active": True,
    }])
    storage = FakeStorage()
    job = await export_entities(
        db_session, tenant_id=TENANT, shop_id=TENANT,
        entity_type="products", fmt="json", version="v1",
        catalog=catalog, storage=storage)
    assert job.status == "succeeded"
    assert job.row_count == 1
    assert job.result_json["version"] == "v1"
    assert job.result_json["storage_written"] is True
    body, mime = storage.objects[job.file_key]
    assert b'"name":"Tea"' in body
    assert json.loads(body)["data"][0]["name"] == "Tea"
    assert "data" not in job.result_json
    assert mime.startswith("application/json")
    assert len(job.result_json["sha256"]) == 64


async def test_export_walks_every_catalog_and_order_page(db_session):
    products = [{"id": f"p-{index}", "tenant_id": TENANT,
                 "name": f"Product {index}", "active": True}
                for index in range(1_205)]
    catalog = FakeCatalog(products)
    storage = FakeStorage()
    product_job = await export_entities(
        db_session, tenant_id=TENANT, shop_id=TENANT,
        entity_type="products", catalog=catalog, storage=storage)
    assert product_job.status == "succeeded"
    assert product_job.row_count == 1_205
    assert catalog.page_offsets == [0, 500, 1000]

    order_rows = [{"id": f"o-{index}", "seller_tenant_id": TENANT,
                   "order_no": f"ORDER-{index}", "status": "paid",
                   "currency": "USD", "total_cents": index}
                  for index in range(205)]
    orders = FakeOrders(order_rows)
    order_job = await export_entities(
        db_session, tenant_id=TENANT, shop_id=TENANT,
        entity_type="orders", orders=orders, storage=storage)
    assert order_job.status == "succeeded"
    assert order_job.row_count == 205
    assert orders.page_offsets == [0, 100, 200]


async def test_export_fails_closed_when_object_storage_is_unavailable(db_session):
    catalog = FakeCatalog([{
        "id": "p1", "tenant_id": TENANT, "name": "Tea",
        "price_cents": 800, "currency": "USD", "active": True,
    }])
    job = await export_entities(
        db_session, tenant_id=TENANT, shop_id=TENANT,
        entity_type="products", fmt="csv", version="v1",
        catalog=catalog, storage=FakeStorage(fail=True))
    assert job.status == "failed"
    assert job.result_json["storage_written"] is False
    assert "object storage write failed" in job.error


async def test_csv_export_neutralizes_spreadsheet_formulas():
    body, mime = _serialize_export({"data": [{"name": "=HYPERLINK('x')"}]},
                                   "csv")
    assert mime.startswith("text/csv")
    assert "'=HYPERLINK" in body.decode("utf-8-sig")


async def test_download_export_is_short_lived_and_tenant_scoped(
        db_session, monkeypatch):
    job = DataExportJob(
        tenant_id=TENANT, shop_id=TENANT, entity_type="products",
        format="json", version="v1", status="succeeded",
        file_key=f"exports/{TENANT}/products-x.json",
        result_json={"sha256": "abc"})
    db_session.add(job)
    await db_session.flush()
    monkeypatch.setattr(data_transfer_api, "object_storage", FakeStorage())

    result = await data_transfer_api.download_export(
        job.id, AuthContext("user", TENANT, "admin"), db_session)
    assert result["expires_in"] == 300
    assert result["sha256"] == "abc"
    assert result["url"].startswith("https://download.invalid/")

    with pytest.raises(HTTPException) as exc:
        await data_transfer_api.download_export(
            job.id, AuthContext("other", "other-tenant", "admin"), db_session)
    assert exc.value.status_code == 404


async def test_bind_site_and_default_lookup(db_session):
    site_a = ErpWebsiteSite(
        tenant_id=TENANT, code="us", name="US", status="published")
    site_b = ErpWebsiteSite(
        tenant_id=TENANT, code="jp", name="JP", status="published")
    db_session.add_all([site_a, site_b])
    await db_session.flush()
    await bind_site(db_session, tenant_id=TENANT, shop_id=TENANT,
                    site_id=site_a.id, is_default=True)
    await bind_site(db_session, tenant_id=TENANT, shop_id=TENANT,
                    site_id=site_b.id, is_default=False)
    assert await default_site_for_shop(
        db_session, tenant_id=TENANT, shop_id=TENANT) == site_a.id
    rows = (await db_session.scalars(select(ShopSiteBinding).where(
        ShopSiteBinding.tenant_id == TENANT))).all()
    assert len(rows) == 2


async def test_bind_missing_site_is_rejected(db_session):
    with pytest.raises(ValueError, match="site not found"):
        await bind_site(db_session, tenant_id=TENANT, shop_id=TENANT,
                        site_id="missing", is_default=True)
