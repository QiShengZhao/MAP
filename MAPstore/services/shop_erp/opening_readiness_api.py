"""Read-only opening facts. No scores, provisioning, or cross-owner ORM reads."""
from datetime import datetime, timezone
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select

from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.runtime.auth import AuthContext, require_role
from MAPstore.backend.domain.erp_models import ErpCarrier, ErpWebsitePage, ErpWebsiteSite
from MAPstore.backend.domain.c5_storefront_models import (
    ErpStorefrontPageRelease, ErpStorefrontPublicationSchedule,
)
from MAPstore.services.shop_erp.carrier_routing import carrier_readiness
from MAPstore.services.shop_erp.storefront_internal_api import SaleReadinessIn, sale_readiness
from MAPstore.services.shop_erp.order_client import erp_order_client
from MAPstore.contracts import order as order_contract

router = APIRouter(prefix="/v1/erp", tags=["opening-readiness"])
get_db = get_db_for(ERP)
log = logging.getLogger(__name__)


def item(key, title, status, reason, source, href, evidence=None):
    return dict(key=key, title=title, status=status, reason=reason,
                source=source, href=href, evidence=evidence)


async def probe(key, title, source, href, operation):
    try:
        status, reason, evidence = await operation()
        return item(key, title, status, reason, source, href, evidence)
    except Exception:
        # Do not serialize RPC bodies, SQL, or credential-bearing exceptions.
        log.warning("opening readiness source failed: %s", key)
        return item(key, title, "error", "读取失败或来源契约异常，请重试；未推断配置状态。",
                    source, href)


@router.get("/opening-readiness")
async def opening_readiness(
    response: Response,
    country: str = Query("", pattern=r"^([A-Za-z]{2})?$"),
    product_id: str = Query("", max_length=36),
    variant_id: str = Query("", max_length=36),
    auth: AuthContext = Depends(require_role("owner", "admin", "operator", "manager")),
    db=Depends(get_db),
):
    if auth.is_platform_admin or auth.actor_kind != "user":
        raise HTTPException(403, "merchant store session required")
    response.headers["Cache-Control"] = "no-store"
    tid, country = auth.tenant_id, country.upper()

    async def identity():
        if not platform_client.remote:
            raise HTTPException(503, "Platform RPC required")
        shop = await platform_client.seller_shop_by_tenant(tid)
        if type(shop.get("exists")) is not bool:
            raise ValueError("invalid tenant shop snapshot")
        if not shop["exists"]:
            return "pending", "尚无本租户店铺记录，请提交入驻申请。", {"exists": False}
        if shop.get("tenant_id") != tid:
            raise ValueError("invalid tenant shop snapshot")
        status, slug = shop.get("status"), shop.get("store_slug")
        if not isinstance(status, str) or not isinstance(slug, str):
            raise ValueError("invalid shop state")
        return ("ready" if status == "active" and slug else "pending",
                "仅核对店铺激活状态及公开标识，不代表交易链路已验收。",
                {"status": status, "store_slug": slug})

    async def products():
        if not catalog_client.remote:
            raise HTTPException(503, "Catalog RPC required")
        stats = (await catalog_client.product_stats(tenant_id=tid))["products"]
        total, active = stats["total"], stats["active"]
        if any(type(n) is not int or n < 0 for n in (total, active)) or active > total:
            raise ValueError("invalid product counts")
        return ("ready" if active else "pending", "上架记录不等于指定 SKU 有库存或目的地可配送。",
                {"total": total, "active": active})

    async def fulfillment():
        rows = await erp_order_client.tenant_orders(tid, limit=500, db=db)
        pending = [row for row in rows
                   if not row.get("is_test")
                   and row.get("status") in order_contract.SHIPPABLE_STATUSES]
        return ("pending" if pending else "ready",
                "存在已支付且仍有待发货行的订单，请进入履约入口处理。" if pending
                else "当前没有待发货订单；仅基于订单服务返回的本租户事实。",
                {"pending_orders": len(pending),
                 "order_ids": [row.get("id") for row in pending[:20]]})

    async def inventory_anomalies():
        if not catalog_client.remote:
            raise HTTPException(503, "Catalog RPC required")
        result = await catalog_client.low_stock(tenant_id=tid, limit=200, db=db)
        products = result.get("products", [])
        variants = result.get("variants", [])
        if not isinstance(products, list) or not isinstance(variants, list):
            raise ValueError("invalid low-stock result")
        count = len(products) + len(variants)
        return ("pending" if count else "ready",
                "存在低于安全库存的商品或 SKU，请进入库存入口核对。" if count
                else "当前没有 Catalog 报告的低库存商品或 SKU；不代表库存账实完全一致。",
                {"low_stock_products": len(products),
                 "low_stock_variants": len(variants),
                 "product_ids": [row.get("id") for row in products[:20]],
                 "variant_ids": [row.get("id") for row in variants[:20]]})

    async def shipping():
        async with db.begin_nested():
            carriers = (await db.scalars(select(ErpCarrier).where(ErpCarrier.tenant_id == tid))).all()
        if not carriers:
            return "pending", "尚未配置承运商。", {"configured": 0}
        if not country:
            return "unknown", "已有承运配置；请输入目的地国家后核对适用渠道。", {"configured": len(carriers)}
        facts = [carrier_readiness(c, country).as_dict() for c in carriers]
        return ("ready" if any(c["eligible"] for c in facts) else "pending",
                "仅现有承运配置检查；不代表运费报价或实际下单成功，手工渠道仍需人工履约。",
                {"country": country, "carriers": facts})

    async def publication():
        async with db.begin_nested():
            count = await db.scalar(select(func.count()).select_from(ErpWebsitePage).join(
                ErpStorefrontPageRelease,
                (ErpStorefrontPageRelease.page_id == ErpWebsitePage.id)
                & (ErpStorefrontPageRelease.tenant_id == ErpWebsitePage.tenant_id)
                & (ErpStorefrontPageRelease.release_revision == ErpWebsitePage.storefront_published_revision),
            ).where(ErpWebsitePage.tenant_id == tid, ErpWebsitePage.status == "published",
                    ErpWebsitePage.storefront_published_revision > 0))
        return ("ready" if count else "pending", "仅统计当前指针有效的已发布页面；草稿、排期和历史发布不计入，不等于公网验收。",
                {"published_pages": count})

    async def scheduled_publication():
        # A future pointer switch is operational work, not a published page.
        # Keep the evidence bounded and tenant-scoped so the checklist can send
        # the operator to the existing schedule management UI without implying
        # that a worker has executed it.
        async with db.begin_nested():
            schedules = (await db.execute(select(
                ErpStorefrontPublicationSchedule.page_id,
                ErpStorefrontPublicationSchedule.release_revision,
                ErpStorefrontPublicationSchedule.publish_at,
            ).where(
                ErpStorefrontPublicationSchedule.tenant_id == tid,
                ErpStorefrontPublicationSchedule.status == "scheduled",
            ).order_by(
                ErpStorefrontPublicationSchedule.publish_at,
                ErpStorefrontPublicationSchedule.id,
            ).limit(5))).all()
            total = await db.scalar(select(func.count()).select_from(
                ErpStorefrontPublicationSchedule).where(
                    ErpStorefrontPublicationSchedule.tenant_id == tid,
                    ErpStorefrontPublicationSchedule.status == "scheduled"))
        if not schedules:
            return "ready", "当前没有待执行的装修发布排期。", {"scheduled": 0}
        next_page_id, next_revision, next_publish_at = schedules[0]
        return "pending", "存在待执行的装修发布排期；排期不会算作已发布，请在设计入口核对或取消。", {
            "scheduled": total,
            "next_page_id": next_page_id,
            "next_release_revision": next_revision,
            "next_publish_at": next_publish_at.isoformat(),
            "pages": [{"page_id": page_id, "release_revision": revision,
                       "publish_at": publish_at.isoformat()}
                      for page_id, revision, publish_at in schedules],
        }

    async def sale():
        if not product_id or not country:
            return "unknown", "请输入真实商品 ID 和目的地；变体商品同时填写 SKU ID。", None
        if not catalog_client.remote:
            raise HTTPException(503, "Catalog RPC required")
        product = await catalog_client.product(tenant_id=tid, product_id=product_id)
        if product is None:
            return "pending", "商品不存在或不属于当前租户。", None
        if product.get("active") is not True:
            return "pending", "商品未上架。", None
        variants = await catalog_client.variants(tenant_id=tid, product_ids=[product_id])
        if variants and not variant_id:
            return "unknown", "该商品有变体，请填写精确 SKU ID。", None
        if variant_id and not any(v.get("id") == variant_id and v.get("product_id") == product_id
                                  and v.get("active") is True for v in variants):
            return "pending", "SKU 不属于该商品或未启用。", None
        try:
            async with db.begin_nested():
                result = await sale_readiness(SaleReadinessIn(tenant_id=tid, country=country,
                    lines=[{"product_id": product_id, "variant_id": variant_id, "qty": 1}]), db=db)
        except HTTPException as exc:
            if exc.status_code not in {404, 409, 422}:
                raise
            # Sale-policy validation may include supplied JSON. Keep only a
            # bounded, non-sensitive reason rather than arbitrary exception text.
            reasons = {404: "商品事实不可用。", 409: "销售时窗关闭或合格批次库存不足。",
                       422: "销售规则、合规要求或特殊货物配送条件未通过。"}
            return "pending", reasons[exc.status_code], {"status_code": exc.status_code}
        if result.get("ok") is not True:
            raise ValueError("invalid sale readiness result")
        return "ready", "仅销售规则、时窗、批次和特殊货物限制通过；不验证通用库存、支付、运费或完整结账。", result

    async def aftersales():
        # Use the same published default-site selection as the existing CMS
        # owner API. Never mistake static Shop i18n copy or an RMA address for
        # a merchant's published policy.
        async with db.begin_nested():
            site = await db.scalar(select(ErpWebsiteSite).where(
                ErpWebsiteSite.tenant_id == tid, ErpWebsiteSite.status == "published"
            ).order_by(ErpWebsiteSite.is_default.desc(), ErpWebsiteSite.created_at))
            if not site:
                return "pending", "尚无已发布站点；请在下方政策配置入口创建站点和 returns 政策页。", {"site_exists": False}
            page = await db.scalar(select(ErpWebsitePage).where(
                ErpWebsitePage.tenant_id == tid, ErpWebsitePage.site_id == site.id,
                ErpWebsitePage.slug == "returns"))
            if not page:
                return "pending", "当前站点尚无 returns 售后政策页，请创建并填写真实政策后发布。", {"site_id": site.id, "page_exists": False}
            release = await db.scalar(select(ErpStorefrontPageRelease).where(
                ErpStorefrontPageRelease.tenant_id == tid,
                ErpStorefrontPageRelease.page_id == page.id,
                ErpStorefrontPageRelease.release_revision == page.storefront_published_revision))
        facts = {"site_id": site.id, "page_id": page.id, "slug": page.slug,
                 "published_revision": page.storefront_published_revision}
        if page.status != "published" or not release:
            return "pending", "政策页尚未发布有效版本；草稿或排期不计作已发布政策。", facts
        text_modules = [m for m in release.modules if m.get("type") == "rich_text"
                        and str(m.get("config", {}).get("text", "")).strip()
                        and m.get("visibility", {}).get("enabled", True)]
        visible = [m for m in text_modules if not m.get("visibility", {}).get("countries")
                   or country in m["visibility"]["countries"]]
        if visible:
            return "ready", "当前站点 returns 页已有可见政策正文；不代表退货地址、SLA、法律审核或静态 /policy/returns 文案已同步。", facts
        if text_modules and not country:
            return "unknown", "已发布正文限制了展示国家，请选择目的地核对。", facts
        return "pending", "当前范围没有已发布且可见的政策正文，请在装修编辑器填写富文本并发布。", facts

    async def aftersales_tasks():
        summary = await erp_order_client.after_sales_summary(tid, db=db)
        if not isinstance(summary, dict):
            raise ValueError("invalid after-sales summary")
        sections = {}
        for key in ("refund_requests", "return_requests"):
            section = summary.get(key)
            if not isinstance(section, dict):
                raise ValueError("invalid after-sales section")
            counts = {}
            for count_key in ("pending", "approved", "rejected", "total"):
                value = section.get(count_key)
                if type(value) is not int or value < 0:
                    raise ValueError("invalid after-sales count")
                counts[count_key] = value
            by_status = section.get("by_status")
            if not isinstance(by_status, dict) or any(
                    type(value) is not int or value < 0
                    for value in by_status.values()):
                raise ValueError("invalid after-sales status counts")
            if counts["total"] != sum(by_status.values()):
                raise ValueError("inconsistent after-sales total")
            sections[key] = {**counts, "by_status": by_status}
        pending_total = summary.get("pending_total")
        if type(pending_total) is not int or pending_total < 0:
            raise ValueError("invalid after-sales pending total")
        if pending_total != sum(section["pending"] for section in sections.values()):
            raise ValueError("inconsistent after-sales pending total")
        evidence = {**sections, "pending_total": pending_total}
        return ("pending" if pending_total else "ready",
                "存在待审批退款或退货申请，请进入售后审批入口处理。"
                if pending_total else "当前没有待审批退款或退货申请。",
                evidence)

    rows = []
    for args in (
        ("identity", "店铺身份", "Platform seller_shop_by_tenant", "/store?tab=profile", identity),
        ("products", "商品上架", "Catalog product_stats", "/stock?tab=products", products),
        ("fulfillment", "待发货订单", "Order tenant_orders", "/fulfillment", fulfillment),
        ("after_sales_tasks", "售后待办", "Order after-sales-summary RPC", "/orders?tab=after-sale", aftersales_tasks),
        ("inventory_anomalies", "库存异常", "Catalog low_stock", "/stock?tab=inventory", inventory_anomalies),
        ("shipping", "配送配置", "ERP carrier_readiness", "/logistics?tab=carriers", shipping),
        ("publication", "装修发布", "ERP immutable release pointer", "/store/design", publication),
        ("scheduled_publication", "待执行装修排期", "ERP publication schedules", "/store/design", scheduled_publication),
        ("sale_policy", "指定商品销售规则", "ERP sale-readiness + Catalog", "/stock?tab=products", sale),
        ("aftersales", "已发布售后政策", "ERP website pages + immutable releases", "/store?tab=profile#return-policy-config", aftersales),
    ):
        rows.append(await probe(*args))
    return {"tenant_id": tid, "checked_at": datetime.now(timezone.utc).isoformat(),
            "scope": {"country": country, "product_id": product_id, "variant_id": variant_id}, "items": rows}
