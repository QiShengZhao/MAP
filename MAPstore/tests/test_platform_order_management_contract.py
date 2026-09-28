"""Mounted Order management contracts over real, isolated owner tables.

Identity/Catalog transport facts and token claims are explicit test fixtures.
Querying, pagination, DTO validation, live manager arming and resource audit
reads execute real code against an isolated SQLite Order owner database.
"""
import csv
from datetime import datetime, timedelta
import io
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from sqlalchemy import event, insert, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.commerce_order_models import (
    Order, OrderItem, RefundRequest, ReturnRequest, SellerPayout, Shipment,
)
from MAPstore.backend.domain.management_audit_models import OrderManagementAudit
from MAPstore.core.db_base import Base


HEADERS = {
    "x-internal-token": "order-management-fixture-internal-only-key",
    "authorization": "Bearer fixture-manager",
    "x-platform-tenant-id": "platform-context",
    "x-platform-actor-id": "spoofed-actor",
}


@pytest.fixture
async def order_management(tmp_path, monkeypatch):
    from MAPstore.core import database
    from MAPstore.runtime import identity_client
    from MAPstore.runtime.commerce_authority_client import commerce_authority_client
    from MAPstore.services.shop_order import platform_admin_api

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'order-owner.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=[
            model.__table__ for model in (
                Order, OrderItem, Shipment, SellerPayout, RefundRequest, ReturnRequest,
                OrderManagementAudit,
            )]))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    statements, identity_calls, shop_calls, bindings, user_calls = [], [], [], [], []
    user_facts = {}
    event.listen(engine.sync_engine, "before_cursor_execute",
                 lambda conn, cursor, statement, parameters, context, executemany:
                 statements.append(statement))
    manager = {
        "user_id": "manager-1", "tenant_id": "platform-context", "role": "owner",
        "account_type": "platform_manager", "actor_kind": "user",
        "commerce_admin": True, "store_access": False,
    }

    def token_claims(token):
        if token not in {"fixture-manager", "fixture-merchant", "fixture-self"}:
            raise HTTPException(401, "invalid Commerce access token")
        return {"sub": manager["user_id"], "tid": manager["tenant_id"], "role": "owner",
                "commerce_admin": token == "fixture-manager"}

    async def live_identity(token, **kwargs):
        identity_calls.append(token)
        if token == "fixture-merchant":
            return dict(manager, account_type="merchant", commerce_admin=False, store_access=True)
        if token == "fixture-self":
            return dict(manager, account_type="self_operated", commerce_admin=False, store_access=True)
        if token == "fixture-manager" and manager.get("revoked"):
            raise HTTPException(403, "Commerce identity rejected token")
        return {key: value for key, value in manager.items() if key != "revoked"}

    def owner_factory(owner):
        bindings.append(owner)
        assert owner == "order", "management must never open a foreign owner DB"
        return factory

    async def shop_rpc(method, path, **kwargs):
        assert method == "GET" and path.startswith("/internal/catalog/shops/by-tenant/")
        tenant = path.rsplit("/", 1)[1]
        shop_calls.append(tenant)
        # Explicit Catalog RPC fixture, never an imported Catalog ORM/DB.
        return {"exists": True, "tenant_id": tenant, "store_name": "Fixture " + tenant}

    async def identity_rpc(path, dto_type, **kwargs):
        assert path.startswith("/users/")
        user_id = path.rsplit("/", 1)[1]
        user_calls.append(user_id)
        facts = user_facts.get(user_id, {"exists": False})
        if isinstance(facts, Exception):
            raise facts
        payload = dict(id=user_id, email="", display_name="", is_commerce_admin=False,
                       exists=True, disabled=False)
        payload.update(facts)
        return dto_type.model_validate(payload).model_dump()

    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", HEADERS["x-internal-token"])
    monkeypatch.setattr(identity_client, "_verify_local_token", token_claims)
    monkeypatch.setattr(identity_client, "_request_identity", live_identity)
    monkeypatch.setattr(database, "session_maker", owner_factory)
    monkeypatch.setattr(commerce_authority_client, "_call", shop_rpc)
    monkeypatch.setattr(identity_client.commerce_identity_owner_client, "_get", identity_rpc)
    app = FastAPI()
    app.include_router(platform_admin_api.router)
    now = datetime(2026, 9, 28, 12)
    async with factory() as db:
        db.add_all([
            Order(id="order-new", tenant_id="buyer-new", seller_tenant_id="merchant-a",
                  user_id="", order_no="UNRELATED", status="paid", guest_email="other@example.test",
                  total_cents=123, updated_at=now, created_at=now),
            Order(id="order-match-b", tenant_id="buyer-b", seller_tenant_id="merchant-b",
                  user_id="", order_no="MATCH-B", status="paid", guest_email="beta@example.test",
                  total_cents=456, updated_at=now - timedelta(minutes=1),
                  created_at=now - timedelta(minutes=1), guest_token_hash="DO_NOT_LEAK_GUEST_TOKEN",
                  checkout_request_hash="DO_NOT_LEAK_REQUEST_HASH", checkout_url="DO_NOT_LEAK_CHECKOUT"),
            Order(id="order-match-a", tenant_id="buyer-a", seller_tenant_id="merchant-a",
                  user_id="", order_no="MATCH-A", status="paid", guest_email="alpha@example.test",
                  total_cents=789, updated_at=now - timedelta(minutes=2),
                  created_at=now - timedelta(minutes=2)),
            Order(id="order-unpaid", tenant_id="buyer-b", seller_tenant_id="merchant-b",
                  user_id="", order_no="MATCH-UNPAID", status="pending_payment",
                  updated_at=now - timedelta(minutes=3), created_at=now - timedelta(minutes=3)),
            Order(id="order-legacy", tenant_id="merchant-legacy", seller_tenant_id="",
                  user_id="", order_no="LEGACY", status="paid", guest_email="legacy%_@example.test",
                  updated_at=now - timedelta(minutes=4), created_at=now - timedelta(minutes=4)),
            SellerPayout(id="payout-new", tenant_id="merchant-a", status="paid",
                         amount_cents=100, account_info="fixture-bank-new", created_at=now),
            SellerPayout(id="payout-b", tenant_id="merchant-b", status="requested",
                         amount_cents=200, account_info="fixture-bank-b",
                         created_at=now - timedelta(minutes=1)),
            SellerPayout(id="payout-a", tenant_id="merchant-a", status="requested",
                         amount_cents=300, account_info="fixture-bank-a",
                         created_at=now - timedelta(minutes=2)),
            SellerPayout(id="payout-old", tenant_id="merchant-b", status="requested",
                         amount_cents=400, account_info="fixture-bank-old",
                         created_at=now - timedelta(minutes=3)),
        ])
        await db.flush()
        db.add_all([
            OrderItem(id="item-b", tenant_id="buyer-b", order_id="order-match-b",
                      product_id="product-fixture", product_name="Persisted item", qty=2,
                      unit_price_cents=228),
            Shipment(id="shipment-b", tenant_id="buyer-b", order_id="order-match-b",
                     carrier="fixture-carrier", tracking_no="fixture-tracking", status="shipped"),
            RefundRequest(id="refund-b", tenant_id="buyer-b", user_id="", order_id="order-match-b"),
            ReturnRequest(id="return-a", tenant_id="buyer-a", user_id="", order_id="order-match-a",
                          rma_no="RMA-FIXTURE"),
        ])
        for key, tenant, kind, entity_id, reason in (
            ("audit-refund", "buyer-b", "refund_request", "refund-b", "real resource tenant"),
            ("audit-return", "buyer-a", "return_request", "return-a", "real return tenant"),
            ("audit-foreign", "foreign-tenant", "refund_request", "refund-b", "FOREIGN_AUDIT_ONLY"),
            ("audit-retained", "buyer-b", "refund_request", "deleted-refund", "retained decision"),
        ):
            db.add(OrderManagementAudit(
                id=key, tenant_id=tenant, actor_id="manager-1", actor_kind="user",
                target_owner="order", method="POST", action="fixture.decision",
                request_id="fixture-request", created_at=now,
                operations=[{"entity_type": kind, "entity_id": entity_id,
                             "action": "fixture.decision", "before_json": {},
                             "after_json": {"decision_reason": reason}}]))
        await db.commit()
    statements.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://order.test", headers=HEADERS) as client:
        yield SimpleNamespace(client=client, factory=factory, statements=statements,
                              identity_calls=identity_calls, shop_calls=shop_calls,
                              bindings=bindings, user_calls=user_calls, user_facts=user_facts,
                              manager=manager, module=platform_admin_api)
    await engine.dispose()


async def test_orders_are_global_not_platform_header_scoped(order_management):
    ctx = order_management
    response = await ctx.client.get("/internal/platform-admin/orders")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 5
    assert {row["seller_tenant_id"] for row in body["orders"]} == {
        "merchant-a", "merchant-b", "merchant-legacy"}
    assert set(ctx.bindings) == {"order"}
    assert ctx.identity_calls == ["fixture-manager"]
    assert "DO_NOT_LEAK" not in response.text
    async with ctx.factory() as db:
        assert len((await db.scalars(select(OrderManagementAudit))).all()) == 4


async def test_orders_sql_filters_apply_before_page_and_count(order_management):
    ctx = order_management
    response = await ctx.client.get("/internal/platform-admin/orders", params={
        "status": "paid", "q": "  mAtCh  ", "limit": 1, "offset": 1})
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["id"] for row in body["orders"]] == ["order-match-a"]
    assert body["total"] == 2 and body["limit"] == 1 and body["offset"] == 1
    assert body["has_more"] is False
    queries = [sql.lower() for sql in ctx.statements if "from orders" in sql.lower()]
    assert any("count(" in sql and "orders.status" in sql and "orders.order_no" in sql for sql in queries)
    assert any("limit" in sql and "orders.status" in sql and "orders.order_no" in sql for sql in queries)


async def test_orders_local_email_search_and_page_dtos(order_management):
    response = await order_management.client.get("/internal/platform-admin/orders", params={
        "q": "BETA@EXAMPLE.TEST", "limit": 1})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1 and len(body["orders"]) == 1
    item = body["orders"][0]
    assert item["id"] == "order-match-b" and item["buyer_email"] == "beta@example.test"
    assert item["items"][0]["product_name"] == "Persisted item"
    assert item["shipments"][0]["tracking_no"] == "fixture-tracking"
    assert item["shipment"]["id"] == "shipment-b"
    assert "DO_NOT_LEAK" not in response.text


async def test_orders_explicit_filter_is_seller_owner_not_buyer(order_management):
    client = order_management.client
    response = await client.get("/internal/platform-admin/orders", params={"tenant_id": "merchant-b"})
    assert response.status_code == 200, response.text
    assert {row["id"] for row in response.json()["orders"]} == {"order-match-b", "order-unpaid"}
    buyer = await client.get("/internal/platform-admin/orders", params={"tenant_id": "buyer-b"})
    assert buyer.status_code == 200 and buyer.json()["orders"] == []
    legacy = await client.get("/internal/platform-admin/orders", params={"tenant_id": "merchant-legacy"})
    assert [row["id"] for row in legacy.json()["orders"]] == ["order-legacy"]


async def test_orders_query_wildcards_are_literal(order_management):
    response = await order_management.client.get("/internal/platform-admin/orders", params={"q": "%_"})
    assert response.status_code == 200, response.text
    assert [row["id"] for row in response.json()["orders"]] == ["order-legacy"]
    assert response.json()["total"] == 1


async def test_payouts_paginate_filtered_total_and_persisted_account(order_management):
    ctx = order_management
    response = await ctx.client.get("/internal/platform-admin/payouts", params={
        "status": "requested", "page": 2, "page_size": 1})
    assert response.status_code == 200, response.text
    body = response.json()
    assert {key: body[key] for key in ("total", "page", "page_size")} == {
        "total": 3, "page": 2, "page_size": 1}
    assert [row["id"] for row in body["payouts"]] == ["payout-a"]
    assert body["payouts"][0]["account_info"] == "fixture-bank-a"
    assert ctx.shop_calls == ["merchant-a"], "enrich only the bounded result page"


async def test_payouts_explicit_tenant_filter_and_empty_page_keep_total(order_management):
    response = await order_management.client.get("/internal/platform-admin/payouts", params={
        "status": "requested", "tenant_id": "merchant-b", "page": 3, "page_size": 1})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 2 and body["page"] == 3 and body["page_size"] == 1
    assert body["payouts"] == [] and order_management.shop_calls == []


@pytest.mark.parametrize("params", [
    {"page": "bad"}, {"page": 0}, {"page": -1}, {"page_size": 0},
    {"page_size": 501}, {"page_size": "1.5"}, {"page": 1_000_002, "page_size": 1},
    [("page", "1"), ("page", "2")], [("tenant_id", "merchant-a"), ("tenant_id", "merchant-b")],
])
async def test_payouts_reject_invalid_or_ambiguous_pagination(order_management, params):
    response = await order_management.client.get("/internal/platform-admin/payouts", params=params)
    assert response.status_code == 422, response.text
    assert "account_info" not in response.text
    assert not order_management.statements


@pytest.mark.parametrize("path", ["orders", "orders/export.csv", "payouts", "refund-requests/refund-b/audit"])
@pytest.mark.parametrize("token,status", [
    ("", 401), ("fixture-merchant", 403), ("fixture-self", 403), ("invalid", 401),
])
async def test_cross_seller_reads_require_current_manager_identity(order_management, path, token, status):
    headers = {"authorization": "Bearer " + token if token else "",
               "x-platform-admin-id": "manager-1"}
    response = await order_management.client.get("/internal/platform-admin/" + path, headers=headers)
    assert response.status_code == status, response.text
    assert "fixture-bank" not in response.text and "FOREIGN_AUDIT_ONLY" not in response.text
    assert not order_management.statements


async def test_manager_revocation_is_checked_again_on_next_read(order_management):
    ctx = order_management
    assert (await ctx.client.get("/internal/platform-admin/orders")).status_code == 200
    ctx.manager["revoked"] = True
    ctx.statements.clear()
    response = await ctx.client.get("/internal/platform-admin/payouts")
    assert response.status_code == 403, response.text
    assert ctx.identity_calls == ["fixture-manager", "fixture-manager"]
    assert not ctx.statements and not ctx.shop_calls


@pytest.mark.parametrize("path", ["orders", "orders/export.csv", "payouts", "refund-requests/refund-b/audit"])
async def test_direct_unarmed_management_reads_fail_closed(order_management, path):
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request({"type": "http", "method": "GET",
                       "path": "/internal/platform-admin/" + path, "headers": [],
                       "query_string": b"", "scheme": "http"}, receive=receive)
    async with order_management.factory() as db:
        with pytest.raises(HTTPException) as caught:
            await order_management.module.order_admin_dispatch(path, request, db)
    assert caught.value.status_code == 403
    assert not order_management.statements


@pytest.mark.parametrize("resource,key,tenant", [
    ("refund-requests", "refund-b", "buyer-b"), ("returns", "return-a", "buyer-a"),
    ("after-sales", "refund-b", "buyer-b"), ("after-sales", "return-a", "buyer-a"),
])
async def test_resource_audit_routes_resolve_real_local_tenant(order_management, resource, key, tenant):
    response = await order_management.client.get(f"/internal/platform-admin/{resource}/{key}/audit")
    assert response.status_code == 200, response.text
    assert len(response.json()["events"]) == 1
    assert response.json()["events"][0]["tenant_id"] == tenant
    assert "FOREIGN_AUDIT_ONLY" not in response.text


@pytest.mark.parametrize("resource", ["refund-requests", "after-sales"])
async def test_resource_audit_cannot_override_resolved_tenant(order_management, resource):
    response = await order_management.client.get(
        f"/internal/platform-admin/{resource}/refund-b/audit", params={"tenant_id": "foreign-tenant"})
    assert response.status_code == 422, response.text
    assert "FOREIGN_AUDIT_ONLY" not in response.text


async def test_retained_resource_audit_requires_explicit_tenant(order_management):
    client = order_management.client
    path = "/internal/platform-admin/refund-requests/deleted-refund/audit"
    assert (await client.get(path)).status_code == 404
    response = await client.get(path, params={"tenant_id": "buyer-b"})
    assert response.status_code == 200, response.text
    assert response.json()["events"][0]["after_json"]["decision_reason"] == "retained decision"


async def test_export_uses_global_same_status_query_authority_and_real_rows(order_management):
    ctx = order_management
    response = await ctx.client.get("/internal/platform-admin/orders/export.csv", params={
        "status": "paid", "q": "MATCH"})
    assert response.status_code == 200, response.text
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert [row[0] for row in rows[1:]] == ["MATCH-B", "MATCH-A"]
    assert [row[10] for row in rows[1:]] == ["beta@example.test", "alpha@example.test"]
    assert "DO_NOT_LEAK" not in response.text
    assert set(ctx.bindings) == {"order"} and ctx.identity_calls == ["fixture-manager"]


async def test_export_honors_explicit_seller_owner_filter(order_management):
    response = await order_management.client.get("/internal/platform-admin/orders/export.csv", params={
        "tenant_id": "merchant-b", "status": "paid"})
    assert response.status_code == 200, response.text
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert [row[0] for row in rows[1:]] == ["MATCH-B"]


async def test_export_over_limit_refuses_instead_of_silent_first_5000(order_management):
    ctx = order_management
    async with ctx.factory() as db:
        await db.execute(insert(Order), [{
            "id": f"wide-{i}", "tenant_id": "buyer-fixture", "seller_tenant_id": "merchant-wide",
            "user_id": "", "order_no": f"WIDE-{i}", "status": "paid",
        } for i in range(5001)])
        await db.commit()
    response = await ctx.client.get("/internal/platform-admin/orders/export.csv", params={"q": "WIDE-"})
    assert response.status_code == 422, response.text[:200]
    assert "5000" in response.text
    assert "text/csv" not in response.headers["content-type"]


@pytest.mark.parametrize("params", [{"limit": 1}, {"offset": 1}])
async def test_export_rejects_page_slicing_parameters(order_management, params):
    response = await order_management.client.get("/internal/platform-admin/orders/export.csv", params=params)
    assert response.status_code == 422, response.text


async def add_account_orders(ctx, count=3):
    now = datetime(2026, 9, 29, 12)
    async with ctx.factory() as db:
        db.add_all([Order(
            id=f"account-order-{i}", tenant_id="buyer-member", seller_tenant_id="merchant-member",
            user_id=f"user-{i // 2}", order_no=f"ACCOUNT-{i}", status="paid", guest_email="",
            created_at=now - timedelta(minutes=i), updated_at=now - timedelta(minutes=i),
        ) for i in range(count)])
        await db.commit()
    ctx.user_facts.update({"user-0": {"email": "Member@example.test"},
                           "user-1": {"email": "different@example.test"}})


async def test_account_email_rpc_match_is_applied_in_sql_before_page_and_count(order_management):
    ctx = order_management
    await add_account_orders(ctx)
    response = await ctx.client.get("/internal/platform-admin/orders", params={
        "q": "MEMBER@", "status": "paid", "limit": 1, "offset": 1})
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 2
    assert [row["id"] for row in response.json()["orders"]] == ["account-order-1"]
    assert response.json()["orders"][0]["buyer_email"] == "Member@example.test"
    assert sorted(ctx.user_calls) == ["user-0", "user-1"], "deduplicate and reuse pre-page RPC facts"
    sql = [item.lower() for item in ctx.statements if "from orders" in item.lower()]
    assert any("count(" in item and "orders.user_id in" in item for item in sql)
    assert any("offset" in item and "orders.user_id in" in item for item in sql)


async def test_account_email_search_export_matches_the_same_rows(order_management):
    ctx = order_management
    await add_account_orders(ctx)
    response = await ctx.client.get("/internal/platform-admin/orders/export.csv", params={"q": "member@"})
    assert response.status_code == 200, response.text
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert [row[0] for row in rows[1:]] == ["ACCOUNT-0", "ACCOUNT-1"]
    assert all(row[10] == "Member@example.test" for row in rows[1:])
    assert sorted(ctx.user_calls) == ["user-0", "user-1"]


async def test_email_search_refuses_unbounded_or_partial_identity_match(order_management):
    ctx = order_management
    now = datetime(2026, 9, 29, 12)
    async with ctx.factory() as db:
        db.add_all([Order(
            id=f"many-account-{i}", tenant_id="buyer-member", seller_tenant_id="merchant-many",
            user_id=f"many-user-{i}", order_no=f"MANY-{i}", status="paid",
            created_at=now, updated_at=now,
        ) for i in range(65)])
        await db.commit()
    response = await ctx.client.get("/internal/platform-admin/orders", params={"q": "member@"})
    assert response.status_code == 422, response.text
    assert "64" in response.text and "orders" not in response.json()
    assert ctx.user_calls == [], "never silently search only the first 64 accounts"


async def test_email_search_identity_failure_cannot_be_hidden_as_empty_page(order_management):
    ctx = order_management
    await add_account_orders(ctx)
    ctx.user_facts["user-0"] = HTTPException(503, "identity fixture unavailable")
    response = await ctx.client.get("/internal/platform-admin/orders", params={"q": "member@"})
    assert response.status_code == 503, response.text
    assert "orders" not in response.json()


async def test_order_children_require_matching_actual_buyer_tenant(order_management):
    ctx = order_management
    async with ctx.factory() as db:
        db.add_all([
            OrderItem(id="foreign-item", tenant_id="foreign-tenant", order_id="order-match-b",
                      product_id="foreign-product", product_name="FOREIGN_CHILD_ONLY", qty=1),
            Shipment(id="foreign-shipment", tenant_id="foreign-tenant", order_id="order-match-b",
                     carrier="fixture-carrier", tracking_no="FOREIGN_CHILD_ONLY"),
        ])
        await db.commit()
    response = await ctx.client.get("/internal/platform-admin/orders", params={"q": "MATCH-B"})
    assert response.status_code == 200, response.text
    item = response.json()["orders"][0]
    assert [row["id"] for row in item["items"]] == ["item-b"]
    assert [row["id"] for row in item["shipments"]] == ["shipment-b"]
    assert "FOREIGN_CHILD_ONLY" not in response.text


async def test_identity_user_dto_must_match_requested_order_account(order_management):
    ctx = order_management
    await add_account_orders(ctx)
    ctx.user_facts["user-0"].update(id="other-account", email="FOREIGN_EMAIL_ONLY")
    response = await ctx.client.get("/internal/platform-admin/orders", params={"q": "member@"})
    assert response.status_code == 503, response.text
    assert "orders" not in response.json() and "FOREIGN_EMAIL_ONLY" not in response.text


async def test_account_email_search_bound_is_inclusive(order_management):
    ctx = order_management
    async with ctx.factory() as db:
        await db.execute(insert(Order), [{
            "id": f"bounded-{i}", "tenant_id": "buyer-member", "seller_tenant_id": "merchant-bounded",
            "user_id": f"bounded-user-{i}", "order_no": f"BOUNDED-{i}", "status": "paid",
        } for i in range(64)])
        await db.commit()
    ctx.user_facts.update({f"bounded-user-{i}": {"email": "bounded@example.test"} for i in range(64)})
    response = await ctx.client.get("/internal/platform-admin/orders", params={
        "tenant_id": "merchant-bounded", "q": "bounded@", "limit": 1, "offset": 63})
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 64 and len(response.json()["orders"]) == 1
    assert response.json()["orders"][0]["buyer_email"] == "bounded@example.test"
    assert len(ctx.user_calls) == len(set(ctx.user_calls)) == 64


async def test_account_candidates_are_owner_status_filtered_before_rpc_bound(order_management):
    ctx = order_management
    await add_account_orders(ctx)
    async with ctx.factory() as db:
        await db.execute(insert(Order), [{
            "id": f"outside-{i}", "tenant_id": "buyer-other", "seller_tenant_id": "merchant-other",
            "user_id": f"outside-user-{i}", "order_no": f"OUTSIDE-{i}", "status": "paid",
        } for i in range(65)] + [{
            "id": f"pending-{i}", "tenant_id": "buyer-member", "seller_tenant_id": "merchant-member",
            "user_id": f"pending-user-{i}", "order_no": f"PENDING-{i}", "status": "pending_payment",
        } for i in range(65)])
        await db.commit()
    response = await ctx.client.get("/internal/platform-admin/orders", params={
        "tenant_id": "merchant-member", "status": "paid", "q": "member@"})
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 2
    assert sorted(ctx.user_calls) == ["user-0", "user-1"]


async def test_order_email_enrichment_does_not_depend_on_catalog_configuration(order_management, monkeypatch):
    from MAPstore.runtime.commerce_authority_client import commerce_authority_client

    ctx = order_management
    await add_account_orders(ctx)
    monkeypatch.setattr(type(commerce_authority_client), "remote", property(lambda self: False))
    response = await ctx.client.get("/internal/platform-admin/orders", params={"limit": 1})
    assert response.status_code == 200, response.text
    assert response.json()["orders"][0]["buyer_email"] == "Member@example.test"
    assert ctx.user_calls == ["user-0"] and ctx.shop_calls == []


async def test_list_and_export_reuse_identical_owner_status_date_scope(order_management):
    params = {"tenant_id": "merchant-b", "status": "paid", "q": "match",
              "since": "2026-09-28T11:58:00", "until": "2026-09-28T12:00:00"}
    listing = await order_management.client.get("/internal/platform-admin/orders", params=params)
    exported = await order_management.client.get("/internal/platform-admin/orders/export.csv", params=params)
    assert listing.status_code == exported.status_code == 200
    csv_rows = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))[1:]
    assert [row[0] for row in csv_rows] == [row["order_no"] for row in listing.json()["orders"]] == ["MATCH-B"]
    assert listing.json()["total"] == len(csv_rows) == 1


@pytest.mark.parametrize("params", [
    {"limit": "bad"}, {"limit": 0}, {"limit": 501}, {"offset": -1}, {"offset": 1_000_001},
    [("limit", "1"), ("limit", "2")], [("q", "MATCH"), ("q", "UNRELATED")],
    [("tenant_id", "merchant-a"), ("tenant_id", "merchant-b")],
])
async def test_orders_reject_invalid_or_ambiguous_filters_before_sql(order_management, params):
    response = await order_management.client.get("/internal/platform-admin/orders", params=params)
    assert response.status_code == 422, response.text
    assert not order_management.statements and not order_management.user_calls
