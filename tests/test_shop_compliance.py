async def test_compliance_required_product_needs_structured_certifications(
        client, db_session):
    from test_shop import _make_admin

    headers = await _make_admin(client, db_session)
    payload = {
        "name": "测试移动电源",
        "price_cents": 1999,
        "stock": 10,
        "payment_provider": "stripe",
        "compliance_required": True,
        "battery": True,
        "active": True,
    }

    rejected = await client.post(
        "/v1/platform/products", headers=headers, json=payload)
    assert rejected.status_code == 400
    assert "UN38.3" in rejected.json()["detail"]

    payload["certifications"] = [
        {
            "type": "UN38.3",
            "number": "UN38-TEST-001",
            "expires_at": "2027-12-31",
            "markets": ["US", "EU"],
        }
    ]
    accepted = await client.post(
        "/v1/platform/products", headers=headers, json=payload)
    assert accepted.status_code == 200
    assert accepted.json()["certifications"][0]["type"] == "UN38.3"
