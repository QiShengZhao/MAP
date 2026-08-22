"""Contract tests for the order -> ERP inventory boundary."""
import ast
import json
from pathlib import Path

import httpx
from datetime import datetime, timedelta
from sqlalchemy import select

from app.config import settings
from app.infra import service_client
from app.infra.erp_inventory_client import ErpInventoryClient
from MAPstore.backend.domain.order_models import OrderErpStockOutbox


async def test_order_stock_rpc_is_tenant_scoped_and_idempotent(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["token"] = request.headers.get("X-Internal-Token")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "items": []})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        service_client.httpx, "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs),
    )
    monkeypatch.setattr(settings, "ERP_SERVICE_URL", "http://erp-svc")

    result = await ErpInventoryClient().adjust_order_stock(
        tenant_id="seller-1", order_id="order-7",
        lines=[{"product_id": "p-1", "variant_id": "v-1", "qty": 2}],
    )

    assert result["ok"] is True
    assert seen["path"] == "/internal/erp/inventory/adjust"
    assert seen["token"] == settings.INTERNAL_TOKEN
    assert seen["body"]["tenant_id"] == "seller-1"
    assert seen["body"]["order_id"] == "order-7"
    assert seen["body"]["mtype"] == "order"
    assert seen["body"]["lines"] == [{
        "product_id": "p-1", "variant_id": "v-1", "delta": -2,
        "line_ref": "order-7:default:p-1:v-1:order",
    }]


async def test_release_uses_same_line_key(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        service_client.httpx, "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs),
    )
    monkeypatch.setattr(settings, "ERP_SERVICE_URL", "http://erp-svc")
    await ErpInventoryClient().adjust_order_stock(
        tenant_id="seller-1", order_id="order-7",
        lines=[{"product_id": "p-1", "variant_id": "v-1", "qty": 2}],
        rollback=True,
    )
    assert seen["mtype"] == "restock"
    assert seen["lines"][0]["delta"] == 2
    assert seen["lines"][0]["line_ref"] == "order-7:default:p-1:v-1:restock"


def test_order_service_contains_no_erp_orm_import_or_symbol():
    path = Path(__file__).resolve().parents[2] / "MAPstore/services/shop_order/api.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module != "MAPstore.backend.domain.erp_models"
            assert node.module != "MAPstore.services.shop_erp.events"
        if isinstance(node, ast.Name):
            assert node.id not in {"ErpWarehouse", "ErpInventory", "ErpStockMovement"}


async def test_order_erp_outbox_is_durable_and_retries(monkeypatch, db_session):
    from MAPstore.services.shop_order.erp_stock_outbox import (
        dispatch_pending_stock_adjustments, enqueue_stock_adjustments)

    await enqueue_stock_adjustments(
        db_session, tenant_id="seller-1", order_id="order-9",
        lines=[{"product_id": "p-1", "variant_id": "v-1", "qty": 2}],
        rollback=False, reason="商城订单", operation_key="checkout")
    await db_session.commit()
    row = await db_session.scalar(select(OrderErpStockOutbox))
    assert row.status == "pending"

    class FailingClient:
        async def adjust_order_stock(self, **kwargs):
            raise OSError("erp unavailable")

    import app.infra.erp_inventory_client as client_mod
    monkeypatch.setattr(client_mod, "erp_inventory_client", FailingClient())
    assert await dispatch_pending_stock_adjustments(db=db_session) == 0
    await db_session.refresh(row)
    assert row.status == "failed"
    assert row.attempts == 1
    assert "erp unavailable" in row.last_error

    # The durable row is eligible again without creating a second line.
    row.available_at = datetime.utcnow() - timedelta(seconds=1)
    await db_session.commit()
    assert await db_session.scalar(select(OrderErpStockOutbox.id)) == row.id


async def test_stale_processing_lease_is_reclaimed(monkeypatch, db_session):
    from MAPstore.services.shop_order.erp_stock_outbox import (
        dispatch_pending_stock_adjustments, enqueue_stock_adjustments)

    await enqueue_stock_adjustments(
        db_session, tenant_id="seller-1", order_id="order-stale",
        lines=[{"product_id": "p-1", "qty": 1}], rollback=False,
        reason="商城订单", operation_key="checkout")
    await db_session.commit()
    row = await db_session.scalar(select(OrderErpStockOutbox))
    row.status = "processing"
    row.updated_at = datetime.utcnow() - timedelta(minutes=10)
    await db_session.commit()

    class GoodClient:
        async def adjust_order_stock(self, **kwargs):
            return {"ok": True}

    import app.infra.erp_inventory_client as client_mod
    monkeypatch.setattr(client_mod, "erp_inventory_client", GoodClient())
    assert await dispatch_pending_stock_adjustments(db=db_session) == 1
    await db_session.refresh(row)
    assert row.status == "sent"


async def test_erp_inventory_rpc_retry_does_not_double_decrement(db_session):
    from sqlalchemy import func
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.backend.domain.erp_models import ErpInventory, ErpOutboxEvent, ErpStockMovement
    from MAPstore.services.shop_erp.stock_ops import atomic_adjust_stock

    product = Product(tenant_id="seller-1", name="RPC item", price_cents=100,
                      stock=5)
    db_session.add(product)
    await db_session.commit()
    ref = "order-10:p-1:v-1:order"
    first = await atomic_adjust_stock(
        db_session, "seller-1", "w1", product.id, "", -2,
        "order", "商城订单", ref_id=ref, sync_catalog=False)
    await db_session.commit()
    second = await atomic_adjust_stock(
        db_session, "seller-1", "w1", product.id, "", -2,
        "order", "商城订单", ref_id=ref, sync_catalog=False)
    await db_session.commit()

    inventory = await db_session.scalar(select(ErpInventory).where(
        ErpInventory.tenant_id == "seller-1", ErpInventory.product_id == product.id))
    movement_count = await db_session.scalar(select(func.count()).select_from(
        ErpStockMovement).where(ErpStockMovement.ref_id == ref))
    assert first == second == 3
    assert inventory.qty == 3
    assert product.stock == 5
    assert movement_count == 1
    assert await db_session.scalar(select(func.count()).select_from(
        ErpOutboxEvent).where(
            ErpOutboxEvent.event_type == "catalog.stock.adjust.requested")) == 0


async def test_order_restock_rededuct_use_distinct_operation_keys(db_session):
    from sqlalchemy import func
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.backend.domain.erp_models import ErpInventory, ErpStockMovement
    from MAPstore.services.shop_erp.stock_ops import atomic_adjust_stock

    product = Product(tenant_id="seller-flow", name="flow", price_cents=100,
                      stock=5)
    db_session.add(product)
    await db_session.commit()
    for operation, delta, mtype in (
        ("checkout", -2, "order"),
        ("restock", 2, "restock"),
        ("rededuct", -2, "order"),
    ):
        await atomic_adjust_stock(
            db_session, "seller-flow", "w1", product.id, "", delta,
            mtype, "test", ref_id=f"order-flow:{operation}",
            sync_catalog=False)
        await db_session.commit()
    # Replay of the rededuct operation is a read, not another decrement.
    await atomic_adjust_stock(
        db_session, "seller-flow", "w1", product.id, "", -2, "order", "test",
        ref_id="order-flow:rededuct", sync_catalog=False)
    await db_session.commit()
    inventory = await db_session.scalar(select(ErpInventory).where(
        ErpInventory.tenant_id == "seller-flow", ErpInventory.product_id == product.id))
    assert inventory.qty == 3
    assert await db_session.scalar(select(func.count()).select_from(
        ErpStockMovement).where(ErpStockMovement.tenant_id == "seller-flow")) == 3
