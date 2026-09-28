"""Local real-service owner boundaries; not a production-cutover claim."""
import httpx
from datetime import datetime, timedelta
from pathlib import Path
import subprocess
from sqlalchemy import create_engine, text

from integration.six_blocks.live_fixture import live_commerce  # noqa: F401


def login(client, email):
    response = client.post("/v1/auth/login", json={"email": email, "password": "Fixture-password-123"})
    assert response.status_code == 200, response.text
    return {"authorization": "Bearer " + response.json()["access_token"]}


def test_real_identity_catalog_erp_and_gateway_shop_lifecycle(live_commerce):
    client = live_commerce["client"]
    manager = login(client, "manager@example.com")
    merchant = login(client, "merchant@example.com")
    profile = client.get("/v1/auth/validate", headers=manager)
    assert profile.status_code == 200
    assert profile.json()["commerce_admin"] is True
    assert profile.json()["store_access"] is False
    applied = client.post("/v1/erp/shop-apply", headers=merchant,
        json={"store_name": "Fixture store", "store_slug": "fixture-store"})
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "apply"
    approved = client.post("/v1/platform/shops/merchant-1/approve", headers=manager,
        json={"expected_version": applied.json()["version"]})
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "active"
    denied = client.post("/v1/platform/shops/merchant-1/suspend", headers=merchant)
    assert denied.status_code == 403
    audit = client.get("/v1/platform/shops/audit?tenant_id=merchant-1", headers=manager)
    assert audit.status_code == 200, audit.text
    assert {event["action"] for event in audit.json()["events"]} == {"shop.apply", "shop.approve"}
    engine = create_engine(live_commerce["sync_urls"]["catalog"])
    try:
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT status FROM seller_shops WHERE tenant_id='merchant-1'")) == "active"
            assert connection.scalar(text("SELECT count(*) FROM seller_shop_events WHERE tenant_id='merchant-1'")) == 2
            assert not connection.scalar(text("SELECT has_table_privilege('catalog_runtime', 'seller_shop_events', 'DELETE')"))
    finally:
        engine.dispose()


def test_real_runtime_credentials_do_not_open_another_owner_database(live_commerce):
    with httpx.Client(trust_env=False) as client:
        response = client.get(live_commerce["urls"]["catalog"] + "/internal/catalog/shops",
            headers={"x-internal-token": "wrong-independent-key"})
        assert response.status_code in {401, 403}
    engine = create_engine(live_commerce["runtime_urls"]["catalog"].replace("+asyncpg", "+psycopg2").replace("six_real_catalog", "six_real_order"))
    try:
        with engine.connect() as connection:
            assert not connection.scalar(text("SELECT has_table_privilege(current_user, 'orders', 'SELECT')"))
    finally:
        engine.dispose()


def test_unconfigured_real_smtp_keeps_identity_and_gateway_not_ready(live_commerce):
    with httpx.Client(trust_env=False) as client:
        assert client.get(live_commerce["urls"]["identity"] + "/readyz").status_code == 503
        assert client.get(live_commerce["urls"]["gateway"] + "/readyz").status_code == 503
        for name in ("catalog", "order", "support", "erp"):
            assert client.get(live_commerce["urls"][name] + "/readyz").status_code == 200, name


def test_additional_self_store_uses_dedicated_identity_operator_and_catalog_owner(live_commerce):
    client = live_commerce["client"]
    manager = login(client, "manager@example.com")
    created = client.post("/v1/platform/self-operated-stores", headers=manager,
        json={"name": "Additional fixture self store", "slug": "additional-self", "operator_user_id": "self-operator"})
    assert created.status_code == 201, created.text
    tenant_id = created.json()["tenant_id"]
    provisioned = client.post(f"/v1/platform/shops/{tenant_id}/ensure-self", headers=manager)
    assert provisioned.status_code == 200, provisioned.text
    assert provisioned.json()["commission_rate_bps"] == 0
    assert provisioned.json()["status"] == "active"
    repeated = client.post(f"/v1/platform/shops/{tenant_id}/ensure-self", headers=manager)
    assert repeated.json()["id"] == provisioned.json()["id"]
    operator = login(client, "operator@example.com")
    profile = client.get("/v1/auth/validate", headers=operator)
    assert profile.status_code == 200, profile.text
    assert profile.json()["account_type"] == "self_operated" and profile.json()["store_access"] is True
    storefront = client.get("/v1/erp/shop-profile", headers=operator)
    assert storefront.status_code == 200, storefront.text
    assert storefront.json()["shop"]["id"] == provisioned.json()["id"]
    assert storefront.json()["is_platform_shop"] is True
    denied = client.get("/v1/erp/shop-profile", headers=manager)
    assert denied.status_code == 403
    identity_audit = client.get("/v1/platform/identity-audit", headers=manager)
    assert identity_audit.status_code == 200, identity_audit.text
    engine = create_engine(live_commerce["sync_urls"]["catalog"])
    try:
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM seller_shop_events WHERE tenant_id=:tenant"), {"tenant": tenant_id}) == 1
    finally:
        engine.dispose()


def test_platform_owner_lists_span_merchants_and_filter_before_pagination(live_commerce):
    """Fixture facts only: do not contact a payment provider or seed live data."""
    from MAPstore.backend.domain.commerce_order_models import Order, SellerPayout

    engine = create_engine(live_commerce["sync_urls"]["order"])
    created = datetime(2026, 1, 1)
    try:
        with engine.begin() as connection:
            connection.execute(Order.__table__.insert(), [
                {"id": "list-nonmatch", "tenant_id": "fixture-buyer", "seller_tenant_id": "merchant-1",
                 "user_id": "", "order_no": "SIX-OTHER", "status": "paid", "guest_email": "other@example.com",
                 "created_at": created + timedelta(days=2), "updated_at": created + timedelta(days=2)},
                {"id": "list-merchant", "tenant_id": "fixture-buyer", "seller_tenant_id": "merchant-1",
                 "user_id": "", "order_no": "SIX-NEEDLE-MERCHANT", "status": "paid", "guest_email": "needle@example.com",
                 "created_at": created + timedelta(days=1), "updated_at": created + timedelta(days=1)},
                {"id": "list-self", "tenant_id": "fixture-buyer", "seller_tenant_id": "self-store",
                 "user_id": "", "order_no": "SIX-NEEDLE-SELF", "status": "paid", "guest_email": "needle@example.com",
                 "created_at": created, "updated_at": created},
            ])
            connection.execute(SellerPayout.__table__.insert(), [
                {"id": "fixture-payout-merchant", "tenant_id": "merchant-1", "status": "requested",
                 "account_info": "fixture merchant account", "created_at": created + timedelta(days=1)},
                {"id": "fixture-payout-self", "tenant_id": "self-store", "status": "requested",
                 "account_info": "fixture self account", "created_at": created},
            ])
    finally:
        engine.dispose()
    client = live_commerce["client"]
    manager = login(client, "manager@example.com")
    orders = client.get("/v1/platform/orders?status=paid&q=NEEDLE&limit=1&offset=0", headers=manager)
    assert orders.status_code == 200, orders.text
    assert orders.json()["total"] == 2
    assert [row["id"] for row in orders.json()["orders"]] == ["list-merchant"]
    second = client.get("/v1/platform/orders?status=paid&q=NEEDLE&limit=1&offset=1", headers=manager)
    assert second.status_code == 200, second.text
    assert [row["id"] for row in second.json()["orders"]] == ["list-self"]
    payouts = client.get("/v1/platform/payouts?status=requested&page=1&page_size=1", headers=manager)
    assert payouts.status_code == 200, payouts.text
    assert {key: payouts.json()[key] for key in ("total", "page", "page_size")} == {
        "total": 2, "page": 1, "page_size": 1,
    }
    assert payouts.json()["payouts"][0]["account_info"] == "fixture merchant account"
    merchant = login(client, "merchant@example.com")
    assert client.get("/v1/platform/orders", headers=merchant).status_code == 403
    assert client.get("/v1/platform/payouts", headers=merchant).status_code == 403


def test_real_browser_uses_commerce_identity_and_owned_management_ui(live_commerce):
    script = Path(__file__).resolve().parents[1] / "integration/six_blocks/browser_check.mjs"
    result = subprocess.run(["node", str(script), live_commerce["urls"]["gateway"], str(live_commerce["directory"])],
                            capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-4000:]
    assert '"manager":true' in result.stdout and '"merchant":true' in result.stdout
