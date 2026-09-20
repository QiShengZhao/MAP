"""Contract tests for the order -> ERP inventory boundary."""
import ast
import json
from pathlib import Path

import httpx
import pytest
from datetime import datetime, timedelta
from sqlalchemy import select
from starlette.datastructures import QueryParams

from thor_platform.config import settings
from thor.platform.infra import service_client
from thor.platform.infra.erp_inventory_client import ErpInventoryClient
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

    import thor.platform.infra.erp_inventory_client as client_mod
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

    import thor.platform.infra.erp_inventory_client as client_mod
    monkeypatch.setattr(client_mod, "erp_inventory_client", GoodClient())
    assert await dispatch_pending_stock_adjustments(db=db_session) == 1
    await db_session.refresh(row)
    assert row.status == "sent"


async def test_order_erp_outbox_admin_lists_and_replays_dead_rows(db_session):
    from types import SimpleNamespace

    from MAPstore.services.shop_order.platform_admin_api import (
        _list_stock_outbox, _replay_stock_outbox)

    row = OrderErpStockOutbox(
        tenant_id="seller-1", order_id="order-dead", operation_key="checkout",
        product_id="p-1", variant_id="v-1", qty=2, mtype="order",
        reason="商城订单", status="dead", attempts=20,
        available_at=datetime.utcnow(), last_error="erp unavailable")
    db_session.add(row)
    await db_session.commit()

    request = SimpleNamespace(query_params=QueryParams({"status": "dead"}))
    result = await _list_stock_outbox(request, db_session, status="dead")
    assert result["total"] == 1
    assert result["items"][0]["id"] == row.id
    assert result["items"][0]["last_error"] == "erp unavailable"

    replayed = await _replay_stock_outbox(row.id, db_session)
    await db_session.refresh(row)
    assert replayed["ok"] is True
    assert replayed["replayed"] is True
    assert row.status == "pending"
    assert row.attempts == 0
    assert row.last_error == ""

    # Repeating the same operator action is idempotent and harmless.
    repeated = await _replay_stock_outbox(row.id, db_session)
    assert repeated["ok"] is True
    assert repeated["replayed"] is False


async def test_order_erp_outbox_admin_does_not_race_live_worker(db_session):
    from fastapi import HTTPException
    from MAPstore.services.shop_order.platform_admin_api import _replay_stock_outbox

    row = OrderErpStockOutbox(
        tenant_id="seller-1", order_id="order-processing", operation_key="checkout",
        product_id="p-1", variant_id="", qty=1, mtype="order",
        status="processing", attempts=1, available_at=datetime.utcnow())
    db_session.add(row)
    await db_session.commit()
    with pytest.raises(HTTPException) as exc:
        await _replay_stock_outbox(row.id, db_session)
    assert exc.value.status_code == 409


async def test_checkout_saga_replays_reservation_before_compensation(
        db_session, monkeypatch):
    from MAPstore.backend.domain.order_models import CheckoutSaga
    from MAPstore.services.shop_order import maintenance

    saga = CheckoutSaga(
        checkout_key="checkout-saga-recover", request_hash="h",
        tenant_id="seller-1", order_no="SHOP-SAGA-RECOVER",
        stock_operation_key="checkout:checkout-saga-recover",
        stock_lines=[{"product_id": "p-1", "variant_id": "v-1", "qty": 2,
                      "idempotency_key": "reserve-key-1"}],
        payment_provider="stripe", status="inventory_reserved")
    db_session.add(saga)
    await db_session.commit()
    calls = []

    async def adjust(lines, *, tenant_id, release=False,
                     idempotency_key="", db=None, **kwargs):
        calls.append((release, idempotency_key, lines, tenant_id))
        return {"ok": True}

    monkeypatch.setattr(maintenance.catalog_client, "adjust_stock", adjust)
    await maintenance._recover_checkout_saga(db_session, saga)
    await db_session.refresh(saga)
    assert saga.status == "compensated"
    assert calls[0][0:2] == (False, "reserve-key-1")
    assert calls[1][0:2] == (True, "checkout:checkout-saga-recover:release")


async def test_checkout_saga_recovery_failure_remains_retryable(db_session,
                                                                monkeypatch):
    from MAPstore.backend.domain.order_models import CheckoutSaga
    from MAPstore.services.shop_order.maintenance import reconcile_checkout_sagas

    saga = CheckoutSaga(
        checkout_key="checkout-saga-fail", request_hash="h",
        tenant_id="seller-1", order_no="SHOP-SAGA-FAIL",
        stock_operation_key="checkout:checkout-saga-fail",
        stock_lines=[{"product_id": "p-1", "variant_id": "", "qty": 1,
                      "idempotency_key": "reserve-key-2"}],
        payment_provider="stripe", status="inventory_reserved",
        available_at=datetime.utcnow() - timedelta(minutes=10),
        updated_at=datetime.utcnow() - timedelta(minutes=10))
    db_session.add(saga)
    await db_session.commit()

    async def fail_adjust(*args, **kwargs):
        raise OSError("catalog unavailable")

    import MAPstore.services.shop_order.maintenance as maintenance
    monkeypatch.setattr(maintenance.catalog_client, "adjust_stock", fail_adjust)
    result = await reconcile_checkout_sagas(
        db_session, stale_after_minutes=0)
    await db_session.refresh(saga)
    assert result["failed"] == 1
    assert saga.status == "failed"
    assert "catalog unavailable" in saga.last_error
    assert saga.attempts == 1


async def test_checkout_saga_expires_orphan_stripe_and_releases_stock(
        db_session, monkeypatch):
    """A crash after reservation but before checkout response is recoverable."""
    from MAPstore.backend.domain.order_models import CheckoutSaga
    from MAPstore.backend.platform_services.payment import CheckoutResult
    from MAPstore.services.shop_order import maintenance

    saga = CheckoutSaga(
        checkout_key="checkout-saga-orphan", request_hash="h",
        tenant_id="seller-1", order_no="SHOP-SAGA-ORPHAN",
        stock_operation_key="checkout:checkout-saga-orphan",
        stock_lines=[{"product_id": "p-1", "variant_id": "", "qty": 1,
                      "idempotency_key": "reserve-key-orphan"}],
        payment_provider="stripe", status="checkout_pending",
        checkout_payload={"currency": "usd", "items": [],
                          "success_url": "https://shop.test/orders",
                          "cancel_url": "https://shop.test/cart",
                          "idempotency_key": "shop:checkout-saga-orphan"})
    db_session.add(saga)
    await db_session.commit()
    calls = []

    class FakeProvider:
        async def create_checkout(self, **kwargs):
            calls.append(("create", kwargs["idempotency_key"]))
            return CheckoutResult(ok=True, provider="stripe",
                                  provider_ref="cs_orphan", checkout_url="")

        async def retrieve(self, provider_ref):
            calls.append(("retrieve", provider_ref))
            return {"status": "open", "payment_status": "unpaid"}

        async def expire_checkout(self, provider_ref):
            calls.append(("expire", provider_ref))
            return {"id": provider_ref, "status": "expired"}

        async def refund(self, *args, **kwargs):
            raise AssertionError("unpaid orphan must be expired, not refunded")

    async def adjust(lines, *, release=False, idempotency_key="", **kwargs):
        calls.append(("release" if release else "reserve", idempotency_key))
        return {"ok": True}

    monkeypatch.setattr(maintenance.catalog_client, "adjust_stock", adjust)
    import MAPstore.backend.platform_services.payment as payment
    async def fake_get_provider(*args, **kwargs):
        return FakeProvider()
    monkeypatch.setattr(payment, "get_payment_provider", fake_get_provider)
    await maintenance._recover_checkout_saga(db_session, saga)
    await db_session.refresh(saga)
    assert saga.status == "compensated"
    assert calls == [("reserve", "reserve-key-orphan"),
                     ("create", "shop:checkout-saga-orphan"),
                     ("retrieve", "cs_orphan"), ("expire", "cs_orphan"),
                     ("release", "checkout:checkout-saga-orphan:release")]


async def test_paid_orphan_with_pending_refund_keeps_stock_reserved(
        db_session, monkeypatch):
    """Recovery cannot release inventory until Stripe proves refund succeeded."""
    from MAPstore.backend.domain.order_models import CheckoutSaga
    from MAPstore.services.shop_order import maintenance
    from MAPstore.services.shop_order.refund_service import RefundNotSettledError

    saga = CheckoutSaga(
        checkout_key="checkout-saga-paid-pending", request_hash="h",
        tenant_id="seller-1", order_no="SHOP-SAGA-PAID-PENDING",
        stock_operation_key="checkout:checkout-saga-paid-pending",
        stock_lines=[{"product_id": "p-1", "variant_id": "", "qty": 1,
                      "idempotency_key": "reserve-key-paid-pending"}],
        payment_provider="stripe", status="checkout_created",
        provider_ref="cs_paid_pending", checkout_payload={})
    db_session.add(saga)
    await db_session.commit()
    calls = []

    class FakeProvider:
        async def retrieve(self, provider_ref):
            calls.append(("retrieve", provider_ref))
            return {"payment_status": "paid", "payment_intent": "pi_pending"}

        async def refund(self, payment_ref, **kwargs):
            calls.append(("refund", payment_ref, kwargs["idempotency_key"]))
            return {"id": "re_pending", "status": "pending"}

        async def retrieve_refund(self, refund_ref):
            calls.append(("retrieve_refund", refund_ref))
            return {"id": refund_ref, "status": "pending"}

    async def adjust(lines, *, release=False, idempotency_key="", **kwargs):
        calls.append(("release" if release else "reserve", idempotency_key))
        return {"ok": True}

    async def fake_get_provider(*args, **kwargs):
        return FakeProvider()

    import MAPstore.backend.platform_services.payment as payment
    monkeypatch.setattr(maintenance.catalog_client, "adjust_stock", adjust)
    monkeypatch.setattr(payment, "get_payment_provider", fake_get_provider)

    with pytest.raises(RefundNotSettledError, match="not settled"):
        await maintenance._recover_checkout_saga(db_session, saga)
    await db_session.rollback()
    await db_session.refresh(saga)
    assert saga.status == "checkout_created"
    assert not any(call[0] == "release" for call in calls)
    assert calls == [
        ("reserve", "reserve-key-paid-pending"),
        ("retrieve", "cs_paid_pending"),
        ("refund", "pi_pending", f"map-orphan-refund:{saga.id}"),
        ("retrieve_refund", "re_pending"),
    ]


async def test_erp_inventory_rpc_retry_does_not_double_decrement(
        db_session, monkeypatch):
    from sqlalchemy import func
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.backend.domain.erp_models import ErpInventory, ErpOutboxEvent, ErpStockMovement
    from MAPstore.services.shop_erp.stock_ops import atomic_adjust_stock

    product = Product(tenant_id="seller-1", name="RPC item", price_cents=100,
                      stock=5)
    db_session.add(product)
    await db_session.commit()

    import thor.platform.infra.service_client as service_client_mod

    async def catalog_product(*, tenant_id, product_id, db=None):
        assert tenant_id == "seller-1"
        return {"id": product_id, "stock": 5, "reserved_stock": 0}

    monkeypatch.setattr(service_client_mod.catalog_client, "product",
                        catalog_product)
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


async def test_order_rpc_bootstraps_erp_mirror_from_post_checkout_catalog_stock(
        db_session, monkeypatch):
    """A first paid-order handoff cannot report success without an ERP write.

    Catalog has already reserved/decremented stock when ORDER delivers its
    outbox row. ERP must mirror that current snapshot and record one movement,
    rather than applying the order delta a second time.
    """
    from sqlalchemy import func
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.backend.domain.erp_models import ErpInventory, ErpStockMovement, ErpWarehouse
    from MAPstore.services.shop_erp.inventory_internal_api import (
        InventoryAdjustIn, InventoryLineIn, adjust_inventory)
    from MAPstore.services.shop_erp.stock_ops import _persisted_ref_id

    product = Product(tenant_id="seller-bootstrap", name="bootstrap", stock=4)
    db_session.add(product)
    await db_session.commit()

    import thor.platform.infra.service_client as service_client_mod

    async def catalog_product(*, tenant_id, product_id, db=None):
        assert tenant_id == "seller-bootstrap"
        assert product_id == product.id
        return {"id": product.id, "stock": product.stock,
                "reserved_stock": product.reserved_stock}

    monkeypatch.setattr(service_client_mod.catalog_client, "product",
                        catalog_product)

    out = await adjust_inventory(
        InventoryAdjustIn(
            tenant_id="seller-bootstrap", order_id="order-bootstrap",
            operation_key="checkout", mtype="order", reason="商城订单",
            lines=[InventoryLineIn(
                product_id=product.id, delta=-1,
                line_ref=f"order-bootstrap:checkout:{product.id}::order")]),
        db_session)
    assert out["ok"] is True
    assert out["items"][0]["new_qty"] == 4

    warehouse = await db_session.scalar(select(ErpWarehouse).where(
        ErpWarehouse.tenant_id == "seller-bootstrap"))
    inventory = await db_session.scalar(select(ErpInventory).where(
        ErpInventory.tenant_id == "seller-bootstrap"))
    assert warehouse is not None and warehouse.is_default is True
    assert inventory is not None and inventory.qty == 4
    movement = await db_session.scalar(select(ErpStockMovement).where(
        ErpStockMovement.tenant_id == "seller-bootstrap"))
    assert movement is not None
    assert len(movement.ref_id) == 64
    assert movement.ref_id == _persisted_ref_id(
        f"order-bootstrap:checkout:{product.id}::order")
    assert await db_session.scalar(select(func.count()).select_from(
        ErpStockMovement).where(
            ErpStockMovement.tenant_id == "seller-bootstrap")) == 1


def test_erp_movement_ref_id_is_postgres_safe_and_collision_resistant():
    from MAPstore.backend.domain.erp_models import ErpStockMovement
    from MAPstore.services.shop_erp.stock_ops import _persisted_ref_id

    # The physical PostgreSQL contract is varchar(64); long order line refs
    # must be represented by a complete digest rather than a lossy prefix.
    assert ErpStockMovement.__table__.c.ref_id.type.length == 64
    long_ref = "order-" + "x" * 240 + ":variant-a:checkout:order"
    persisted = _persisted_ref_id(long_ref)
    assert len(persisted) == 64
    assert persisted == _persisted_ref_id(long_ref)
    assert persisted != _persisted_ref_id(long_ref + ":different")
    assert _persisted_ref_id("short-order-ref") == "short-order-ref"


async def test_order_restock_rededuct_use_distinct_operation_keys(
        db_session, monkeypatch):
    from sqlalchemy import func
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.backend.domain.erp_models import ErpInventory, ErpStockMovement
    from MAPstore.services.shop_erp.stock_ops import atomic_adjust_stock

    product = Product(tenant_id="seller-flow", name="flow", price_cents=100,
                      stock=5)
    db_session.add(product)
    await db_session.commit()

    import thor.platform.infra.service_client as service_client_mod

    async def catalog_product(*, tenant_id, product_id, db=None):
        assert tenant_id == "seller-flow"
        return {"id": product_id, "stock": 5, "reserved_stock": 0}

    monkeypatch.setattr(service_client_mod.catalog_client, "product",
                        catalog_product)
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
