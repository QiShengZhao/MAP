"""批次 D · D6 数据迁入迁出与店铺站点绑定。"""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain.d6_data_transfer import (
    DataImportBatch, DataExportJob, ProductImportRef, ShopSiteBinding)
from MAPstore.backend.domain.erp_models import ErpWebsiteSite
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.services.shop_erp.data_transfer import (
    bind_site, default_site_for_shop, export_entities, import_products)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-d6"


async def test_import_is_idempotent_by_external_id(db_session):
    rows = [{"external_id": "shopify-1", "name": "Mug",
             "price_cents": 1200}]
    first = await import_products(
        db_session, tenant_id=TENANT, shop_id=TENANT, source="shopify",
        rows=rows)
    second = await import_products(
        db_session, tenant_id=TENANT, shop_id=TENANT, source="shopify",
        rows=rows)
    assert first.succeeded_rows == 1
    assert second.succeeded_rows == 1
    products = (await db_session.scalars(select(Product).where(
        Product.tenant_id == TENANT))).all()
    assert len(products) == 1
    refs = (await db_session.scalars(select(ProductImportRef).where(
        ProductImportRef.tenant_id == TENANT))).all()
    assert len(refs) == 1


async def test_import_reports_missing_name(db_session):
    batch = await import_products(
        db_session, tenant_id=TENANT, shop_id=TENANT, source="csv",
        rows=[{"external_id": "x"}])
    assert batch.status == "partial"
    assert batch.failed_rows == 1
    assert batch.error_report[0]["error"] == "name is required"


async def test_export_products_is_versioned(db_session):
    p = Product(tenant_id=TENANT, name="Tea", price_cents=800)
    db_session.add(p)
    await db_session.flush()
    job = await export_entities(
        db_session, tenant_id=TENANT, shop_id=TENANT,
        entity_type="products", fmt="json", version="v1")
    assert job.status == "succeeded"
    assert job.row_count == 1
    assert job.result_json["version"] == "v1"
    assert job.result_json["data"][0]["name"] == "Tea"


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
