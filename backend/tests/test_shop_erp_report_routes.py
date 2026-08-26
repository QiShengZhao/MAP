async def _auth(client):
    email = "erp-reports@example.com"
    await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": "erp-reports"})
    token = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def test_commerce_reports_are_mounted_in_shop_erp(client, monkeypatch):
    from MAPstore.services.shop_erp import reports_api

    calls = []

    async def daily(tenant_id, *args):
        calls.append(("daily", tenant_id, args))
        return {"report": "merchant_daily", "order_count": 1,
                "gmv_cents": 9900, "refund_rate": 0}

    async def funnel(tenant_id, *args):
        calls.append(("funnel", tenant_id, args))
        return {"report": "conversion_funnel", "stages": []}

    async def turnover(tenant_id, *args):
        calls.append(("turnover", tenant_id, args))
        return {"report": "inventory_turnover", "turnover_days": 4.5}

    monkeypatch.setattr(reports_api, "build_daily_report", daily)
    monkeypatch.setattr(reports_api, "build_funnel_report", funnel)
    monkeypatch.setattr(reports_api, "build_inventory_turnover_report", turnover)
    headers = await _auth(client)

    daily_response = await client.get(
        "/v1/erp/reports/daily?date_from=2026-08-01&date_to=2026-08-26",
        headers=headers)
    funnel_response = await client.get(
        "/v1/erp/reports/funnel?channel=shopfront", headers=headers)
    turnover_response = await client.get(
        "/v1/erp/reports/inventory-turnover", headers=headers)

    assert daily_response.status_code == 200
    assert daily_response.json()["gmv_cents"] == 9900
    assert funnel_response.status_code == 200
    assert turnover_response.status_code == 200
    assert [call[0] for call in calls] == ["daily", "funnel", "turnover"]


async def test_commerce_reports_require_auth(client):
    for path in ("daily", "funnel", "inventory-turnover"):
        response = await client.get(f"/v1/erp/reports/{path}")
        assert response.status_code == 401


async def test_split_reports_aggregate_only_owner_rpc_dtos(monkeypatch):
    from datetime import date
    from MAPstore.services.shop_erp import reports_api

    today = date.today()

    async def orders(tenant_id, **kwargs):
        return [
            {"id": "paid", "status": "paid", "total_cents": 10000,
             "refunded_cents": 2000, "created_at": today.isoformat(),
             "is_test": False},
            {"id": "test", "status": "paid", "total_cents": 99999,
             "created_at": today.isoformat(), "is_test": True},
        ]

    async def analytics(tenant_id, **kwargs):
        return {"page_views": 100, "events": [
            {"event": "product_view", "cnt": 40},
            {"event": "add_to_cart", "cnt": 20},
            {"event": "begin_checkout", "cnt": 10},
            {"event": "payment_success", "cnt": 5}]}

    async def trend(tenant_id, **kwargs):
        return {"sales": [{"dt": today.isoformat(), "qty": 5}]}

    async def product_stats(**kwargs):
        return {"products": {"available": 50, "low_stock": 2}}

    monkeypatch.setattr(reports_api.erp_order_client, "tenant_orders", orders)
    monkeypatch.setattr(reports_api.erp_order_client, "analytics_overview", analytics)
    monkeypatch.setattr(reports_api.erp_order_client, "sales_trend", trend)
    monkeypatch.setattr(reports_api.catalog_client, "product_stats", product_stats)

    daily = await reports_api.build_daily_report("seller", today, today)
    funnel = await reports_api.build_funnel_report(
        "seller", today, today, "shopfront")
    turnover = await reports_api.build_inventory_turnover_report(
        "seller", today, today)
    assert daily["gmv_cents"] == 10000
    assert daily["net_collected_cents"] == 8000
    assert daily["order_count"] == 1
    assert [row["count"] for row in funnel["stages"]] == [100, 40, 20, 10, 5]
    assert turnover["turnover_days"] == 10
    assert turnover["low_stock_sku_count"] == 2
