async def test_product_batch_update_returns_per_item_results(client, db_session):
    from test_shop import _make_admin

    headers = await _make_admin(client, db_session)
    products = []
    for name in ("批量商品 A", "批量商品 B"):
        response = await client.post(
            "/v1/platform/products",
            headers=headers,
            json={"name": name, "price_cents": 100, "category_id": "c1"},
        )
        assert response.status_code == 200
        products.append(response.json())

    response = await client.post(
        "/v1/platform/products/batch",
        headers=headers,
        json={
            "items": [
                {"product_id": products[0]["id"],
                 "data": {"name": "批量商品 A", "price_cents": 125,
                          "category_id": "c1"}},
                {"product_id": "missing",
                 "data": {"name": "不存在商品", "price_cents": 125,
                          "category_id": "c1"}},
            ]
        },
    )
    assert response.status_code == 200
    assert response.json()["results"][0]["ok"] is True
    assert response.json()["results"][0]["product"]["price_cents"] == 125
    assert response.json()["results"][1]["ok"] is False
