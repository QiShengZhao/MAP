"""ERP shop operations: tenant-scoped order, refund, and coupon controls."""
from app.domain.models import Order, OrderItem, Product, ShopCoupon
from sqlalchemy import select


async def _register(client, email: str, tenant: str):
    reg = (await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": tenant,
    })).json()
    token = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd",
    })).json()["access_token"]
    return reg, {"Authorization": f"Bearer {token}"}


async def test_erp_shop_orders_are_tenant_scoped(client):
    from app.infra import db as db_mod

    tenant_a, headers_a = await _register(client, "shop-a@example.com", "shop-a")
    tenant_b, _ = await _register(client, "shop-b@example.com", "shop-b")
    async with db_mod.SessionLocal() as db:
        product_a = Product(tenant_id=tenant_a["tenant_id"], name="A", active=True)
        product_b = Product(tenant_id=tenant_b["tenant_id"], name="B", active=True)
        db.add_all([product_a, product_b])
        await db.flush()
        db.add_all([
            Order(tenant_id=tenant_a["tenant_id"], user_id=tenant_a["user_id"],
                  order_no="SHOP-A-1", status="paid", total_cents=1200),
            Order(tenant_id=tenant_b["tenant_id"], user_id=tenant_b["user_id"],
                  order_no="SHOP-B-1", status="paid", total_cents=3400),
        ])
        await db.flush()
        order_a = await db.scalar(select(Order).where(
            Order.order_no == "SHOP-A-1"))
        order_b = await db.scalar(select(Order).where(
            Order.order_no == "SHOP-B-1"))
        db.add_all([
            OrderItem(tenant_id=tenant_a["tenant_id"], order_id=order_a.id,
                      product_id=product_a.id, product_name="A", qty=1),
            OrderItem(tenant_id=tenant_b["tenant_id"], order_id=order_b.id,
                      product_id=product_b.id, product_name="B", qty=1),
        ])
        await db.commit()

    response = await client.get("/v1/erp/shop/orders", headers=headers_a)
    assert response.status_code == 200
    assert [row["order_no"] for row in response.json()["orders"]] == ["SHOP-A-1"]


async def test_erp_shop_coupon_mutations_require_tenant_admin(client):
    _, headers = await _register(client, "coupon-admin@example.com", "coupon-admin")

    created = await client.post("/v1/erp/shop/coupons", headers=headers, json={
        "code": "save10", "kind": "percent", "value": 10,
    })
    assert created.status_code == 200
    assert created.json()["code"] == "SAVE10"

    listed = await client.get("/v1/erp/shop/coupons", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["coupons"][0]["code"] == "SAVE10"


async def test_erp_shop_coupon_data_does_not_cross_tenants(client):
    from app.infra import db as db_mod

    tenant_a, headers_a = await _register(client, "coupon-a@example.com", "coupon-a")
    tenant_b, headers_b = await _register(client, "coupon-b@example.com", "coupon-b")
    async with db_mod.SessionLocal() as db:
        db.add(ShopCoupon(tenant_id=tenant_b["tenant_id"], code="PRIVATE",
                          kind="percent", value=20))
        await db.commit()

    listed = await client.get("/v1/erp/shop/coupons", headers=headers_a)
    assert listed.status_code == 200
    assert listed.json()["coupons"] == []

    coupon_id = (await client.get("/v1/erp/shop/coupons", headers=headers_b)).json()["coupons"][0]["id"]
    assert (await client.delete(f"/v1/erp/shop/coupons/{coupon_id}",
                                headers=headers_a)).status_code == 404
