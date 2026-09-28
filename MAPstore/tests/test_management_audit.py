"""Management audit evidence uses real owner tables and SQLite transactions."""
from __future__ import annotations

import importlib
import importlib.util
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.catalog_models import Product, ProductReview, ShopBlogPost, ShopCategory
from MAPstore.backend.domain.content_product_models import ShopBlogProductLink
from MAPstore.backend.domain.commerce_order_models import (
    Order, PaymentChannel, RefundRequest, ReturnRequest, ReturnRequestItem, SellerPayout, ShippingZone,
)
from MAPstore.core.db_base import Base


MANAGER = {
    "user_id": "manager-1", "tenant_id": "platform-1", "role": "owner",
    "account_type": "platform_manager", "actor_kind": "user",
    "commerce_admin": True, "store_access": False,
}


def runtime():
    name = "MAPstore.runtime.management_audit"
    assert importlib.util.find_spec(name), "owner management audit framework is missing"
    return importlib.import_module(name)


def test_owner_management_audit_framework_is_available():
    assert callable(runtime().arm_management_audit)


def request(*, method="PUT", trusted=True, bearer=True, tenant="merchant-1", path="test"):
    headers = [(b"x-request-id", b"audit-test-1"),
               (b"x-platform-tenant-id", tenant.encode()),
               (b"x-platform-actor-id", b"forged-actor")]
    if bearer:
        headers.append((b"authorization", b"Bearer commerce-manager-token"))
    req = Request({
        "type": "http", "method": method, "path": f"/internal/platform-admin/{path}",
        "headers": headers, "query_string": b"", "scheme": "http",
        "server": ("test", 80), "client": ("test", 1),
        "route": SimpleNamespace(name="manage_test", path="/test"),
    })
    if trusted:
        req.state.commerce_service_context = True
    return req


@pytest.fixture
def identity(monkeypatch):
    from MAPstore.runtime import identity_client

    def verify_token(token):
        if token != "commerce-manager-token":
            raise HTTPException(401, "invalid Commerce access token")
        return {"sub": MANAGER["user_id"], "tid": MANAGER["tenant_id"],
                "role": MANAGER["role"], "commerce_admin": True}

    async def resolve(token, **_kwargs):
        verify_token(token)
        return dict(MANAGER)

    # Keep the exported resolver intact: auth modules may import it while an
    # admin router is loaded, which otherwise captures a fixture beyond teardown.
    monkeypatch.setattr(identity_client, "_verify_local_token", verify_token)
    monkeypatch.setattr(identity_client, "_request_identity", resolve)
    return identity_client


@pytest.fixture
async def owner_db(tmp_path):
    audit = runtime()
    models = importlib.import_module("MAPstore.backend.domain.management_audit_models")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'owners.db'}")
    tables = [Product.__table__, ProductReview.__table__, ShopCategory.__table__, ShopBlogPost.__table__,
              ShopBlogProductLink.__table__, ShippingZone.__table__,
              PaymentChannel.__table__, SellerPayout.__table__, Order.__table__,
              RefundRequest.__table__, ReturnRequest.__table__, ReturnRequestItem.__table__,
              models.CatalogManagementAudit.__table__, models.OrderManagementAudit.__table__]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        db.add_all([
            Product(id="product-1", tenant_id="merchant-1", name="Existing", stock=1),
            Product(id="product-2", tenant_id="merchant-2", name="Other", stock=2),
            ShippingZone(id="zone-1", tenant_id="merchant-1", name="US", countries=["US"]),
        ])
        await db.commit()
    yield audit, models, factory
    await engine.dispose()


async def test_orm_business_and_audit_commit_together(owner_db, identity):
    audit, models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        product = await db.get(Product, "product-1")
        product.stock = 7
        await db.flush()  # The existing handlers also flush before committing.
        async with factory() as observer:
            assert (await observer.get(Product, "product-1")).stock == 1
            assert not (await observer.scalars(select(models.CatalogManagementAudit))).all()
        await db.commit()
    async with factory() as db:
        assert (await db.get(Product, "product-1")).stock == 7
        events = await audit.audit_events(db, "catalog", tenant_id="merchant-1")
        assert len(events) == 1
        row = events[0]
        assert (row["actor_id"], row["actor_kind"], row["target_owner"]) == (
            "manager-1", "user", "catalog")
        assert (row["tenant_id"], row["method"], row["action"], row["request_id"]) == (
            "merchant-1", "PUT", "manage_test", "audit-test-1")
        operation = row["operations"][0]
        assert (operation["table"], operation["operation"], operation["count"]) == (
            "products", "update", 1)
        assert operation["samples"][0]["after"]["stock"] == 7
        assert not (await db.scalars(select(models.OrderManagementAudit))).all()


@pytest.mark.parametrize("owner, model, key, field, value", [
    ("catalog", Product, "product-1", "stock", 99),
    ("order", ShippingZone, "zone-1", "base_fee_cents", 99),
])
@pytest.mark.parametrize("bulk", [False, True])
async def test_audit_insert_failure_rolls_back_real_business(
        owner_db, identity, owner, model, key, field, value, bulk):
    audit, _models, factory = owner_db
    table = f"{owner}_management_audits"
    async with factory() as db:
        await db.execute(text(
            f"CREATE TRIGGER reject_audit BEFORE INSERT ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END"))
        await db.commit()
    async with factory() as db:
        await audit.arm_management_audit(db, request(), owner)
        row = await db.get(model, key)
        previous = getattr(row, field)
        if bulk:
            await db.execute(update(model).where(model.id == key).values({field: value}))
        else:
            setattr(row, field, value)
        with pytest.raises(IntegrityError, match="audit unavailable"):
            await db.commit()
        await db.rollback()
    async with factory() as db:
        assert getattr(await db.get(model, key), field) == previous
        assert await audit.audit_events(db, owner, tenant_id="merchant-1") == []


async def test_bulk_update_is_audited_for_each_actual_tenant(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(tenant="spoofed-tenant"), "catalog")
        await db.execute(update(Product).values(stock=Product.stock + 10))
        await db.commit()
    async with factory() as db:
        for tenant in ("merchant-1", "merchant-2"):
            events = await audit.audit_events(db, "catalog", tenant_id=tenant)
            assert len(events) == 1
            operation = events[0]["operations"][0]
            assert (operation["operation"], operation["count"]) == ("update", 1)
        assert await audit.audit_events(db, "catalog", tenant_id="spoofed-tenant") == []


async def test_bulk_delete_and_orm_insert_survive_flush_and_commit_once(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(method="POST"), "catalog")
        await db.execute(delete(Product).where(Product.id == "product-1"))
        db.add(Product(tenant_id="merchant-1", name="Replacement", stock=3))
        await db.flush()
        await db.commit()
        await db.commit()  # An empty second commit must not duplicate the audit.
    async with factory() as db:
        events = await audit.audit_events(db, "catalog", tenant_id="merchant-1")
        assert len(events) == 1
        operations = {row["operation"]: row for row in events[0]["operations"]}
        assert set(operations) == {"delete", "insert"}
        assert operations["insert"]["samples"][0]["target_id"]


async def test_unarmed_ordinary_session_produces_no_management_audit(owner_db):
    audit, models, factory = owner_db
    async with factory() as db:
        (await db.get(Product, "product-1")).stock = 5
        await db.commit()
    async with factory() as db:
        assert (await db.get(Product, "product-1")).stock == 5
        assert not (await db.scalars(select(models.CatalogManagementAudit))).all()


async def test_order_secret_changes_have_safe_bounded_snapshots(owner_db, identity):
    audit, _models, factory = owner_db
    secret = "secret-bank-password-token-" * 1000
    async with factory() as db:
        await audit.arm_management_audit(db, request(method="POST"), "order")
        db.add(PaymentChannel(provider="stripe", display_name=secret,
                              secret_ciphertext=secret, secret_masked=secret,
                              capabilities={"password": secret}, priority=30))
        db.add(SellerPayout(tenant_id="merchant-1", account_info=secret,
                           seller_note=secret, admin_note=secret, amount_cents=100))
        await db.commit()
    async with factory() as db:
        events = await audit.audit_events(db, "order", tenant_id="platform-1")
        encoded = json.dumps(events)
        assert len(events) == 1
        assert "secret-bank-password-token" not in encoded
        assert "secret_ciphertext" not in encoded and "capabilities" not in encoded
        assert events[0]["operations"][0]["samples"][0]["after"]["priority"] == 30
        assert len(encoded) < 8000
        merchant_events = await audit.audit_events(db, "order", tenant_id="merchant-1")
        assert len(merchant_events) == 1
        assert "secret-bank-password-token" not in json.dumps(merchant_events)
        assert "account_info" not in json.dumps(merchant_events)


@pytest.mark.parametrize("trusted,bearer,status", [(False, True, 403), (True, False, 401)])
async def test_arming_requires_service_verification_and_bearer(
        owner_db, identity, trusted, bearer, status):
    audit, _models, factory = owner_db
    async with factory() as db:
        with pytest.raises(HTTPException) as error:
            await audit.arm_management_audit(
                db, request(trusted=trusted, bearer=bearer), "catalog")
        assert error.value.status_code == status


async def test_arming_rejects_live_merchant_identity(owner_db, identity, monkeypatch):
    audit, _models, factory = owner_db

    async def merchant(_token):
        return {**MANAGER, "account_type": "merchant", "commerce_admin": False,
                "store_access": True}

    monkeypatch.setattr(identity, "resolve_commerce_identity", merchant)
    async with factory() as db:
        with pytest.raises(HTTPException) as error:
            await audit.arm_management_audit(db, request(), "catalog")
        assert error.value.status_code == 403


async def test_gateway_state_does_not_bypass_live_identity(owner_db, identity, monkeypatch):
    audit, _models, factory = owner_db

    async def revoked(_token):
        raise HTTPException(401, "Commerce identity rejected token")

    monkeypatch.setattr(identity, "resolve_commerce_identity", revoked)
    req = request()
    req.state.manager = dict(MANAGER)
    req.state.commerce_manager = dict(MANAGER)
    async with factory() as db:
        with pytest.raises(HTTPException) as error:
            await audit.arm_management_audit(db, req, "catalog")
        assert error.value.status_code == 401


async def test_owner_table_allowlist_fails_closed(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        (await db.get(ShippingZone, "zone-1")).base_fee_cents = 1
        with pytest.raises(ValueError, match="owner"):
            await db.commit()
        await db.rollback()
    async with factory() as db:
        assert (await db.get(ShippingZone, "zone-1")).base_fee_cents == 0


async def test_read_filters_are_bounded_and_cannot_drop_tenant_scope(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        await db.execute(update(Product).values(active=False))
        await db.commit()
    async with factory() as db:
        assert len(await audit.audit_events(
            db, "catalog", tenant_id="merchant-1", actor_id="manager-1", limit=1)) == 1
        assert await audit.audit_events(
            db, "catalog", tenant_id="merchant-1", actor_id="other") == []
        for kwargs in ({"tenant_id": ""}, {"tenant_id": "merchant-1", "limit": 201}):
            with pytest.raises(ValueError):
                await audit.audit_events(db, "catalog", **kwargs)


async def test_dependency_verifies_before_owner_session_and_disarms(
        owner_db, identity, monkeypatch):
    audit, models, factory = owner_db
    from MAPstore.core import database

    async def verify(req: Request):
        if req.headers.get("x-internal-token") != "test-service-token":
            raise HTTPException(403, "forbidden")
        req.state.commerce_service_context = True

    async def base_dependency(req: Request):
        assert getattr(req.state, "commerce_service_context", False)
        async with factory() as db:
            yield db

    monkeypatch.setattr(database, "get_db_for", lambda _owner: base_dependency)
    dependency = audit.get_management_db_for("catalog", verify)
    app = FastAPI()

    @app.put("/manage")
    async def manage(db=Depends(dependency)):
        (await db.get(Product, "product-1")).stock = 88
        await db.commit()
        return {"ok": True}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://audit.test") as client:
        denied = await client.put("/manage", headers={
            "Authorization": "Bearer commerce-manager-token"})
        assert denied.status_code == 403
        allowed = await client.put("/manage", headers={
            "Authorization": "Bearer commerce-manager-token",
            "x-internal-token": "test-service-token"})
        assert allowed.status_code == 200, allowed.text
    async with factory() as db:
        assert (await db.get(Product, "product-1")).stock == 88
        assert len((await db.scalars(select(models.CatalogManagementAudit))).all()) == 1


@pytest.mark.parametrize("module_name,owner,path,payload", [
    ("MAPstore.services.shop_catalog.platform_admin_api", "catalog", "categories",
     {"slug": "general", "name": "General"}),
    ("MAPstore.services.shop_order.platform_admin_api", "order", "shipping-zones",
     {"name": "US", "countries": ["US"]}),
])
async def test_existing_admin_handler_commits_an_owner_audit(
        owner_db, identity, monkeypatch, module_name, owner, path, payload):
    audit, _models, factory = owner_db
    from MAPstore.core import database
    module = importlib.import_module(module_name)
    monkeypatch.setattr(database, "session_maker", lambda _owner: factory)

    async def verified(req: Request):
        req.state.commerce_service_context = True

    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[module.verify_internal] = verified
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://audit.test") as client:
        response = await client.post(f"/internal/platform-admin/{path}", json=payload,
                                     headers={"Authorization": "Bearer commerce-manager-token",
                                              "x-platform-tenant-id": "merchant-1"})
        assert response.status_code == 200, response.text
    async with factory() as db:
        events = await audit.audit_events(db, owner, tenant_id="merchant-1")
        assert len(events) == 1
        assert events[0]["actor_id"] == "manager-1"


@pytest.mark.parametrize("rollback_savepoint", [False, True])
async def test_savepoint_preserves_only_committed_business_evidence(
        owner_db, identity, rollback_savepoint):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        (await db.get(Product, "product-1")).stock = 11
        await db.flush()
        savepoint = await db.begin_nested()
        (await db.get(Product, "product-2")).stock = 22
        await db.flush()
        if rollback_savepoint:
            await savepoint.rollback()
        else:
            await savepoint.commit()
        await db.commit()
    async with factory() as db:
        assert (await db.get(Product, "product-1")).stock == 11
        assert len(await audit.audit_events(db, "catalog", tenant_id="merchant-1")) == 1
        assert (await db.get(Product, "product-2")).stock == (2 if rollback_savepoint else 22)
        assert len(await audit.audit_events(db, "catalog", tenant_id="merchant-2")) == (
            0 if rollback_savepoint else 1)


async def test_bulk_insert_and_primary_key_update_have_real_row_counts(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        await db.execute(insert(Product), [
            {"id": "bulk-1", "tenant_id": "merchant-1", "name": "Bulk one"},
            {"id": "bulk-2", "tenant_id": "merchant-2", "name": "Bulk two"},
        ])
        await db.execute(update(Product), [
            {"id": "bulk-1", "stock": 30}, {"id": "bulk-2", "stock": 40},
        ])
        await db.commit()
    async with factory() as db:
        assert (await db.get(Product, "bulk-1")).stock == 30
        assert (await db.get(Product, "bulk-2")).stock == 40
        for tenant in ("merchant-1", "merchant-2"):
            events = await audit.audit_events(db, "catalog", tenant_id=tenant)
            assert len(events) == 1
            assert {row["operation"]: row["count"] for row in events[0]["operations"]} == {
                "insert": 1, "update": 1}


async def test_large_orm_batch_is_bounded_but_retains_full_operation_count(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        db.add_all([Product(tenant_id="merchant-1", name="Bulk", stock=number)
                    for number in range(30)])
        await db.commit()
    async with factory() as db:
        events = await audit.audit_events(db, "catalog", tenant_id="merchant-1")
        operation = events[0]["operations"][0]
        assert operation["count"] == 30
        assert len(operation["samples"]) == audit.MAX_SAMPLES
        assert len(json.dumps(events)) < 12000


async def test_unknown_tenant_cannot_fall_back_to_manager_tenant(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        db.add(Product(tenant_id="", name="Invalid tenant"))
        with pytest.raises(ValueError, match="tenant"):
            await db.commit()
        await db.rollback()


async def test_rollback_then_retry_does_not_retain_abandoned_operations(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        (await db.get(Product, "product-1")).stock = 10
        await db.flush()
        await db.rollback()
        (await db.get(Product, "product-2")).stock = 20
        await db.commit()
    async with factory() as db:
        assert await audit.audit_events(db, "catalog", tenant_id="merchant-1") == []
        assert len(await audit.audit_events(db, "catalog", tenant_id="merchant-2")) == 1


def test_explicit_allowlists_cover_every_registered_owner_business_table():
    audit = runtime()
    from MAPstore.core.db_bindings import tables_of
    for owner in ("catalog", "order"):
        expected = set(tables_of(owner)) - {f"{owner}_management_audits"}
        assert expected <= audit.MANAGEMENT_TABLES[owner]
    assert "erp_outbox_events" not in audit.CATALOG_MANAGEMENT_TABLES
    assert "seller_shop_events" in audit.CATALOG_MANAGEMENT_TABLES


async def test_owner_read_router_requires_live_manager_and_tenant_scope(
        owner_db, identity, monkeypatch):
    audit, _models, factory = owner_db
    assert hasattr(audit, "management_audit_router"), "owner audit read router is missing"
    from MAPstore.core import database
    monkeypatch.setattr(database, "session_maker", lambda _owner: factory)
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        await db.execute(update(Product).values(stock=9))
        await db.commit()

    async def verified(req: Request):
        if req.headers.get("x-internal-token") != "test-service-token":
            raise HTTPException(403, "forbidden")
        req.state.commerce_service_context = True

    app = FastAPI()
    app.include_router(audit.management_audit_router("catalog", verified))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://audit.test") as client:
        headers = {"x-internal-token": "test-service-token"}
        url = "/internal/management-audits?tenant_id=merchant-1"
        assert (await client.get(url, headers=headers)).status_code == 401
        headers["Authorization"] = "Bearer commerce-manager-token"
        assert (await client.get("/internal/management-audits", headers=headers)).status_code == 422
        assert (await client.get(url + "&limit=201", headers=headers)).status_code == 422
        response = await client.get(url + "&actor_id=manager-1", headers=headers)
        assert response.status_code == 200, response.text
        dto = response.json()
        assert dto["owner"] == "catalog" and dto["tenant_id"] == "merchant-1"
        assert len(dto["events"]) == 1
        assert dto["events"][0]["tenant_id"] == "merchant-1"


async def test_inline_bulk_insert_is_audited_for_each_tenant(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        await db.execute(insert(Product).values([
            {"id": "inline-1", "tenant_id": "merchant-1", "name": "One"},
            {"id": "inline-2", "tenant_id": "merchant-2", "name": "Two"},
        ]))
        await db.commit()
    async with factory() as db:
        for tenant in ("merchant-1", "merchant-2"):
            events = await audit.audit_events(db, "catalog", tenant_id=tenant)
            assert len(events) == 1
            assert events[0]["operations"][0]["count"] == 1


async def test_content_product_admin_replacement_is_audited(owner_db, identity, monkeypatch):
    audit, _models, factory = owner_db
    from MAPstore.core import database
    from MAPstore.services.shop_catalog import content_products_api as module
    monkeypatch.setattr(database, "session_maker", lambda _owner: factory)
    async with factory() as db:
        db.add(ShopBlogPost(id="post-1", tenant_id="merchant-1", slug="guide", title="Guide"))
        await db.flush()
        db.add(ShopBlogProductLink(tenant_id="merchant-1", post_id="post-1",
                                  product_id="product-1", merchant_tenant_id="merchant-1"))
        await db.commit()

    async def verified(req: Request):
        req.state.commerce_service_context = True

    async def validate_references(_db, refs):
        return refs  # External seller availability is not this transaction's subject.

    monkeypatch.setattr(module, "_validate_references", validate_references)
    app = FastAPI()
    app.include_router(module.admin_router)
    app.dependency_overrides[module.verify_internal] = verified
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://audit.test") as client:
        result = await client.put("/internal/platform-admin/shop/blog/post-1/products",
                                  json={"refs": []}, headers={
                                      "Authorization": "Bearer commerce-manager-token",
                                      "x-platform-tenant-id": "merchant-1"})
        assert result.status_code == 200, result.text
    async with factory() as db:
        assert not (await db.scalars(select(ShopBlogProductLink))).all()
        events = await audit.audit_events(db, "catalog", tenant_id="merchant-1")
        assert len(events) == 1
        assert events[0]["operations"][0]["table"] == "shop_blog_product_links"


async def test_disarming_a_request_does_not_audit_session_reuse(owner_db, identity):
    audit, models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        (await db.get(Product, "product-1")).stock = 3
        await db.commit()
        audit.disarm_management_audit(db)
        (await db.get(Product, "product-1")).stock = 4
        await db.commit()
    async with factory() as db:
        assert (await db.get(Product, "product-1")).stock == 4
        assert len((await db.scalars(select(models.CatalogManagementAudit))).all()) == 1


async def test_exceeded_metadata_bounds_cannot_be_committed(owner_db, identity, monkeypatch):
    audit, _models, factory = owner_db
    monkeypatch.setattr(audit, "MAX_OPERATIONS", 1)
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        await db.execute(update(Product).where(Product.id == "product-1").values(stock=15))
        with pytest.raises(ValueError, match="bounds"):
            await db.execute(delete(Product).where(Product.id == "product-2"))
        # A handler catching a DML exception must not accidentally commit the
        # now unrepresentable business transaction on its next commit attempt.
        with pytest.raises(ValueError, match="bounds"):
            await db.commit()
        await db.rollback()
    async with factory() as db:
        assert (await db.get(Product, "product-1")).stock == 1
        assert (await db.get(Product, "product-2")).stock == 2


async def test_poisoned_bulk_transaction_requires_rollback_even_if_bounds_clear(
        owner_db, identity, monkeypatch):
    audit, _models, factory = owner_db
    monkeypatch.setattr(audit, "MAX_OPERATIONS", 1)
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        await db.execute(update(Product).where(Product.id == "product-1").values(stock=15))
        with pytest.raises(ValueError, match="bounds"):
            await db.execute(delete(Product).where(Product.id == "product-2"))
        monkeypatch.setattr(audit, "MAX_OPERATIONS", 64)
        with pytest.raises(ValueError, match="poisoned"):
            await db.commit()
        await db.rollback()
        (await db.get(Product, "product-1")).stock = 5
        await db.commit()
    async with factory() as db:
        assert (await db.get(Product, "product-1")).stock == 5
        assert (await db.get(Product, "product-2")).stock == 2
        events = await audit.audit_events(db, "catalog", tenant_id="merchant-1")
        assert len(events) == 1 and events[0]["operations"][0]["count"] == 1


async def test_savepoint_rollback_clears_only_its_audit_poison(owner_db, identity, monkeypatch):
    audit, _models, factory = owner_db
    monkeypatch.setattr(audit, "MAX_OPERATIONS", 1)
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        (await db.get(Product, "product-1")).stock = 5
        await db.flush()
        savepoint = await db.begin_nested()
        with pytest.raises(ValueError, match="bounds"):
            await db.execute(delete(Product).where(Product.id == "product-2"))
        monkeypatch.setattr(audit, "MAX_OPERATIONS", 64)
        with pytest.raises(ValueError, match="poisoned"):
            await savepoint.commit()
        await savepoint.rollback()
        await db.commit()
    async with factory() as db:
        assert (await db.get(Product, "product-1")).stock == 5
        assert (await db.get(Product, "product-2")).stock == 2
        assert len(await audit.audit_events(db, "catalog", tenant_id="merchant-1")) == 1
        assert await audit.audit_events(db, "catalog", tenant_id="merchant-2") == []


@pytest.fixture
async def management_clients(owner_db, identity, monkeypatch):
    _audit, _models, factory = owner_db
    from MAPstore.core import database
    from MAPstore.services.shop_catalog import platform_admin_api as catalog
    from MAPstore.services.shop_order import platform_admin_api as order
    from MAPstore.backend.platform_services import shop_mail
    monkeypatch.setattr(database, "session_maker", lambda _owner: factory)

    async def verified(req: Request):
        req.state.commerce_service_context = True

    async def purchase(*_args, **_kwargs):
        return {}

    async def mail(*_args, **_kwargs):
        pass

    monkeypatch.setattr(catalog.order_client, "review_item", purchase)
    monkeypatch.setattr(shop_mail, "notify_refund_result", mail)
    apps = []
    for module in (catalog, order):
        app = FastAPI()
        app.include_router(module.router)
        app.dependency_overrides[module.verify_internal] = verified
        apps.append(app)
    headers = {"Authorization": "Bearer commerce-manager-token",
               "x-platform-admin-id": "spoofed-manager",
               "x-platform-actor-id": "spoofed-manager", "x-platform-tenant-id": "platform-1"}
    async with factory() as db:
        db.add_all([
            ProductReview(id="review-1", tenant_id="merchant-1", product_id="product-1",
                          user_id="buyer", order_id="order-1", order_item_id="item-1"),
            ShopBlogPost(id="content-1", tenant_id="merchant-1", slug="decision-guide",
                         title="Guide", status="submitted"),
            Order(id="order-1", tenant_id="merchant-1", seller_tenant_id="merchant-1",
                  user_id="buyer", order_no="AUDIT-1", status="paid", total_cents=100),
        ])
        await db.flush()
        db.add_all([
            RefundRequest(id="refund-1", tenant_id="merchant-1", user_id="buyer", order_id="order-1"),
            ReturnRequest(id="return-1", tenant_id="merchant-1", user_id="buyer", order_id="order-1",
                          rma_no="RMA-AUDIT-1", refund_amount_cents=100),
        ])
        await db.commit()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=apps[0]),
                                base_url="http://catalog.test", headers=headers) as catalog_client:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=apps[1]),
                                    base_url="http://order.test", headers=headers) as order_client:
            yield catalog_client, order_client


async def test_review_actor_and_reason_are_durable_owner_facts(owner_db, management_clients):
    audit, _models, factory = owner_db
    catalog, _order = management_clients
    reason = "购买凭证与商品描述一致，可以发布"
    result = await catalog.post("/internal/platform-admin/reviews/review-1/moderate", json={
        "status": "published", "reason": reason, "actor_id": "body-spoof",
        "password": "must-not-log-password", "bank_account": "must-not-log-bank",
    })
    assert result.status_code == 200, result.text
    assert result.json()["reviewed_by"] == "manager-1"
    async with factory() as db:
        assert (await db.get(ProductReview, "review-1")).reviewed_by == "manager-1"
    result = await catalog.get("/internal/platform-admin/reviews/review-1/audit")
    assert result.status_code == 200, result.text
    events = result.json()["events"]
    assert len(events) == 1
    assert events[0]["actor_id"] == "manager-1"
    assert events[0]["action"] == "platform_review.moderated"
    assert events[0]["entity_type"] == "product_review"
    assert events[0]["before_json"]["status"] == "pending"
    assert events[0]["after_json"]["status"] == "published"
    assert events[0]["after_json"]["decision_reason"] == reason
    assert "must-not-log" not in json.dumps(events)
    async with factory() as db:
        assert "must-not-log" not in json.dumps(await audit.audit_events(
            db, "catalog", tenant_id="merchant-1"))


async def test_content_reason_and_publication_actions_survive_separate_reads(
        owner_db, management_clients):
    _audit, _models, factory = owner_db
    catalog, _order = management_clients
    for verb, reason in (("publish", "来源及商品引用已核实"), ("withdraw", "后续信息更正，撤回内容")):
        response = await catalog.post(
            f"/internal/platform-admin/content-governance/content-1/{verb}",
            json={"reason": reason, "token": "unlogged-token"})
        assert response.status_code == 200, response.text
    response = await catalog.get("/internal/platform-admin/content-products/content-1/audit")
    assert response.status_code == 200, response.text
    events = response.json()["events"]
    assert [event["action"] for event in events] == ["content.withdraw", "content.publish"]
    assert events[0]["after_json"]["decision_reason"] == "后续信息更正，撤回内容"
    assert events[1]["after_json"]["decision_reason"] == "来源及商品引用已核实"
    assert all(event["actor_id"] == "manager-1" for event in events)
    assert "unlogged-token" not in json.dumps(events)


@pytest.mark.parametrize("resource,key,model", [
    ("refund-requests", "refund-1", RefundRequest), ("returns", "return-1", ReturnRequest),
])
async def test_after_sales_actor_reason_and_legacy_dto_are_local(
        owner_db, management_clients, resource, key, model):
    _audit, _models, factory = owner_db
    _catalog, order = management_clients
    reason = "凭证不满足退款条件，需要补充材料"
    response = await order.post(f"/internal/platform-admin/{resource}/{key}/reject",
                                json={"reason": reason, "note": reason,
                                      "actor_id": "body-spoof", "secret": "unlogged-secret"})
    assert response.status_code == 200, response.text
    async with factory() as db:
        row = await db.get(model, key)
        assert row.reviewed_by == "manager-1"
        assert row.decision_reason == reason
    response = await order.get(f"/internal/platform-admin/after-sales/{key}/audit")
    assert response.status_code == 200, response.text
    events = response.json()["events"]
    assert len(events) == 1
    assert events[0]["action"] == f"platform_after_sales.{resource}.reject"
    assert events[0]["after_json"]["status"] == "rejected"
    assert events[0]["after_json"]["decision_reason"] == reason
    assert events[0]["actor_id"] == "manager-1"
    assert "unlogged-secret" not in json.dumps(events)


async def test_refund_approval_passes_verified_actor_into_real_owner_workflow(
        owner_db, management_clients, monkeypatch):
    _audit, _models, factory = owner_db
    _catalog, order = management_clients
    from MAPstore.services.shop_order import refund_service

    async def provider_refund(_db, row, amount):
        row.refunded_cents = 100
        return {"id": "provider-refund-test"}, 0

    monkeypatch.setattr(refund_service, "execute_order_refund", provider_refund)
    response = await order.post("/internal/platform-admin/refund-requests/refund-1/approve",
                                json={"reason": "验证通过，执行退款"})
    assert response.status_code == 200, response.text
    async with factory() as db:
        row = await db.get(RefundRequest, "refund-1")
        assert row.reviewed_by == "manager-1"
        assert row.status == "approved" and row.refund_id == "provider-refund-test"
    response = await order.get("/internal/platform-admin/refund-requests/refund-1/audit")
    assert response.status_code == 200, response.text
    assert response.json()["events"][0]["actor_id"] == "manager-1"


async def test_owner_action_names_distinguish_resources_and_verbs(owner_db, management_clients):
    audit, _models, factory = owner_db
    catalog, order = management_clients
    response = await catalog.post("/internal/platform-admin/categories", json={
        "slug": "audit-action", "name": "Action"}, headers={"x-platform-tenant-id": "merchant-1"})
    assert response.status_code == 200, response.text
    category_id = response.json()["id"]
    response = await catalog.put(f"/internal/platform-admin/categories/{category_id}",
                                 json={"sort_order": 7}, headers={"x-platform-tenant-id": "merchant-1"})
    assert response.status_code == 200, response.text
    response = await order.put("/internal/platform-admin/shipping-zones/zone-1",
                               json={"base_fee_cents": 17}, headers={"x-platform-tenant-id": "merchant-1"})
    assert response.status_code == 200, response.text
    async with factory() as db:
        catalog_events = await audit.audit_events(db, "catalog", tenant_id="merchant-1")
        order_events = await audit.audit_events(db, "order", tenant_id="merchant-1")
        assert {event["action"] for event in catalog_events} == {
            "catalog.categories.create", "catalog.categories.update"}
        assert {event["action"] for event in order_events} == {"order.shipping-zones.update"}


@pytest.mark.parametrize("owner,path,write,body,filter_key,entity", [
    ("catalog", "reviews/audit", "reviews/review-1/moderate",
     {"status": "rejected", "reason": "证据不足"}, "review_id", "review-1"),
    ("catalog", "content-governance/audit", "content-governance/content-1/reject",
     {"reason": "引用需更正"}, "post_id", "content-1"),
    ("order", "after-sales/audit", "returns/return-1/reject",
     {"reason": "不符合退货条件"}, "entity_id", "return-1"),
])
async def test_legacy_fixed_feeds_require_tenant_and_honor_entity_filters(
        management_clients, owner, path, write, body, filter_key, entity):
    client = management_clients[0 if owner == "catalog" else 1]
    assert (await client.post(f"/internal/platform-admin/{write}", json=body)).status_code == 200
    uri = f"/internal/platform-admin/{path}"
    assert (await client.get(uri)).status_code == 422
    response = await client.get(uri, params={"tenant_id": "merchant-1", filter_key: entity})
    assert response.status_code == 200, response.text
    assert [event["entity_id"] for event in response.json()["events"]] == [entity]
    for params in ({"tenant_id": "merchant-2"},
                   {"tenant_id": "merchant-1", filter_key: "other-id"},
                   {"tenant_id": "merchant-1", "actor_id": "spoofed-manager"}):
        response = await client.get(uri, params=params)
        assert response.status_code == 200 and response.json()["events"] == []


@pytest.mark.parametrize("owner,path,method,expected", [
    ("catalog", "purchase-orders/po-1/submit", "POST", "catalog.purchase-orders.submit"),
    ("catalog", "products/product-1/zone-prices/zone-1", "PUT", "catalog.products.zone-prices.update"),
    ("catalog", "products/product-1/variants", "POST", "catalog.products.variants.create"),
    ("catalog", "products/batch", "POST", "catalog.products.batch.create"),
    ("catalog", "automation/run", "POST", "catalog.automation.run"),
    ("order", "payment-channels/stripe/probe", "POST", "order.payment-channels.probe"),
])
async def test_owner_nested_actions_never_collapse_to_dispatch_name(
        owner_db, identity, owner, path, method, expected):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(path=path, method=method), owner)
        row = await db.get(Product if owner == "catalog" else ShippingZone,
                           "product-1" if owner == "catalog" else "zone-1")
        if owner == "catalog":
            row.stock = 7
        else:
            row.base_fee_cents = 7
        await db.commit()
    async with factory() as db:
        assert (await audit.audit_events(db, owner, tenant_id="merchant-1"))[0]["action"] == expected


async def test_entity_filter_is_applied_before_limit_and_deleted_reviews_remain_readable(
        owner_db, management_clients):
    _audit, _models, factory = owner_db
    catalog, _order = management_clients
    async with factory() as db:
        db.add(ProductReview(id="review-2", tenant_id="merchant-1", product_id="product-1",
                             user_id="buyer", order_id="order-1", order_item_id="item-2"))
        await db.commit()
    for key in ("review-1", "review-2"):
        assert (await catalog.post(f"/internal/platform-admin/reviews/{key}/moderate",
                                   json={"status": "published", "reason": key})).status_code == 200
    response = await catalog.get("/internal/platform-admin/reviews/audit", params={
        "tenant_id": "merchant-1", "review_id": "review-1", "limit": 1})
    assert response.status_code == 200, response.text
    assert [row["entity_id"] for row in response.json()["events"]] == ["review-1"]
    assert (await catalog.delete("/internal/platform-admin/reviews/review-1")).status_code == 200
    response = await catalog.get("/internal/platform-admin/reviews/audit", params={
        "tenant_id": "merchant-1", "review_id": "review-1"})
    assert [row["action"] for row in response.json()["events"]] == [
        "platform_review.deleted", "platform_review.moderated"]


@pytest.mark.parametrize("owner,path,body,model,key,original", [
    ("catalog", "reviews/review-1/moderate", {"status": "published", "reason": "verified"},
     ProductReview, "review-1", "pending"),
    ("catalog", "content-governance/content-1/publish", {"reason": "verified"},
     ShopBlogPost, "content-1", "submitted"),
    ("order", "returns/return-1/reject", {"reason": "missing evidence"},
     ReturnRequest, "return-1", "requested"),
    ("order", "refund-requests/refund-1/approve", {"reason": "verified"},
     RefundRequest, "refund-1", "pending"),
])
async def test_business_decision_and_reason_roll_back_when_local_audit_insert_fails(
        owner_db, management_clients, monkeypatch, owner, path, body, model, key, original):
    audit, _models, factory = owner_db
    from MAPstore.services.shop_order import refund_service

    async def provider_refund(_db, row, amount):
        row.refunded_cents = 100
        return {"id": "provider-refund-test"}, 0

    monkeypatch.setattr(refund_service, "execute_order_refund", provider_refund)
    async with factory() as db:
        await db.execute(text(f"CREATE TRIGGER reject_decision_audit BEFORE INSERT ON {owner}_management_audits "
                              "BEGIN SELECT RAISE(ABORT, 'audit rejected'); END"))
        await db.commit()
    client = management_clients[0 if owner == "catalog" else 1]
    with pytest.raises(IntegrityError):
        await client.post(f"/internal/platform-admin/{path}", json=body)
    async with factory() as db:
        row = await db.get(model, key)
        assert row.status == original
        if hasattr(row, "reviewed_by"):
            assert not row.reviewed_by
        if owner == "order":
            assert not row.decision_reason
            assert (await db.get(Order, "order-1")).refunded_cents == 0
        assert await audit.audit_events(db, owner, tenant_id="merchant-1") == []


@pytest.mark.parametrize("value", [{"password": "unlogged"}, ["not text"], "x" * 1001])
async def test_decision_reason_has_explicit_type_and_bounds(owner_db, management_clients, value):
    audit, _models, factory = owner_db
    catalog, _order = management_clients
    response = await catalog.post("/internal/platform-admin/reviews/review-1/moderate",
                                   json={"status": "published", "reason": value})
    assert response.status_code == 422
    async with factory() as db:
        assert (await db.get(ProductReview, "review-1")).status == "pending"
        assert await audit.audit_events(db, "catalog", tenant_id="merchant-1") == []


async def test_receive_return_records_actor_inspection_reason_without_request_secrets(
        owner_db, management_clients):
    _audit, _models, factory = owner_db
    _catalog, order = management_clients
    async with factory() as db:
        row = await db.get(ReturnRequest, "return-1")
        row.status = "shipped"
        row.restock = False
        db.add(ReturnRequestItem(id="inspection-1", tenant_id="merchant-1",
                                return_request_id=row.id, order_item_id="item-1", requested_qty=1))
        await db.commit()
    response = await order.post("/internal/platform-admin/returns/return-1/receive", json={
        "reason": "仓库已验收", "items": [{"order_item_id": "item-1", "received_qty": 1,
        "condition": "damaged", "disposition": "scrap", "note": "破损需报废",
        "password": "inspection-secret"}], "bank_account": "unlogged-bank"})
    assert response.status_code == 200, response.text
    assert response.json()["reviewed_by"] == "manager-1"
    response = await order.get("/internal/platform-admin/after-sales/audit", params={
        "tenant_id": "merchant-1", "entity_id": "return-1"})
    event = response.json()["events"][0]
    assert event["action"] == "platform_after_sales.returns.receive"
    assert event["after_json"]["decision_reason"] == "仓库已验收"
    assert event["after_json"]["inspection"] == [{"order_item_id": "item-1", "requested_qty": 1,
        "received_qty": 1, "condition": "damaged", "disposition": "scrap", "note": "破损需报废"}]
    assert "secret" not in json.dumps(event) and "unlogged-bank" not in json.dumps(event)


async def test_legacy_feed_rejects_ambiguous_tenant_and_invalid_limit(management_clients):
    catalog, _order = management_clients
    for query in ("tenant_id=merchant-1&tenant_id=merchant-2",
                  "tenant_id=merchant-1&limit=201", "tenant_id=merchant-1&limit=not-an-integer"):
        response = await catalog.get("/internal/platform-admin/reviews/audit?" + query)
        assert response.status_code == 422


async def test_business_events_keep_savepoint_boundaries_and_feed_limit(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(path="content-governance/post-1/publish", method="POST"), "catalog")
        (await db.get(Product, "product-1")).stock = 7
        for key in ("post-1", "post-2"):
            audit.record_management_event(db, tenant_id="merchant-1", entity_type="shop_blog_post",
                entity_id=key, action="content.publish", before={"status": "submitted"},
                after={"status": "published"}, reason=key)
        savepoint = await db.begin_nested()
        audit.record_management_event(db, tenant_id="merchant-1", entity_type="shop_blog_post",
            entity_id="post-3", action="content.publish", before={"status": "submitted"},
            after={"status": "published"}, reason="abandoned-reason")
        await savepoint.rollback()
        await db.commit()
    async with factory() as db:
        params = {"tenant_id": "merchant-1", "entity_types": ("shop_blog_post",)}
        events = await audit.entity_audit_events(db, "catalog", **params, limit=1)
        assert len(events) == 1
        all_events = await audit.entity_audit_events(db, "catalog", **params)
        assert len({item["id"] for item in all_events}) == 2
        assert {item["entity_id"] for item in all_events} == {"post-1", "post-2"}
        assert "abandoned-reason" not in json.dumps(all_events)


async def test_rejected_business_metadata_poisons_an_already_flushed_transaction(owner_db, identity):
    audit, _models, factory = owner_db
    async with factory() as db:
        await audit.arm_management_audit(db, request(), "catalog")
        (await db.get(Product, "product-1")).stock = 99
        await db.flush()
        with pytest.raises(HTTPException):
            audit.record_management_event(db, tenant_id="merchant-1", entity_type="shop_blog_post",
                entity_id="post-1", action="content.publish", before={}, after={"status": "published"},
                reason={"secret": "cannot-be-a-reason"})
        with pytest.raises(ValueError, match="poisoned"):
            await db.commit()
        await db.rollback()
    async with factory() as db:
        assert (await db.get(Product, "product-1")).stock == 1
        assert await audit.audit_events(db, "catalog", tenant_id="merchant-1") == []
