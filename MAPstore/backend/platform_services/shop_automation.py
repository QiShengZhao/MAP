"""商城运营自动化：低库存巡检 / 补货预警 / 汇率登记。

与 AI Agent Run 解耦——不创建 Session，结果写入 OpsAutomationRun，
供 overview 与管理端审计。
"""
from __future__ import annotations

import logging
import random
import time
from datetime import datetime

from sqlalchemy import select

from app.domain.models import (FxRate, OpsAutomationRun, Product,
                               ProductVariant, PurchaseOrder,
                               PurchaseOrderLine)

log = logging.getLogger("shop.automation")

KIND_LOW_STOCK = "low_stock_patrol"
KIND_FX = "fx_reprice"
ALL_KINDS = (KIND_LOW_STOCK, KIND_FX)

# 静态兜底汇率（1 外币兑美元）；生产可换成外部 API，失败时仍可用。
DEFAULT_FX = {
    "EUR": 1.08,
    "GBP": 1.27,
    "JPY": 0.0067,
    "CNY": 0.14,
    "CAD": 0.73,
    "AUD": 0.66,
}


def _po_no() -> str:
    return f"PO-{int(time.time() * 1000)}-{random.randint(100, 999)}"


def _run_public(run: OpsAutomationRun) -> dict:
    actions = run.actions or []
    return {
        "id": run.id,
        "kind": run.kind,
        "status": run.status,
        "action_count": len(actions),
        "actions": actions,
        "error": run.error or "",
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": (run.finished_at.isoformat()
                        if run.finished_at else None),
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }


async def _open_po_product_ids(db, tenant_id: str) -> set[str]:
    open_pos = (await db.scalars(select(PurchaseOrder).where(
        PurchaseOrder.tenant_id == tenant_id,
        PurchaseOrder.status.in_(["draft", "ordered", "partial"])))).all()
    if not open_pos:
        return set()
    po_ids = [p.id for p in open_pos]
    lines = (await db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.po_id.in_(po_ids)))).all()
    return {ln.product_id for ln in lines}


async def run_low_stock_patrol(db, tenant_id: str) -> OpsAutomationRun:
    run = OpsAutomationRun(tenant_id=tenant_id, kind=KIND_LOW_STOCK,
                           status="running", actions=[])
    db.add(run)
    await db.flush()
    actions: list[dict] = []
    try:
        products = (await db.scalars(select(Product).where(
            Product.tenant_id == tenant_id,
            Product.active.is_(True),
            Product.stock <= Product.safety_stock))).all()
        variants = (await db.scalars(select(ProductVariant).where(
            ProductVariant.tenant_id == tenant_id,
            ProductVariant.active.is_(True),
            ProductVariant.stock <= ProductVariant.safety_stock))).all()
        covered = await _open_po_product_ids(db, tenant_id)

        from MAPstore.backend.platform_services import shop_mail
        for p in products:
            actions.append({
                "type": "low_stock_alert",
                "product_id": p.id,
                "name": p.name,
                "stock": p.stock,
                "safety_stock": p.safety_stock,
            })
            try:
                await shop_mail.notify_low_stock(p.name, p.stock, p.safety_stock)
            except Exception:
                log.exception("low stock mail failed for %s", p.id)
            if p.id in covered:
                continue
            qty = max(int(p.safety_stock or 5) * 2, 10)
            po = PurchaseOrder(
                tenant_id=tenant_id, po_no=_po_no(),
                supplier="auto-restock", status="draft",
                note=f"auto:low_stock:{p.name}")
            db.add(po)
            await db.flush()
            db.add(PurchaseOrderLine(po_id=po.id, product_id=p.id, qty=qty))
            covered.add(p.id)
            actions.append({
                "type": "draft_po",
                "po_id": po.id,
                "po_no": po.po_no,
                "product_id": p.id,
                "qty": qty,
            })

        for v in variants:
            actions.append({
                "type": "low_stock_variant_alert",
                "variant_id": v.id,
                "product_id": v.product_id,
                "sku": v.sku,
                "stock": v.stock,
                "safety_stock": v.safety_stock,
            })
            if v.product_id in covered:
                continue
            qty = max(int(v.safety_stock or 5) * 2, 10)
            po = PurchaseOrder(
                tenant_id=tenant_id, po_no=_po_no(),
                supplier="auto-restock", status="draft",
                note=f"auto:low_stock:sku:{v.sku}")
            db.add(po)
            await db.flush()
            db.add(PurchaseOrderLine(
                po_id=po.id, product_id=v.product_id,
                variant_id=v.id, qty=qty))
            covered.add(v.product_id)
            actions.append({
                "type": "draft_po",
                "po_id": po.id,
                "po_no": po.po_no,
                "product_id": v.product_id,
                "variant_id": v.id,
                "qty": qty,
            })

        run.actions = actions
        run.status = "completed"
        run.finished_at = datetime.utcnow()
        await db.commit()
    except Exception as exc:
        log.exception("low_stock_patrol failed")
        run.actions = actions
        run.status = "failed"
        run.error = str(exc)
        run.finished_at = datetime.utcnow()
        await db.commit()
    return run


async def run_fx_reprice(db, tenant_id: str) -> OpsAutomationRun:
    """登记/刷新汇率；对已设非 USD 币种的商品按汇率重算展示价（相对 USD 基价）。

    若商品 currency 已是外币且存在同名 USD 基价快照缺失，则只记录汇率动作，
    不盲调价（避免误伤运营手工标价）。有 base 时才改价。
    """
    run = OpsAutomationRun(tenant_id=tenant_id, kind=KIND_FX,
                           status="running", actions=[])
    db.add(run)
    await db.flush()
    actions: list[dict] = []
    try:
        for code, rate in DEFAULT_FX.items():
            row = await db.get(FxRate, code)
            prev = row.rate_to_usd if row else None
            # 先封存旧段再覆写当前值（B5-2）。fx_rates 更新即销毁旧值，而
            # 「那天按什么汇率算的」是事后对账才会问的问题——不留档就永远
            # 答不上来，只能拿今天的汇率去解释昨天的账。
            from MAPstore.backend.platform_services.shop_fx import record_fx_change
            await record_fx_change(db, code, rate, source="static")
            if row:
                row.rate_to_usd = rate
                row.source = "static"
                row.updated_at = datetime.utcnow()
            else:
                db.add(FxRate(currency=code, rate_to_usd=rate, source="static"))
            actions.append({
                "type": "fx_upsert",
                "currency": code,
                "rate_to_usd": rate,
                "previous": prev,
            })

        # 可选调价：商品 description metadata 不碰；仅当 currency != USD
        # 且 names 里带有 __base_usd_cents 时才折算（运营显式开启）。
        products = (await db.scalars(select(Product).where(
            Product.tenant_id == tenant_id,
            Product.active.is_(True),
            Product.currency != "USD"))).all()
        rates = {a["currency"]: a["rate_to_usd"] for a in actions
                 if a["type"] == "fx_upsert"}
        for p in products:
            meta = p.names if isinstance(p.names, dict) else {}
            base = meta.get("__base_usd_cents")
            rate = rates.get(p.currency)
            if not base or not rate or rate <= 0:
                actions.append({
                    "type": "fx_skip",
                    "product_id": p.id,
                    "currency": p.currency,
                    "reason": "no_base_usd_or_rate",
                })
                continue
            new_price = max(1, int(round(int(base) / rate)))
            old = p.price_cents
            if new_price != old:
                # 汇率联动调价也要发事件（B8-5）：这是**自动**改价，比人工改价
                # 更需要留痕——没人记得它什么时候动过谁的价。
                await _emit_price_changed(
                    tenant_id=p.tenant_id, product_id=p.id, old_cents=old,
                    new_cents=new_price, currency=p.currency, source="fx_sync")
                p.price_cents = new_price
                actions.append({
                    "type": "fx_reprice",
                    "product_id": p.id,
                    "currency": p.currency,
                    "from": old,
                    "to": new_price,
                    "rate_to_usd": rate,
                })

        run.actions = actions
        run.status = "completed"
        run.finished_at = datetime.utcnow()
        await db.commit()
    except Exception as exc:
        log.exception("fx_reprice failed")
        run.actions = actions
        run.status = "failed"
        run.error = str(exc)
        run.finished_at = datetime.utcnow()
        await db.commit()
    return run


async def run_kinds(db, tenant_id: str, kinds: list[str] | None = None) -> list[OpsAutomationRun]:
    selected = kinds or list(ALL_KINDS)
    out = []
    for kind in selected:
        if kind == KIND_LOW_STOCK:
            out.append(await run_low_stock_patrol(db, tenant_id))
        elif kind == KIND_FX:
            out.append(await run_fx_reprice(db, tenant_id))
        else:
            raise ValueError(f"unknown automation kind: {kind}")
    return out


async def _emit_price_changed(*, tenant_id: str, product_id: str,
                              old_cents: int, new_cents: int,
                              currency: str = "", source: str = "") -> None:
    """发一条 price.changed（B8-5），失败只记日志。

    价格已经改成功了，事件发不出去不该让整个自动化作业失败——那会把一次成功
    的调价变成一次回滚。
    """
    from app.infra.db import session_for
    from app.infra.db_bindings import CATALOG
    from MAPstore.services.shop_erp.events import enqueue_price_changed

    try:
        async with session_for(CATALOG) as db:
            await enqueue_price_changed(
                db, tenant_id=tenant_id or "", product_id=product_id,
                old_cents=old_cents, new_cents=new_cents,
                currency=currency, source=source)
            await db.commit()
    except Exception:  # noqa: BLE001
        log.exception("price.changed not enqueued for %s", product_id)
